"""Run and retain actual Vertex AI evaluation attempts."""

import csv
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from statistics import mean, median
from time import perf_counter

from app.agents.context import ExecutionBudget
from app.agents.lead_agent import run_audit
from app.agents.vertex import VertexBackend
from evals.evaluator import measure, score_case
from evals.grounding_review import REVIEW_NOTE, review_grounding
from scripts.test_multi_agent_live import _trace


ROOT = Path(__file__).resolve().parents[1]
GOLD = ROOT / "evals" / "cases.json"
OUTPUT = ROOT / "data" / "diagnostics" / "evaluation"


def _digest(paths):
    digest = sha256()
    for path in sorted(paths):
        digest.update(str(path.relative_to(ROOT)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _now():
    return datetime.now(timezone.utc).isoformat()


def _write(path, data):
    staging = path.with_suffix(path.suffix + ".tmp")
    staging.write_text(json.dumps(data, indent=2, ensure_ascii=True, allow_nan=False) + "\n", encoding="utf-8")
    staging.replace(path)


def _case(case, backend, budget):
    started_at, start = _now(), perf_counter()
    try:
        trace = _trace(case["id"], run_audit(case["request"], backend, budget=budget))
    except Exception as error:
        trace = {"case": case["id"], "report": {"status": "execution_failed"}, "error_type": type(error).__name__}
    elapsed = perf_counter() - start
    try:
        score = score_case(case, trace)
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError) as error:
        score = {"passed": False, "checks": {"scoring": False}, "failed_checks": ["scoring"], "error_type": type(error).__name__}
    metrics = measure(trace)
    metrics["latency_seconds"] = elapsed
    return {"id": case["id"], "development_seen": case["development_seen"], "category": case["category"],
            "started_at": started_at, "finished_at": _now(), "score": score, "metrics": metrics, "trace": trace}


def run_phase(phase, case_ids=(), jobs=3):
    if not phase or not phase.replace("_", "").isalnum() or not 1 <= jobs <= 4:
        raise ValueError("Use an alphanumeric phase name and one to four workers.")
    cases = json.loads(GOLD.read_text(encoding="utf-8"))["cases"]
    requested = set(case_ids)
    if requested - {case["id"] for case in cases}:
        raise ValueError("Unknown evaluation case ID.")
    budget, backend = ExecutionBudget(), VertexBackend()
    config = {"model": backend.model, "location": backend.location, "authentication": "Vertex AI ADC",
              "budgets": asdict(budget), "workers": jobs, "attempts_per_case": 1,
              "gold_sha256": sha256(GOLD.read_bytes()).hexdigest(),
              "criteria_sha256": _digest((ROOT / "evals" / "evaluator.py", ROOT / "evals" / "PROTOCOL.md")),
              "application_sha256": _digest((*ROOT.joinpath("app").rglob("*.py"), ROOT / "requirements.txt"))}
    OUTPUT.mkdir(parents=True, exist_ok=True)
    path = OUTPUT / f"{phase}_results.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {
        "phase": phase, "configuration": config, "started_at": _now(), "cases": []}
    if data["configuration"] != config:
        raise ValueError("This phase has a different frozen configuration. Use a new phase name.")
    completed = {item["id"]: item for item in data["cases"]}
    pending = [case for case in cases if (not requested or case["id"] in requested) and case["id"] not in completed]
    if not path.exists():
        _write(path, data)
    with ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="evaluation") as pool:
        futures = {pool.submit(_case, case, backend, budget): case["id"] for case in pending}
        for future in as_completed(futures):
            result = future.result()
            completed[result["id"]] = result
            data["cases"] = [completed[case["id"]] for case in cases if case["id"] in completed]
            data["last_completed_at"] = _now()
            _write(path, data)
            print(f"{phase} {result['id']}: {'PASS' if result['score']['passed'] else 'FAIL'}; "
                  f"{result['trace']['report']['status']}; {', '.join(result['score']['failed_checks']) or 'all checks met'}.", flush=True)
    print(f"{phase}: saved {len(completed)}/{len(cases)} original case records.", flush=True)


