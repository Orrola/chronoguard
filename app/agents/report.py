"""Assemble scope-preserving audit reports from accepted specialist evidence."""

from dataclasses import dataclass, field
from datetime import date

from app.agents.context import RunContext
from app.audit.schemas import HistoricalAgentResult, RiskStatus as Risk, json_data
from app.audit.remediation import get_remediation_recommendations, verified_experiment_action
from app.audit.report_reasoning import build_decision_context
from app.audit.risk_registry import RISKS, RISK_BY_ROLE, risk_record
from app.audit.tools import period_end
from app.data.dataset_builder import FEATURES
from app.data.forecast_schedule import period_label


QUESTIONS = {
    "forecast_cutoff": "What is the historical forecast cutoff date?",
    "observation_period": "Which observation date or native-frequency range should be audited?",
    "economic_measurement": "Which economic concept, geography, units, frequency, and seasonal adjustment do you intend?",
    "series_selection": "Which FRED series matches the intended measurement?",
    "audit_dimension": "Should the investigation cover publication availability, revisions, or saved demo model impact?",
    "actual_usage": "Which values and source vintage were actually used, if this is a historical usage audit?",
    "impact_scope": "Should the predefined ChronoGuard OLS experiment be reviewed as a separate reference case?",
}


@dataclass(frozen=True, slots=True)
class AuditReport:
    status: str
    objective: tuple[str, ...]
    forecast_cutoff: date | None
    resolved_indicators: tuple[dict, ...]
    features: tuple[dict, ...]
    model_impact: tuple
    evidence_ids: tuple[str, ...]
    limitations: tuple[str, ...]
    clarification: tuple[str, ...]
    series_options: tuple[dict, ...]
    execution: dict
    run_id: str = ""
    configuration: dict = field(default_factory=dict)
    schedule: tuple = ()
    historical_results: tuple = ()
    unexamined: tuple = ()
    risk_registry: dict = field(default_factory=dict)
    evidence_registry: dict = field(default_factory=dict)
    model_evaluation: dict | None = None
    remediation: dict | None = None
    decision_context: dict = field(default_factory=dict)
    task_contract: dict = field(default_factory=dict)
    model_analysis: dict | None = None


def _dimension_risk(findings):
    return _risk_summary({finding.risk_status for finding in findings})


def _risk_summary(risks, *, complete=True):
    if Risk.CONFIRMED_LEAKAGE in risks:
        return Risk.CONFIRMED_LEAKAGE
    if Risk.POTENTIAL_RISK in risks:
        return Risk.POTENTIAL_RISK
    if complete and risks == {Risk.NO_LEAKAGE_DETECTED}:
        return Risk.NO_LEAKAGE_DETECTED
    return Risk.INSUFFICIENT_EVIDENCE if risks or not complete else "not_assessed"


