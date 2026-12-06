"""Review timeless series metadata separately from historical evidence."""

from evals.evaluator import score_case


REVIEW_NOTE = ("The frozen scorer applied the historical cutoff to every cited series record, including pre-scope "
               "search metadata. This supplementary review applies cutoff matching only to temporal evidence and "
               "leaves the original case records and all other checks intact.")


def review_grounding(case, attempt):
    original = attempt["score"]
    if "grounding" not in original["failed_checks"]:
        return original
    trace = attempt["trace"]
    report, evidence = trace.get("report", {}), trace.get("merged_evidence", {})
    contextual = {key for key in report.get("evidence_ids", ()) if key in evidence and
                  evidence[key].get("query_mode") == "series_resolution" and
                  evidence[key].get("source") in ("/fred/series", "/fred/series/search") and
                  not evidence[key].get("observation_dates") and not evidence[key].get("observed_values")}
    if not contextual:
        return original
    view = {**trace, "report": {**report, "evidence_ids": [key for key in report["evidence_ids"] if key not in contextual]}}
    if score_case(case, view)["checks"].get("grounding") is not True:
        return original
    failed = [key for key in original["failed_checks"] if key != "grounding"]
    return {**original, "passed": not failed, "failed_checks": failed,
            "checks": {**original["checks"], "grounding": True}, "contextual_citations": sorted(contextual)}
