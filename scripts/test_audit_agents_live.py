"""Run two small live specialist audits with python -m scripts.test_audit_agents_live."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from app.agents.availability_agent import run_availability_audit
from app.agents.revision_agent import run_revision_audit
from app.agents.vertex import VertexBackend
from app.audit.schemas import AuditRequest, FeatureAuditSpec, json_data
from app.data.fred_client import FredClient, FredError


TRACE_FILE = Path(__file__).resolve().parents[1] / "data" / "diagnostics" / "audit_agents_live.json"


def main():
    backend = VertexBackend()
    observation = date(2024, 1, 1)
    proposed = FeatureAuditSpec("Real GDP Growth", "A191RL1Q225SBEA", observation)
    actual = FeatureAuditSpec("Real GDP Growth", "A191RL1Q225SBEA", observation,
                              actual_values=((observation, Decimal("1.3")),), actual_vintage=date(2024, 6, 1))
    cases = ((run_availability_audit, AuditRequest(date(2024, 3, 31), (proposed,))),
             (run_revision_audit, AuditRequest(date(2024, 5, 1), (actual,))))
    report = {"backend": "Vertex AI", "authentication": "Application Default Credentials", "model": backend.model,
              "location": backend.location, "investigations": [], "errors": []}
    try:
        with FredClient() as client:
            for run, request in cases:
                result = run(backend, client, request, max_rounds=7, max_tools=6)
                report["investigations"].append(json_data(result))
                print(f"{result.agent_name}: {result.status}, {result.llm_calls} LLM call(s).", flush=True)
                for call in result.tool_calls:
                    print(f"  {call.name}: {len(call.evidence_ids)} evidence reference(s).")
                for finding in result.findings:
                    print(f"  {finding.category}: {finding.risk_status}")
                for error in result.errors:
                    print(f"  {error}")
                if result.token_usage:
                    print(f"  Token usage: {json.dumps(result.token_usage, sort_keys=True)}")
            report["fred_http_attempts"] = client.request_count
    except FredError as error:
        report["errors"].append(str(error))
        print(f"Live setup failed: {error}")
    TRACE_FILE.parent.mkdir(parents=True, exist_ok=True)
    TRACE_FILE.write_text(json.dumps(report, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    return 0 if len(report["investigations"]) == len(cases) and all(
        item["status"] == "completed" for item in report["investigations"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