def _feature_results(ctx, index):
    by_dimension = {role: [] for role in ("availability", "revision")}
    alternatives = {}
    vintages = {}
    lags = {}
    for item in ctx.specialists:
        if item.role not in by_dimension:
            continue
        for finding in item.result.findings:
            if ctx.evidence[finding.evidence_ids[0]].feature_index != index:
                continue
            for key in finding.evidence_ids:
                record = ctx.evidence[key]
                is_saved_alternative = (record.query_mode == "cached_demo_provenance" and
                                        record.details.get("version") == "point_in_time" and
                                        finding.category == "demo_unavailable_component_used")
                if (record.query_mode == "earlier_eligibility_check" or is_saved_alternative) and record.observation_dates:
                    alternatives[key] = {"evidence_id": key, "cutoff": record.forecast_cutoff,
                                         "observation_dates": record.observation_dates,
                                         "values": record.observed_values, "units": record.units}
                    if record.query_mode == "earlier_eligibility_check":
                        latest = record.observation_dates[-1]
                        frequency = ctx.resolved[index].frequency if index in ctx.resolved else ""
                        alternatives[key].update({"recommended_observation_date": latest,
                                                  "recommended_observation_period": period_label(latest, frequency),
                                                  "point_in_time_value": record.observed_values[-1],
                                                  "lookback_days": record.details["lookback_days"]})
                if item.role == "revision" and record.query_mode == "as_of" and record.retrieved_at:
                    for day, value, interval in zip(record.observation_dates, record.observed_values,
                                                    record.realtime_intervals, strict=True):
                        if value is not None and interval and interval[0] <= finding.forecast_cutoff <= interval[1]:
                            vintages[day] = {"observation_date": day, "forecast_cutoff": finding.forecast_cutoff,
                                            "as_of": finding.forecast_cutoff, "value": value,
                                            "units": record.units, "evidence_id": key}
                if record.query_mode == "initial_release" and index in ctx.resolved:
                    for day, first in zip(record.observation_dates, record.details.get("first_recorded_release_dates", ())):
                        end = period_end(day, ctx.resolved[index].frequency)
                        lags[day] = {"observation_date": day, "reference_end": end, "first_recorded_release": first,
                                     "first_recorded_lag_days": (first - end).days if first and end else None, "evidence_id": key}
            by_dimension[item.role].append(finding)
    availability = by_dimension["availability"]
    revision = by_dimension["revision"]
    availability_risk, revision_risk = (_dimension_risk(items) for items in (availability, revision))
    categories = {item.category for item in availability}
    if categories & {"actual_observation_unavailable", "observation_unavailable_by_cutoff", "demo_unavailable_component_used"}:
        historical, eligible = "not_fully_available", "not_eligible_for_examined_dates"
    elif categories & {"observations_available", "demo_component_availability_verified", "actual_vintage_verified"}:
        historical, eligible = "available_for_examined_dates", "eligible_for_examined_dates"
    elif "explicit_missing_value" in categories:
        historical, eligible = "explicit_missing_component", "not_eligible_for_examined_dates"
    else:
        historical = eligible = "unknown" if availability else "not_assessed"

    risks = {availability_risk, revision_risk}
    if Risk.CONFIRMED_LEAKAGE in risks:
        combined = Risk.CONFIRMED_LEAKAGE
    elif Risk.POTENTIAL_RISK in risks:
        combined = Risk.POTENTIAL_RISK
    elif Risk.NO_LEAKAGE_DETECTED in risks and Risk.INSUFFICIENT_EVIDENCE not in risks:
        combined = Risk.NO_LEAKAGE_DETECTED
    else:
        combined = Risk.INSUFFICIENT_EVIDENCE
    demo = ctx.plan.mode == "demo"
    exposures = {item.category for item in revision}
    if exposures & {"historical_latest_difference", "demo_revised_component_used", "actual_future_vintage"}:
        exposure = "difference_detected"
    elif exposures & {"no_sampled_difference", "demo_component_versions_match"}:
        exposure = "no_difference_in_examined_values"
    elif "recorded_version_history" in exposures:
        histories = [ctx.evidence[item.evidence_ids[0]].details for item in revision if item.category == "recorded_version_history"]
        exposure = "recorded_changes_detected" if any(row.get("recorded_numeric_changes_after_cutoff") for row in histories) else "history_examined"
    else:
        exposure = "unknown" if revision else "not_assessed"
    historical_rows = {role: [row for item in ctx.specialists if item.role == role and isinstance(item.result, HistoricalAgentResult)
                             for row in item.result.rows if row["schedule"].feature_index == index]
                       for role in by_dimension}
    statuses = {"availability": availability_risk, "revision": revision_risk}
    risks_by_id = {}
    requested_rows = {row.identity for row in ctx.validation.schedule if row.feature_index == index} if ctx.validation else set()
    for role, findings in by_dimension.items():
        rows = historical_rows[role]
        scope = {}
        if requested_rows and role in ctx.plan.dimensions:
            examined = {row["schedule"].identity for row in rows}
            resolved = {row["schedule"].identity for row in rows if
                        row["risk"]["status"] != Risk.INSUFFICIENT_EVIDENCE and not row.get("execution_failures")}
            completed = {row["schedule"].identity for item in ctx.specialists
                         if item.role == role and isinstance(item.result, HistoricalAgentResult) and item.result.status == "completed"
                         for row in item.result.rows if row["schedule"].feature_index == index}
            flags = {row["risk"]["status"] for row in rows}
            statuses[role] = _risk_summary(flags, complete=requested_rows <= (resolved & completed))
            scope = {"examined_status": _risk_summary(flags), "requested_count": len(requested_rows),
                     "examined_count": len(examined), "unexamined_schedule_identities": tuple(sorted(requested_rows - examined)),
                     "unresolved_schedule_identities": tuple(sorted(examined - resolved)),
                     "verified_safe_schedule_identities": tuple(sorted({row["schedule"].identity for row in rows
                                                                        if row["risk"]["status"] == Risk.NO_LEAKAGE_DETECTED}))}
        ids = tuple(dict.fromkeys((*[key for row in findings for key in row.evidence_ids],
                                  *[key for row in rows for key in row["evidence_ids"]])))
        dates = {day for row in findings for day in (row.verified_observation_dates or tuple(
                 day for key in row.evidence_ids if ctx.evidence[key].query_mode in ("availability_check", "as_of_latest_comparison",
                    "reported_usage_check", "recorded_version_check", "cached_demo_check") for day in ctx.evidence[key].observation_dates))}
        risks_by_id[RISK_BY_ROLE[role]] = risk_record(RISK_BY_ROLE[role], status=statuses[role], feature_index=index,
            dates=tuple(sorted(dates | {row["schedule"].observation_date for row in rows})),
            cutoffs=tuple(sorted({row.forecast_cutoff for row in findings} | {row["schedule"].forecast_cutoff for row in rows})),
            evidence_ids=ids, limitations=tuple(dict.fromkeys(
                [limit for row in findings for limit in row.evidence_limitations] +
                [limit for row in rows for limit in row["risk"]["limitations"]])), **scope)
    if requested_rows:
        combined = _risk_summary({statuses[role] for role in by_dimension if role in ctx.plan.dimensions})
        if historical_rows["availability"]:
            historical = eligible = "see_schedule_rows"
        if historical_rows["revision"]:
            exposure = "see_schedule_rows"
    return {"feature_index": index, "historical_availability": historical, "feature_eligibility": eligible,
            "revision_exposure": exposure, "availability_findings": tuple(availability), "revision_findings": tuple(revision),
            "actual_leakage_status": combined, "recommended_eligible_alternatives": tuple(alternatives.values()),
            "recommended_historical_vintages": tuple(vintages.values()), "publication_lag": tuple(lags.values()),
            "risks": risks_by_id, "usage_status_by_dimension": statuses,
            "usage_scope_by_dimension": {"availability": "saved_naive_demo", "revision": "saved_lag_adjusted_demo"} if demo else
            {"availability": "examined_custom_observations", "revision": "examined_custom_observations"},
            "scope_note": ("Demo dimensions describe different saved variants; the combined status flags findings across scenarios."
                           if demo else "Eligibility covers examined dates. Actual-usage conclusions cover only verified dates and dimensions.")}


