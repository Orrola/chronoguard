"""Build decision guidance from the verified report, without another model call."""

from app.data.forecast_schedule import period_label
from app.audit.schemas import json_data

MEASUREMENTS = {
    "A191RL1Q225SBEA": ("Real GDP growth", "real output growth for the quarter"),
    "CPIAUCSL": ("Consumer Price Index (CPI)", "the seasonally adjusted consumer price level for the month"),
    "UNRATE": ("Unemployment rate", "the share of the labor force unemployed in the month"),
    "FEDFUNDS": ("Federal funds rate", "the average effective federal funds rate for the month"),
    "GS10": ("10-year Treasury yield", "the average 10-year U.S. Treasury yield for the month"),
}
PRIORITIES = (
    ("correct_temporal_risk", ("historical_feature_storage", "forecast_timing_adjustment")),
    ("evaluate_predictive_contribution", ("feature_ablation", "validation_strategy_improvement")),
    ("explore_optional_improvements", ("feature_substitution",)),
)


def _period(day, metadata):
    return period_label(day, metadata.get("frequency") or "")


def _point(record, day, cutoff):
    for observed, value, vintage in zip(record.observation_dates, record.observed_values, record.realtime_intervals):
        if observed == day and value is not None and vintage and vintage[0] <= cutoff <= vintage[1]:
            return value, vintage
    return None


def _observed_risks(features, historical, evidence):
    unavailable, unmatched, revised = {}, {}, {}
    for row in features:
        index = row["feature_index"]
        for finding in row["availability_findings"]:
            if finding.category not in ("observation_unavailable_by_cutoff", "actual_observation_unavailable", "explicit_missing_value"):
                continue
            for key in finding.evidence_ids:
                record = evidence[key]
                if record.query_mode == "availability_check":
                    for day in record.observation_dates:
                        if day > finding.forecast_cutoff or record.details.get("availability_by_date", {}).get(str(day)) in ("not_yet_available", "missing_value"):
                            unavailable[index, day, finding.forecast_cutoff] = {"evidence_ids": finding.evidence_ids}
                if record.query_mode == "reported_usage_check" and finding.category == "actual_observation_unavailable":
                    for day in finding.verified_observation_dates:
                        unavailable[index, day, finding.forecast_cutoff] = {"evidence_ids": finding.evidence_ids}
        for finding in row["revision_findings"]:
            for key in finding.evidence_ids:
                record = evidence[key]
                if record.query_mode == "reported_usage_check" and finding.category == "actual_future_vintage":
                    for day in finding.verified_observation_dates:
                        revised[index, day, finding.forecast_cutoff] = finding.evidence_ids
                if record.query_mode != "as_of_latest_comparison":
                    continue
                if finding.category == "no_comparable_versions" and record.details.get("matched") == 0:
                    for identity in unavailable:
                        feature_index, day, cutoff = identity
                        if (feature_index == index and cutoff == finding.forecast_cutoff
                                and finding.observation_start <= day <= finding.observation_end):
                            unmatched[identity] = finding.evidence_ids
                if finding.category == "historical_latest_difference":
                    for comparison in record.details.get("comparisons", ()):
                        if comparison["signed_difference"] and (record.details["comparison_vintage"] is None
                                or record.details["comparison_vintage"] > finding.forecast_cutoff):
                            revised[index, comparison["observation_date"], finding.forecast_cutoff] = finding.evidence_ids
    alternatives = {}
    for batch in historical:
        for row in batch["rows"]:
            scope = row["schedule"]
            identity = scope.feature_index, scope.observation_date, scope.forecast_cutoff
            if batch["role"] == "availability" and row["availability"] in ("not_yet_available", "explicit_missing"):
                unavailable[identity] = {"evidence_ids": row["evidence_ids"], "release": row.get("first_recorded_release"),
                                         "lag_days": row.get("publication_lag_days")}
                if row.get("eligible_alternative"):
                    alternatives[identity] = row["eligible_alternative"]
            if batch["role"] == "revision" and not row.get("execution_failures"):
                if (row.get("as_of_lookup_status") == row.get("comparison_lookup_status") == "verified"
                        and row.get("point_in_time_value") is None and row.get("comparison_value") is not None):
                    unmatched[identity] = row["evidence_ids"]
                if row.get("signed_difference") and (row.get("comparison_vintage") is None
                        or row["comparison_vintage"] > scope.forecast_cutoff):
                    revised[identity] = row["evidence_ids"]
    return unavailable, unmatched, revised, alternatives


