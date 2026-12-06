"""Run the separately frozen Stage 3.4 backend acceptance cases."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import monotonic

from app.agents.lead_agent import run_audit
from app.agents.vertex import VertexBackend
from app.audit.schemas import json_data
from app.backend import request_from_json
from app.data.catalog import get_indicator_coverage, list_indicator_catalog, list_observation_periods, search_indicators
from app.data.fred_client import FredClient, FredError
from evals.acceptance_evaluator import assess


ROOT = Path(__file__).resolve().parents[1]
GOLD = ROOT / "evals" / "acceptance_cases.json"
OUTPUT = ROOT / "data" / "diagnostics" / "backend_acceptance"


def _write(path, payload):
    staging = path.with_suffix(".tmp")
    staging.write_text(json.dumps(json_data(payload), indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    staging.replace(path)


def run_case(case, backend):
    started = monotonic()
    entry = {"id": case["id"], "started_at": datetime.now(timezone.utc)}
    catalog = None
    try:
        if "catalog_series" in case:
            series = case["catalog_series"]
            with FredClient(timeout=8) as client:
                catalog = {"search": search_indicators(client, series, limit=4),
                           "coverage": get_indicator_coverage(client, series),
                           "periods": list_observation_periods(client, series, date(2024, 1, 1), date(2024, 4, 30))}
                catalog["fred_http_requests"] = client.request_count
        result = run_audit(request_from_json(case["request"]) if "request" in case else case["text"], backend)
        report = json_data(result.report)
        checks = assess(case, report, json_data(catalog))
        entry.update({"report": report, "catalog_checks": catalog, "checks": checks, "passed": all(checks.values()),
                      "llm_calls": result.llm_calls, "lead_tool_calls": result.tool_calls,
                      "specialists": result.context.specialists, "progress": result.context.progress})
    except (ValueError, TypeError, KeyError, FredError, OSError) as error:
        entry.update({"passed": False, "error_type": type(error).__name__, "checks": {"verified_execution": False}})
    entry["duration_seconds"] = monotonic() - started
    return entry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", default="live")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--catalog", action="store_true")
    args = parser.parse_args()
    if not args.phase.replace("_", "").isalnum() or not 1 <= args.jobs <= 4:
        parser.error("Use a valid phase and one to four workers.")
    output = OUTPUT / f"{args.phase}_results.json"
    cases = json.loads(GOLD.read_text(encoding="utf-8"))["cases"]
    requested = set(args.case) or {case["id"] for case in cases}
    if requested - {case["id"] for case in cases}:
        parser.error("Unknown acceptance case ID.")
    backend = VertexBackend()
    report = (json.loads(output.read_text(encoding="utf-8")) if output.exists() else
              {"configuration": {"model": backend.model, "location": backend.location, "authentication": "Vertex AI ADC",
                "gold_sha256": sha256(GOLD.read_bytes()).hexdigest(), "started_at": datetime.now(timezone.utc)}, "cases": []})
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if args.catalog:
        with FredClient(timeout=8) as client:
            report["catalog"] = list_indicator_catalog(client)
            report["catalog"]["fred_http_requests"] = client.request_count
        _write(output, report)
    done = {case["id"]: case for case in report["cases"]}
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        pending = [pool.submit(run_case, case, backend) for case in cases if case["id"] in requested - done.keys()]
        for future in as_completed(pending):
            result = future.result()
            done[result["id"]] = result
            report["cases"] = [done[case["id"]] for case in cases if case["id"] in done]
            _write(output, report)
            print(result["id"], "PASS" if result["passed"] else "FAIL",
                  [key for key, passed in result["checks"].items() if not passed], flush=True)
    return int(any(not done[key]["passed"] for key in requested))


if __name__ == "__main__":
    raise SystemExit(main())
