"""Frozen backend acceptance assertions, independent of agent wording."""

from datetime import datetime
from math import isclose


def assess(case, report, catalog=None):
    checks = {}
    def check(name, value):
        checks[name] = bool(value)

    expected = case["expected"]
    features, evidence = report["features"], report["evidence_registry"]
    execution = report["execution"]
    rows = {item["role"]: item for item in report["historical_results"]}
    check("all_evidence_references_resolve", set(report["evidence_ids"]) <= evidence.keys())
    check("fixed_risk_registry", set(report["risk_registry"]) == {"R01", "R02"})
    if expected in ("unsupported_indicator", "query_budget_exceeded"):
        check("expected_rejection", report["status"] == "clarification_required" and
              report["configuration"]["validation_status"] == expected and bool(report["clarification"]))
        check("no_delegation", not execution["agent_executions"] and not report["model_impact"])
        if expected == "query_budget_exceeded":
            plan = report["configuration"]["query_plan"]
            check("budget_before_api", not plan["accepted"] and plan["feature_cutoff_pairs"] == 300 and
                  execution["fred_http_requests"] == 0)
        return checks
    check("completed", report["status"] == "completed")
    if expected == "full_availability" and features:
        feature = features[0]
        check("r01_temporal_risk", feature["risks"]["R01"]["status"] == "POTENTIAL_RISK" and
              feature["feature_eligibility"] == "not_eligible_for_examined_dates" and feature["risks"]["R02"]["status"] == "not_assessed")
        check("first_recorded_release", any(item["first_recorded_release"] == "2024-04-25" and item["first_recorded_lag_days"] == 25
                                           for item in feature["publication_lag"]))
        alternatives = feature["recommended_eligible_alternatives"]
        check("eligible_pit_alternative", any(item["cutoff"] == "2024-03-31" and item["observation_dates"][-1] == "2023-10-01"
                                            and item["values"][-1] == "3.4" and item["evidence_id"] in evidence
                                            for item in alternatives if item["observation_dates"] and item["values"]))
    if expected in ("multi_feature", "mixed_usage", "unseen_series"):
        requested = case["request"]["features"]
        check("requested_series_and_independent_usage", [(item["series_id"], item["usage"]) for item in report["resolved_indicators"]] ==
              [(item["series_id"], item["usage"]) for item in requested])
        check("feature_evidence_identity", len(features) == len(requested) and all(
            all(evidence[key]["series_id"] == spec["series_id"] and evidence[key]["feature_index"] == index
                for risk in feature["risks"].values() for key in risk["evidence_ids"])
            for index, (spec, feature) in enumerate(zip(requested, features))))
        if expected == "multi_feature":
            check("native_frequency_preserved", {item["frequency"] for item in report["resolved_indicators"]} == {"Monthly", "Quarterly"})
            check("all_indicators_have_cutoff_evidence", len(features) == 3 and all(item["availability_findings"] for item in features))
        elif expected == "mixed_usage":
            check("reported_leakage_is_not_transferred", len(features) == 2 and
                  features[0]["risks"]["R02"]["status"] == "CONFIRMED_LEAKAGE" and
                  features[1]["risks"]["R02"]["status"] != "CONFIRMED_LEAKAGE")
        elif expected == "unseen_series":
            check("live_catalog_and_observation", catalog and catalog["coverage"]["status"] == "verified" and
                  catalog["coverage"]["vintage_coverage"]["count"] > 0 and catalog["periods"]["periods"] and
                  catalog["search"]["indicators"][0]["series_id"] == case["catalog_series"] and
                  len(features) == 1 and features[0]["historical_availability"] == "available_for_examined_dates")
    if expected.startswith("schedule_") or expected == "parallel_schedule":
        schedule = report["schedule"]
        identities = {row["identity"] for row in schedule}
        check("deterministic_complete_schedule", len(schedule) == len(identities) == 3 and schedule[0]["observation_period"] == "2023 Q4")
        check("same_pair_coverage", set(rows) == set(case["request"]["dimensions"]) and all(
            {entry["schedule"]["identity"] for entry in batch["rows"]} == identities and not batch["unexamined"]
            for batch in rows.values()))
        if "availability" in rows:
            values = rows["availability"]["summaries"]["0"]["statistics"]
            check("availability_statistics", values["requested"] == values["assessed"] == values["lag_sample_size"] == 3
                  and values["lag_min_days"] <= values["lag_median_days"] <= values["lag_p95_days"] <= values["lag_max_days"])
        if "revision" in rows:
            values = rows["revision"]["summaries"]["0"]["statistics"]
            check("matched_signed_revision", values["matched"] == 3 and values["changed"] >= 1 and all(
                isclose(float(row["comparison_value"]) - float(row["point_in_time_value"]), float(row["signed_difference"]), abs_tol=1e-9)
                for row in rows["revision"]["rows"]))
        if expected == "parallel_schedule":
            agents = {item["role"]: item for item in execution["agent_executions"]}
            check("genuine_overlap", len(agents) == 2 and max(datetime.fromisoformat(item["started_at"]) for item in agents.values()) <
                  min(datetime.fromisoformat(item["finished_at"]) for item in agents.values()))
            lookups = {}
            for item in evidence.values():
                if item["query_mode"] == "schedule_as_of":
                    lookups.setdefault(item["details"]["schedule_identity"], []).append(item["retrieved_at"])
            check("cutoff_snapshot_reuse", len(lookups) == 3 and all(len(stamps) == 2 and stamps[0] == stamps[1] and stamps[0]
                                                                  for stamps in lookups.values()))
    if expected == "reliability":
        check("actual_training_label_evidence", any(item["category"] == "inspect_training_provenance" and
              item["results"]["used_training_rows_across_folds"] == 608 and
              item["results"]["minimum_training_rows"] == 23 and item["results"]["maximum_training_rows"] == 41
              for item in report["model_impact"]))
    if expected == "full_demo":
        check("four_agent_execution", {item["role"] for item in execution["agent_executions"]} == {"availability", "revision", "model_impact"})
        performances = [item for item in report["model_impact"] if item["category"] == "compare_model_performance" and
                        item["results"]["investigation_topic"] == "overall"]
        check("saved_metric_and_risk_mapping", any(item["scope"] == "predefined_demo" and
              item["results"]["risk_to_model_pairs"] == {"R01": ["naive", "lag_adjusted"], "R02": ["lag_adjusted", "point_in_time"]} and
              item["results"]["sample_sizes"] == {"common_out_of_sample_cutoffs":19,"saved_predictions":57,"aligned_forecast_rows":43} and
              all(isclose(row["rmse"], expected_rmse, abs_tol=1e-6) for row, expected_rmse in
                  zip(item["results"]["metrics"], (.836377, 1.146983, 1.167916), strict=True)) for item in performances))
    return checks