def _summarize(rows):
    numerators, denominators = Counter(), Counter()
    for row in rows:
        for name, passed in row["score"]["checks"].items():
            numerators[name] += passed
            denominators[name] += 1
    latency = [row["metrics"]["latency_seconds"] for row in rows]
    return {"cases": len(rows), "passes": sum(row["score"]["passed"] for row in rows),
            "success_rate": sum(row["score"]["passed"] for row in rows) / len(rows),
            "check_rates": {key: {"passed": numerators[key], "applicable": count, "rate": numerators[key] / count}
                            for key, count in denominators.items()},
            "mean_latency_seconds": mean(latency), "median_latency_seconds": median(latency),
            "totals": {key: sum(row["metrics"].get(key) or 0 for row in rows) for key in
                       ("fred_requests", "specialist_invocations", "redundant_investigations", "corrections", "failed_specialist_results")},
            "unknown_fred_counts": sum(row["metrics"].get("fred_requests") is None for row in rows),
            "tokens": {key: sum(row["metrics"]["tokens"].get(key) or 0 for row in rows) for key in
                       ("input_tokens", "output_tokens", "thinking_tokens", "total_tokens")},
            "missing_total_token_counts": sum(row["metrics"]["tokens"]["total_tokens"] is None for row in rows)}


def _estimate_cost(tokens, pricing):
    if tokens["input_tokens"] is None or tokens["total_tokens"] is None:
        return None
    return (pricing["input_usd_per_million"] * tokens["input_tokens"] + pricing["output_usd_per_million"] *
            ((tokens["output_tokens"] or 0) + (tokens["thinking_tokens"] or 0))) / 1_000_000


def build_comparison(before="baseline", after="optimized"):
    files = [json.loads((OUTPUT / f"{phase}_results.json").read_text(encoding="utf-8")) for phase in (before, after)]
    configurations = [{key: value for key, value in item["configuration"].items() if key != "application_sha256"} for item in files]
    if configurations[0] != configurations[1]:
        raise ValueError("Comparison requires identical model, budget, and gold configuration.")
    cases = [{row["id"]: row for row in file["cases"]} for file in files]
    gold_cases = {row["id"]: row for row in json.loads(GOLD.read_text(encoding="utf-8"))["cases"]}
    required = set(gold_cases)
    if any(set(phase) != required for phase in cases):
        raise ValueError("Comparison requires all original cases in both phases.")
    pricing = json.loads((ROOT / "evals" / "pricing.json").read_text(encoding="utf-8"))
    if any(configurations[0][field] != pricing[field] for field in ("model", "location")):
        pricing = None
    rows = []
    review = {"baseline": {}, "optimized": {}}
    for case in sorted(required):
        row = {"case": case}
        for label, phase in zip(("baseline", "optimized"), cases, strict=True):
            result = phase[case]
            reviewed = review_grounding(gold_cases[case], result)
            review[label][case] = reviewed
            row.update({f"{label}_passed": result["score"]["passed"],
                        f"{label}_passed_grounding_review": reviewed["passed"],
                        f"{label}_status": result["trace"]["report"]["status"],
                        f"{label}_failed_checks": ";".join(result["score"]["failed_checks"]),
                        f"{label}_tokens": result["metrics"]["tokens"]["total_tokens"],
                        **{f"{label}_{name}": result["metrics"][name] for name in
                           ("latency_seconds", "fred_requests", "corrections", "specialist_invocations", "redundant_investigations")}})
            if pricing:
                row[f"{label}_estimated_usd"] = _estimate_cost(result["metrics"]["tokens"], pricing)
        for name in ("tokens", "latency_seconds", "fred_requests", "corrections", "specialist_invocations", "redundant_investigations"):
            first, second = row[f"baseline_{name}"], row[f"optimized_{name}"]
            row[f"delta_{name}"] = second - first if first is not None and second is not None else None
            row[f"relative_pct_{name}"] = 100 * (second - first) / first if first and second is not None else None
        rows.append(row)
    with (OUTPUT / "comparison.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    baseline, optimized = (_summarize(list(phase.values())) for phase in cases)
    comparison = {"configuration": configurations[0], "baseline": baseline, "optimized": optimized,
                  "regressions": [row["case"] for row in rows if row["baseline_passed"] and not row["optimized_passed"]],
                  "improved_cases": [row["case"] for row in rows if not row["baseline_passed"] and row["optimized_passed"]],
                  "phase_names": [before, after]}
    comparison["supplementary_grounding_review"] = {"method": REVIEW_NOTE, "phases": {
        label: {"passes": sum(score["passed"] for score in results.values()),
                "changed_cases": {key: item for key, item in results.items() if "contextual_citations" in item}}
        for label, results in review.items()}}
    if pricing:
        comparison["pricing"] = pricing
        for label in ("baseline", "optimized"):
            comparison[label]["estimated_usd"] = sum(row[f"{label}_estimated_usd"] or 0 for row in rows)
            comparison[label]["priced_cases"] = sum(row[f"{label}_estimated_usd"] is not None for row in rows)
    _write(OUTPUT / "evaluation_summary.json", comparison)
    print(f"Baseline: {baseline['passes']}/{baseline['cases']}; optimized: {optimized['passes']}/{optimized['cases']}.")