def build_decision_context(features, indicators, historical, evidence, configuration, evaluation, remediation):
    """Only verified rows can support diagnoses and cutoff-valid replacements."""
    metadata = {row["feature_index"]: row for row in indicators}
    unavailable, unmatched, revised, scheduled = _observed_risks(features, historical, evidence)
    findings, corrections, alternative_checks = [], [], []
    searches = {(record.feature_index, record.forecast_cutoff): record for record in evidence.values()
                if record.query_mode == "earlier_eligibility_check"}
    scheduled_checks = {(row["schedule"].feature_index, row["schedule"].observation_date, row["schedule"].forecast_cutoff): row
                        for batch in historical if batch["role"] == "availability" for row in batch["rows"]}
    for (index, day, cutoff), risk in sorted(unavailable.items()):
        info = metadata.get(index, {})
        series = info.get("series_id")
        title = MEASUREMENTS.get(series, (info.get("title") or series, ""))[0]
        if not title:
            continue
        row = features[index]
        release_row = next((item for item in row["publication_lag"] if item["observation_date"] == day), {})
        release = risk.get("release") or release_row.get("first_recorded_release")
        revision_ids = unmatched.get((index, day, cutoff), ())
        finding = {"feature_index": index, "series_id": series, "title": title, "observation_date": day,
                   "period": _period(day, info), "cutoff": cutoff, "first_recorded_release": release,
                   "publication_lag_days": release_row.get("first_recorded_lag_days", risk.get("lag_days")),
                   "release_distance_days": (release - cutoff).days if release else None,
                   "evidence_ids": tuple(dict.fromkeys((*risk["evidence_ids"], *revision_ids))),
                   "revision_unquantifiable": bool(revision_ids)}
        findings.append(finding)
        alternative = scheduled.get((index, day, cutoff))
        if not alternative:
            alternative = next((item for item in row["recommended_eligible_alternatives"]
                                if item["cutoff"] == cutoff and "recommended_observation_date" in item), None)
        if alternative:
            key = alternative["evidence_id"]
            record = evidence.get(key)
            earlier = alternative.get("recommended_observation_date") or alternative.get("observation_date")
            verified = (_point(record, earlier, cutoff) if record and record.feature_index == index
                        and record.series_id == series and record.forecast_cutoff == cutoff and record.units
                        and record.retrieved_at and record.query_mode in ("earlier_eligibility_check", "schedule_eligible_alternative")
                        and earlier and earlier < day else None)
            if verified:
                value, vintage = verified
                corrections.append({**finding, "alternative_date": earlier, "alternative_period": _period(earlier, info),
                                    "value": value, "units": record.units, "vintage_interval": vintage,
                                    "alternative_evidence_id": key})
                alternative_checks.append({**finding, "status": "verified", "search_evidence_ids": (key,)})
                continue
        search = searches.get((index, cutoff))
        scheduled_row = scheduled_checks.get((index, day, cutoff), {})
        if search:
            status = search.details.get("alternative_status")
            ids = (search.evidence_id,)
        else:
            status = scheduled_row.get("alternative_status")
            ids = scheduled_row.get("evidence_ids", ())
        # A search claiming a replacement must also yield a cutoff-valid correction in this report.
        status = {"verified": "undelivered", "not_assessed": "not_searched", None: "not_searched"}.get(status, status)
        alternative_checks.append({**finding, "status": status, "search_evidence_ids": ids})

    affected = tuple(dict.fromkeys(item["title"] for item in findings))
    revision_names = tuple(dict.fromkeys(MEASUREMENTS.get(metadata.get(index, {}).get("series_id"),
                         (metadata.get(index, {}).get("title") or f"Feature {index + 1}", ""))[0]
                         for index, _, _ in revised))
    specification = json_data(configuration.get("model_specification")) or {}
    metrics = json_data(configuration.get("evaluation_configuration")) or {}
    model = specification.get("model_type") or specification.get("custom_model_name")
    target = specification.get("prediction_target")
    metric_names = tuple(value.upper() for value in (metrics.get("primary_metric"), *(metrics.get("secondary_metrics") or ())) if value)
    metric_text = " and ".join(metric_names)
    implications = []
    if affected:
        measures = tuple(dict.fromkeys(MEASUREMENTS.get(item["series_id"], ("", ""))[1] for item in findings))
        descriptions = " and ".join(measure for measure in measures if measure)
        inputs = " and ".join(affected)
        text = f"Using those observations of {inputs} would introduce information unavailable at the examined forecast cutoff."
        if descriptions:
            text += f" The affected observations measure {descriptions}."
        if model and target:
            text += f" In the proposed {model} forecast for {target}, these measurements could help describe economic conditions."
            if "xgboost" in model.lower():
                text += " Late releases could let tree splits and interactions use growth or price conditions that were unknown when the forecast was made." if set(
                    item["series_id"] for item in findings) == {"A191RL1Q225SBEA", "CPIAUCSL"} else (
                    " Late releases could let tree splits and interactions use measurements that were unknown at the forecast origin.")
        if model or target:
            text += f" This changes the information available in a backtest and can distort {metric_text or 'the evaluation metrics'}."
        if corrections:
            text += " Using the verified earlier observations restores the original information constraint for those inputs."
        implications.append({"text": text, "evidence_ids": tuple(dict.fromkeys(key for item in findings for key in item["evidence_ids"]))[:6]})
    if revision_names:
        implications.append({"text": f"Later archived values for {' and '.join(revision_names)} differ from their cutoff values. "
                             "Using the later values would change the input history; the archive comparison does not establish that they were used.",
                             "evidence_ids": tuple(dict.fromkeys(key for ids in revised.values() for key in ids))[:6]})

    recommendations = (remediation or {}).get("recommendations", ())
    candidates = [row for row in recommendations if row["validation_status"] == "candidate_model_improvement"]
    priorities = []
    for priority, categories in PRIORITIES:
        for category in categories:
            if category == "forecast_timing_adjustment" and findings and len(corrections) == len(findings):
                continue
            match = next((row for row in candidates if row["recommendation_category"] == category
                          and (row["supporting_evidence_ids"] or category == "validation_strategy_improvement")), None)
            if match:
                priorities.append({"priority": priority, "recommendation_id": match["recommendation_id"]})
                break

    plan = None
    if (evaluation or {}).get("status") == "evaluation_planned":
        model_label = model or "declared model"
        audited = tuple(dict.fromkeys((*affected, *revision_names)))
        scenarios = [{"title": f"Original {model_label} benchmark",
                      "design": "Reproduce the original feature construction and training specification on the matched forecast dates."}]
        if audited:
            scenarios.append({"title": f"Point-in-time-corrected {model_label}",
                              "design": f"Reconstruct {', '.join(audited)} at each original cutoff using cutoff-valid values or verified earlier periods. "
                                        "Exclude an input where no eligible replacement can be established. Keep the model and sample fixed for this comparison."})
            scenarios.extend({"title": f"Corrected {model_label} without {name}",
                              "design": f"Remove {name} alone from the corrected specification to test its incremental predictive value."}
                             for name in audited[:5])
        else:
            scenarios.append({"title": "Task-appropriate reference forecast",
                              "design": "Compare the proposed model with a simple reference forecast defined before evaluation."})
        plan = {"scenarios": scenarios, "target": target, "metrics": metric_names,
                "alignment": "Use the same forecast identities, cutoffs, target horizon and realized outcomes for every variant.",
                "chronology": "Train each fold only on earlier eligible features and outcomes already available then. Choose settings inside chronological training folds and score untouched later forecasts.",
                "required_inputs": "Supply the held-out prediction for each variant and the realized outcome keyed to the same forecast identity and cutoff."}

    return {"temporal_findings": findings, "implications": implications, "corrections": corrections,
            "alternative_checks": alternative_checks,
            "priorities": priorities, "validation_plan": plan}