def _metadata(row):
    return {"series_id": row.series_id, "title": row.title, "units": row.units, "frequency": row.frequency,
            "seasonal_adjustment": row.seasonal_adjustment, "retrieved_at": row.retrieval.retrieved_at,
            "source": row.retrieval.source_endpoint}


def build_report(ctx: RunContext, *, evidence_ids=(), clarification=(), lead_usage=None, include_remediation=True):
    if any(key not in ctx.evidence for key in evidence_ids):
        raise ValueError("The report cites unknown or fabricated evidence.")
    plan = ctx.plan
    features = tuple(_feature_results(ctx, index) for index in range(len(plan.features))) if plan else ()
    indicators = []
    if plan:
        for index, spec in enumerate(plan.features):
            if index in ctx.resolved:
                indicators.append({"feature_index": index, "feature": spec.name, **_metadata(ctx.resolved[index]),
                                   "usage": spec.usage_declaration})
            elif spec.demo_version:
                feature = next(item for item in FEATURES if item.name == spec.name)
                indicators.append({"feature_index": index, "feature": spec.name, "series_id": feature.series_id,
                                   "transformation": feature.transformation, "source": "data/demo/build_manifest.json",
                                   "usage": "saved_demo"})
    impact = tuple(finding for item in ctx.specialists if item.role == "model_impact" for finding in item.result.findings)
    historical = tuple({"role": item.role, "status": item.result.status, "rows": item.result.rows,
                        "summaries": item.result.summaries, "unexamined": item.result.unexamined}
                       for item in ctx.specialists if isinstance(item.result, HistoricalAgentResult))
    selected_ids = tuple(dict.fromkeys((*evidence_ids, *(key for item in ctx.specialists for finding in item.result.findings
              for key in finding.evidence_ids), *(key for item in historical for row in item["rows"] for key in row["evidence_ids"]))))
    limits = ["Findings apply to the observations and dimensions explicitly examined.",
              "ALFRED first recorded availability is archival evidence."]
    if plan and plan.mode == "demo" and plan.cutoff:
        limits.append("Feature findings are for one saved demo cutoff. Model-impact summaries cover the saved evaluation period.")
    if any(indicator.get("series_id") in ("A191RL1Q225SBEA", "CPIAUCSL", "UNRATE", "FEDFUNDS", "GS10")
           and indicator.get("usage") != "saved_demo" for indicator in indicators):
        limits.append("The supported canonical demo identifiers describe U.S. macroeconomic series.")
    limits.extend(ctx.errors)
    validation = ctx.validation
    evaluation = validation.evaluation if validation else {}
    configuration = {"mode": validation.mode if validation else plan.mode if plan else None,
                     "granularity": validation.request.granularity if validation else plan.granularity if plan else None,
                     "depth": validation.request.depth if validation else plan.depth if plan else None,
                     "dimensions": validation.request.dimensions if validation else plan.dimensions if plan else (),
                     "validation_status": validation.status if validation else None,
                     "historical_schedule": validation.request.schedule if validation else None,
                     "query_plan": validation.query_plan if validation else {},
                     **({"model_specification": evaluation.get("model_specification"),
                         "evaluation_configuration": evaluation.get("evaluation_configuration")}
                        if evaluation else {}),
                     "feature_inputs": tuple({"index": index, "name": spec.name, "series_id": spec.series_id,
                                               "observation_start": spec.observation_start, "observation_end": spec.observation_end,
                                               "usage": spec.usage_declaration, "reported_vintage": spec.actual_vintage,
                                               "reported_values": spec.actual_values, "comparison_vintage": spec.comparison_vintage,
                                               "demo_version": spec.demo_version, "measurement": spec.measurement}
                                              for index, spec in enumerate(validation.request.features if validation else plan.features if plan else ()))}
    schedule = validation.schedule if validation else ()
    unexamined = tuple({"role": role, "schedule_identities": tuple(row.identity for row in schedule if row.identity not in
                        {entry["schedule"].identity for batch in historical if batch["role"] == role for entry in batch["rows"]})}
                       for role in configuration["dimensions"] if schedule and role in RISK_BY_ROLE)
    questions = tuple(QUESTIONS[name] for name in clarification) or (validation.issues if validation and validation.status != "verified" else ())
    model_evaluation = None
    if impact:
        for finding in impact:
            if finding.scope == "custom_evaluation" or "model_evaluation" in finding.results:
                data = finding.results.get("model_evaluation", finding.results)
                model_evaluation = {**data, "evidence_ids": finding.evidence_ids}
                if finding.category in ("compare_model_performance", "compare_metric_results", "compute_model_metrics"):
                    break
    if model_evaluation is None and evaluation.get("evaluation_mode"):
        if impact and evaluation["evaluation_mode"] == "predefined_experiment":
            model_evaluation = {**evaluation, "status": "diagnostics_verified", "readiness": "diagnostics_verified",
                                "diagnostic_categories": tuple(item.category for item in impact),
                                "metrics": [], "applicable_risk_ids": [],
                                "evidence_ids": tuple(key for item in impact for key in item.evidence_ids)}
        else:
            readiness = "unsupported_evaluation" if validation.status != "verified" else "evaluation_not_completed"
            model_evaluation = {**evaluation, "status": readiness, "readiness": readiness, "issues": validation.issues,
                                "metrics": [], "applicable_risk_ids": [], "evidence_ids": []}
    remediation = None
    options = validation.request.remediation if validation else None
    if options and include_remediation:
        recommendations, saved, sources = [], None, []
        received_options = False
        for finding in impact:
            data = finding.results.get("remediation")
            if data:
                sources.extend(finding.evidence_ids)
                if data["scope"] == "saved_experiment":
                    saved = data
                    action = verified_experiment_action(data, finding.evidence_ids[0])
                    if action:
                        recommendations.append(action)
                else:
                    recommendations.extend(data["recommendations"])
                    received_options = True
        if options.include_remediation_recommendations and not received_options:
            recommendation_scope = {"features": features, "resolved_indicators": indicators, "historical_results": historical,
                                    "evidence_registry": ctx.evidence, "configuration": configuration}
            recommendations.extend(get_remediation_recommendations(recommendation_scope,
                evaluation.get("model_specification"), evaluation.get("evaluation_configuration"))["recommendations"])
        sources.extend(key for row in recommendations for key in row["supporting_evidence_ids"])
        remediation = {"scope": "saved_experiment" if options.inspect_predefined_remediation else "recommendation_only",
                       "status": saved["status"] if saved else "unavailable" if options.inspect_predefined_remediation else "recommendation_only",
                       "model_specification": evaluation.get("model_specification"),
                       "supporting_risk_ids": sorted({risk for row in recommendations for risk in row["applicable_risk_ids"]}),
                       "recommendations": recommendations, "experiment": saved, "evidence_ids": tuple(dict.fromkeys(sources)),
                       "limitations": ("Customer models are not trained. Performance gains are not guaranteed.",)}
    decision_context = (build_decision_context(features, indicators, historical, ctx.evidence, configuration, model_evaluation, remediation)
                        if include_remediation else {})
    analysis = next((item.result.analysis for item in reversed(ctx.specialists)
                     if item.role == "model_impact" and item.result.analysis), None)
    return AuditReport(ctx.status, configuration["dimensions"], plan.cutoff if plan else validation.request.forecast_cutoff if validation else None, tuple(indicators),
                       features, impact, selected_ids, tuple(dict.fromkeys(limits)), questions,
                       tuple(_metadata(row) for row in ctx.candidates.values())[:8] if clarification else (), ctx.summary(lead_usage),
                       ctx.run_id, configuration, schedule, historical, unexamined, dict(RISKS), dict(ctx.evidence), model_evaluation, remediation,
                       decision_context, model_analysis=analysis)
