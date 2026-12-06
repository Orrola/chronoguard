"""Exercise five live Lead investigations with python -m scripts.test_multi_agent_live."""

import argparse
import json
from pathlib import Path

from app.agents.lead_agent import run_audit
from app.agents.vertex import VertexBackend
from app.audit.schemas import json_data


OUTPUT = Path(__file__).resolve().parents[1] / "data" / "diagnostics" / "multi_agent_live.json"
CASES = (
    ("availability_only", "Was Q1 2024 real GDP growth available on March 31, 2024?"),
    ("revision_only", "I used the June 1, 2024 vintage of Q1 2024 real GDP growth, with a value of 1.3%, in a forecast made on May 1, 2024. Was this valid?"),
    ("combined", "Audit both publication availability and revision exposure for Q1 2024 real GDP growth at the May 1, 2024 forecast cutoff."),
    ("full_demo", "Run the complete ChronoGuard demo, audit the feature risks, and explain how correcting publication lags and data revisions changed historical forecasting performance."),
    ("incomplete", "Can I use GDP in my forecasting model?"),
)


def _trace(name, result):
    context = result.context
    return json_data({"case": name, "run_id": context.run_id, "model": result.model, "report": result.report,
                      "lead_llm_calls": result.llm_calls, "lead_tool_calls": result.tool_calls,
                      "specialist_results": [{"id": item.invocation_id, "role": item.role,
                                              "result": item.result} for item in context.specialists],
                      "merged_evidence": context.evidence, "evidence_attribution": context.attribution,
                      "budget": context.budget, "progress": context.progress})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", choices=[name for name, _ in CASES],
                        help="Rerun one case and retain the other saved live traces.")
    args = parser.parse_args()
    backend = VertexBackend()
    previous = json.loads(OUTPUT.read_text(encoding="utf-8")) if OUTPUT.exists() else {}
    selected = set(args.case or (name for name, _ in CASES))
    retained = {case["case"]: case for case in previous.get("cases", ()) if case["case"] not in selected}
    failed = [case for case in previous.get("cases", ()) if case["case"] in selected
              and case["report"]["status"] in ("execution_failed", "partially_completed")]
    output = {"backend": "Vertex AI", "authentication": "Application Default Credentials", "location": backend.location,
              "model": backend.model, "cases": [],
              "prior_unsuccessful_traces": [*previous.get("prior_unsuccessful_traces", ()), *failed][-10:]}
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    for name, text in CASES:
        if name not in selected:
            continue
        print(f"Running {name}...", flush=True)
        try:
            result = run_audit(text, backend)
            record = _trace(name, result)
            status = result.report.status
            routes = [route["roles"] for route in result.context.routes]
            print(f"  {status}. Routes: {routes}. Lead calls: {result.llm_calls}.", flush=True)
            if result.context.errors:
                print(f"  Issues: {result.context.errors}", flush=True)
        except (ValueError, RuntimeError, OSError) as error:
            record = {"case": name, "report": {"status": "execution_failed"}, "error_type": type(error).__name__}
            print(f"  Execution failed ({type(error).__name__}).", flush=True)
        retained[name] = record
        output["cases"] = [retained[key] for key, _ in CASES if key in retained]
        staging = OUTPUT.with_suffix(".json.tmp")
        staging.write_text(json.dumps(output, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
        staging.replace(OUTPUT)
    return int(any(row["report"]["status"] in ("execution_failed", "partially_completed") for row in output["cases"]))


if __name__ == "__main__":
    raise SystemExit(main())
