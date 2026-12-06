"""Run independent Stage 3.5 acceptance cases against Vertex AI and FRED."""

import argparse
import json
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import monotonic

from app.agents.lead_agent import run_audit
from app.agents.vertex import VertexBackend
from app.audit.schemas import json_data
from app.backend import request_from_json
from evals.model_evaluation_evaluator import assess
from scripts.run_backend_acceptance import _write


ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "model_evaluation_cases.json"
SCORER = ROOT / "evals" / "model_evaluation_evaluator.py"
OUTPUT = ROOT / "data" / "diagnostics" / "model_evaluation_acceptance"


def run_case(case, backend):
    start = monotonic()
    entry = {"id": case["id"], "started_at": datetime.now(timezone.utc)}
    try:
        result = run_audit(request_from_json(case["request"]), backend)
        report = json_data(result.report)
        checks = assess(case, report, result.llm_calls)
        entry.update(report=report, checks=checks, passed=all(checks.values()), lead_llm_calls=result.llm_calls,
                     lead_tool_calls=result.tool_calls, specialists=result.context.specialists, progress=result.context.progress)
    except (ValueError, TypeError, KeyError, ArithmeticError, OSError) as error:
        entry.update(error_type=type(error).__name__, checks={"verified_execution": False}, passed=False)
    return {**entry, "duration_seconds": monotonic() - start}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", default="live")
    parser.add_argument("--case", action="append", default=[])
    args = parser.parse_args()
    if not args.phase.isascii() or not args.phase.replace("_", "").isalnum():
        parser.error("Supply an ASCII phase name.")
    cases = {case["id"]: case for case in json.loads(CASES.read_text())["cases"]}
    selected = set(args.case) if args.case else cases.keys()
    if selected - cases.keys():
        parser.error("Unknown case.")
    backend = VertexBackend()
    fingerprints = {"cases_sha256": sha256(CASES.read_bytes()).hexdigest(), "scorer_sha256": sha256(SCORER.read_bytes()).hexdigest()}
    output = OUTPUT / f"{args.phase}_results.json"
    OUTPUT.mkdir(parents=True, exist_ok=True)
    report = (json.loads(output.read_text()) if output.exists() else
              {"configuration": {**fingerprints, "model": backend.model, "location": backend.location,
                                 "started_at": datetime.now(timezone.utc)}, "cases": []})
    if any(report["configuration"][key] != value for key, value in fingerprints.items()):
        parser.error("Acceptance criteria differ from this phase. Use a new phase.")
    done = {item["id"]: item for item in report["cases"]}
    for case_id, case in cases.items():
        if case_id not in selected or case_id in done:
            continue
        item = run_case(case, backend)
        done[case_id] = item
        report["cases"] = [done[key] for key in cases if key in done]
        _write(output, report)
        print(case_id, "PASS" if item["passed"] else "FAIL",
              [key for key, passed in item["checks"].items() if not passed], flush=True)
    return int(any(not done[key]["passed"] for key in selected))


if __name__ == "__main__":
    raise SystemExit(main())
