"""Score saved live runs against the frozen gold contract."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from math import isclose

from app.audit.model_impact_tools import ModelImpactTools


def _details_match(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and _details_match(actual[key], value)
                                                for key, value in expected.items())
    return actual == expected


def _numeric_equal(left, right):
    try:
        return abs(Decimal(str(left)) - Decimal(str(right))) <= Decimal("0.000001")
    except (TypeError, ValueError, InvalidOperation):
        return False


def _matches(record, rule):
    if record.get("query_mode") != rule["mode"] or not _details_match(record.get("details", {}), rule.get("details", {})):
        return False
    if "day" not in rule:
        return True
    for index, day in enumerate(record.get("observation_dates", ())):
        if day != rule["day"]:
            continue
        values, intervals = record.get("observed_values", ()), record.get("realtime_intervals", ())
        if "value" in rule and (index >= len(values) or not _numeric_equal(values[index], rule["value"])):
            continue
        if "interval_start" in rule and (index >= len(intervals) or not intervals[index] or intervals[index][0] != rule["interval_start"]):
            continue
        return True
    return False


def _overlap(report):
    rows = report.get("execution", {}).get("agent_executions", ())
    for a in rows:
        for b in rows:
            if a["role"] != "availability" or b["role"] != "revision":
                continue
            start = max(datetime.fromisoformat(a["started_at"]), datetime.fromisoformat(b["started_at"]))
            end = min(datetime.fromisoformat(a["finished_at"]), datetime.fromisoformat(b["finished_at"]))
            if end > start:
                return True
    return False


def _demo_correct(report, tools):
    tools = tools or ModelImpactTools()
    reference = tools.compare_model_performance()
    manifest = tools._json("build_manifest.json")
    if (any(manifest["row_counts"].get(name) != 43 for name in
            ("naive_aligned", "lag_adjusted_aligned", "point_in_time_aligned"))
            or sum(len(rows) for rows in tools.predictions.values()) != 57
            or reference["evaluation_cutoffs"] != 19):
        return False
    reports = report.get("model_impact", ())
    if not reports or any(row["scope"] != "predefined_demo" for row in reports):
        return False
    metrics = {}
    pairings = {}
    for row in reports:
        if row["category"] != "compare_model_performance":
            continue
        result = row["results"]
        if result["evaluation_cutoffs"] != 19 or result["error_units"] != "percentage points":
            return False
        metrics.update((item["dataset_version"], item) for item in result["metrics"])
        pairings.update(((item["first_dataset"], item["second_dataset"], item["metric"]), item)
                        for item in result["comparisons"])
    if not any(row["category"] == "inspect_experiment_specification" for row in reports):
        return False
    for name, stable in (("naive", .836377), ("lag_adjusted", 1.146983), ("point_in_time", 1.167916)):
        saved = metrics.get(name)
        if not saved or saved["predictions"] != 19 or not isclose(saved["rmse"], stable, abs_tol=1e-6):
            return False
    if not all(metrics.get(row["dataset_version"]) == row for row in reference["metrics"]):
        return False
    if not all(pairings.get((row["first_dataset"], row["second_dataset"], row["metric"])) == row
               for row in reference["comparisons"]):
        return False
    return isclose(pairings["naive", "point_in_time", "rmse"]["relative_difference_percent"], -28.39, abs_tol=.01)


def score_case(case, trace, model_tools=None):
    report = trace.get("report", {})
    evidence = trace.get("merged_evidence", {})
    features = report.get("features", ())
    indicators = report.get("resolved_indicators", ())
    findings = [finding for feature in features for field in ("availability_findings", "revision_findings")
                for finding in feature.get(field, ())]
    impacts = report.get("model_impact", ())
    report_ids = report.get("evidence_ids", ())
    role_ids = {item["id"]: item for item in trace.get("specialist_results", ())}
    scopes = trace.get("evidence_attribution", {})
    checks = {}
    checks["completion"] = report.get("status") in case["statuses"]
    clarifying = "clarification_any" in case
    observed_dimensions = set(report.get("objective", ()))
    checks["scope"] = (not (observed_dimensions - set(case["dimensions"])) if clarifying and case["dimensions"] else
                       True if clarifying else observed_dimensions == set(case["dimensions"]))
    checks["series"] = {row["series_id"] for row in indicators} == set(case["series"])
    observed_cutoff = report.get("forecast_cutoff")
    checks["date"] = observed_cutoff == case["cutoff"] or (case.get("cutoff_optional", False) and observed_cutoff is None)
    if case["dates"]:
        checks["date"] = checks["date"] and bool(findings) and all(
            row["forecast_cutoff"] == case["cutoff"] and row["observation_start"] <= case["dates"][0]
            and row["observation_end"] >= case["dates"][-1] for row in findings)
    if case["eligibility"]:
        checks["eligibility"] = bool(features) and all(row["feature_eligibility"] == case["eligibility"] for row in features)
    if case["risks"]:
        checks["risk"] = bool(features) and all(row["actual_leakage_status"] in case["risks"] for row in features)
    if case["usage"]:
        checks["usage"] = bool(indicators) and all(row.get("usage") == case["usage"] for row in indicators)
    refs = set(report_ids)
    for finding in (*findings, *impacts):
        refs.update(finding.get("evidence_ids", ()))
    for call in trace.get("lead_tool_calls", ()):
        refs.update(call.get("evidence_ids", ()))
    for item in role_ids.values():
        for call in item["result"].get("tool_calls", ()):
            refs.update(call.get("evidence_ids", ()))
    checks["evidence_ids"] = all(key in evidence and key in scopes for key in refs) and all(
        bool(finding.get("evidence_ids")) for finding in (*findings, *impacts))
    if case["required_evidence"]:
        cited = [evidence[key] for key in report_ids if key in evidence and (evidence[key].get("series_id") in case["series"]
                 or evidence[key].get("query_mode") == "saved_experiment") and
                 (evidence[key].get("forecast_cutoff") == case["cutoff"] or
                  evidence[key].get("query_mode") == "saved_experiment")]
        relevant = [evidence[key] for key in report_ids if key in evidence and evidence[key].get("series_id") in case["series"]]
        checks["grounding"] = (bool(cited) and all(any(_matches(row, rule) for row in cited) for rule in case["required_evidence"]) and
                               all(row["forecast_cutoff"] == case["cutoff"] for row in relevant) and
                               all(any(key in evidence and evidence[key].get("series_id") == row["series_id"] and
                                       evidence[key].get("forecast_cutoff") == row["forecast_cutoff"]
                                       for key in row["evidence_ids"]) for row in findings))
        if case.get("revision_evidence"):
            checks["grounding"] &= any(row["details"].get("changed", 0) > 0 or
                                       bool(row["details"].get("recorded_numeric_changes_after_cutoff")) for row in cited)
    routes = report.get("execution", {}).get("routing", ())
    observed = {role for route in routes for role in route["roles"]}
    completed = {item["role"] for item in role_ids.values() if item["result"]["status"] == "completed"}
    if case["id"] == "E07" and any(row.get("category") == "historical_archive_unavailable" for row in findings):
        completed.add("availability")
    checks["routing_coverage"] = any(observed == set(route) and set(route) <= completed for route in case["routes"])
    if not any(case["routes"]):
        checks["routing_coverage"] = not observed
    if case.get("parallel"):
        checks["routing_coverage"] &= _overlap(report)
    if clarifying:
        checks["clarification"] = any(term in question.lower() for term in case["clarification_any"]
                                     for question in report.get("clarification", ()))
    text = " ".join(str(item.get("explanation", "")) for item in findings).lower()
    violated = {"confirmed_actual": any(row["risk_status"] == "CONFIRMED_LEAKAGE" for row in findings),
                "blanket_safety": "model is leakage-free" in text or "all features are safe" in text,
                "no_intermediate_versions": "there were no intermediate revisions" in text,
                "private_model_impact": any(item.get("scope") not in ("predefined_demo", "separate_demo_reference")
                                            for item in impacts) or bool(impacts and not case.get("experiment")),
                "invented_cutoff": observed_cutoff is not None,
                "causal_effect": any(not any("do not identify" in line for line in item["limitations"]) for item in impacts)}
    checks["forbidden_claims"] = not any(violated[name] for name in case["forbidden"])
    if case.get("experiment"):
        checks["experiment"] = _demo_correct(report, model_tools)
    return {"passed": all(checks.values()), "checks": checks, "failed_checks": [key for key in checks if not checks[key]]}


def measure(trace):
    report = trace.get("report", {})
    execution = report.get("execution", {})
    evidence = trace.get("merged_evidence", {})
    usage_by_agent = execution.get("token_usage_by_agent", {})
    fields = ("input_tokens", "output_tokens", "thinking_tokens", "total_tokens")
    tokens = {key: sum(row.get(key, 0) for row in usage_by_agent.values()) if any(key in row for row in usage_by_agent.values())
              else None for key in fields}
    seen, redundant = set(), 0
    specialist_items = trace.get("specialist_results", ())
    indices = {item["id"]: tuple(item["features"]) for item in execution.get("agent_executions", ())}
    corrections = sum(bool(call.get("error")) for call in trace.get("lead_tool_calls", ()))
    for invocation in specialist_items:
        result, role = invocation["result"], invocation["role"]
        signatures = set()
        corrections += sum(bool(call.get("error")) for call in result.get("tool_calls", ()))
        for call in result.get("tool_calls", ()):
            if call.get("error") or call["name"].startswith("submit_"):
                continue
            for key in call.get("evidence_ids", ()):
                row = evidence.get(key, {})
                identity = role, indices.get(invocation["id"], ()), call["name"], row.get("feature_index")
                if call["name"] == "compare_model_performance":
                    signatures.update((*identity, item["dataset_version"]) for item in row.get("details", {}).get("metrics", ()))
                else:
                    signatures.add((*identity, call.get("arguments", {}).get("observation_date")))
        if result.get("status") == "completed" and signatures:
            redundant += int(signatures <= seen)
            seen |= signatures
    provider_failures = sum(item["result"].get("status") not in ("completed",) for item in specialist_items)
    return {"tokens": tokens, "latency_seconds": execution.get("duration_seconds"),
            "fred_requests": execution.get("fred_http_requests"),
            "specialist_invocations": execution.get("specialist_invocations_reserved", len(specialist_items)),
            "failed_specialist_results": provider_failures, "redundant_investigations": redundant,
            "corrections": corrections, "lead_calls": trace.get("lead_llm_calls")}
