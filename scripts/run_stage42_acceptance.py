"""Exercise the live Stage 4.2 HTTP service and retain only acceptance measurements."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic
from uuid import uuid4

import requests

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "evals/STAGE_4_2_ACCEPTANCE.md"
OUTPUT = ROOT / "data/diagnostics/stage42_acceptance"

GDP = {"name": "Real GDP growth", "series_id": "A191RL1Q225SBEA", "observation_start": "2024-04-01", "usage": "proposed"}
FEATURE = {"dimensions": ["availability"], "forecast_cutoff": "2024-06-30", "depth": "full_feature_audit", "features": [GDP]}
FULL = {"dimensions": ["availability", "revision", "model_impact"], "forecast_cutoff": "2024-05-01",
        "features": [{**GDP, "observation_start": "2024-01-01"}], "evaluation_mode": "evaluation_plan",
        "model_specification": {"prediction_task": "time_series_forecasting", "target_type": "continuous"},
        "evaluation_configuration": {"primary_metric": "rmse"}, "remediation": {"include_remediation_recommendations": True}}
STANDALONE = {"dimensions": ["model_impact"], "evaluation_mode": "evaluation_plan",
              "model_specification": {"prediction_task": "classification", "classification_subtype": "binary"},
              "evaluation_configuration": {"primary_metric": "roc_auc"}}


def audit(client, base, payload):
    client.post(base + "/session", timeout=5).raise_for_status()
    accepted = client.post(base + "/audits", json=payload, headers={"Idempotency-Key": uuid4().hex}, timeout=8)
    accepted.raise_for_status()
    item = accepted.json()
    route = base + "/audits/" + item["run_id"]
    ids, entries = [], []
    with client.get(route + "/events", stream=True, timeout=(5, 28)) as stream:
        stream.raise_for_status()
        for line in stream.iter_lines():
            if line.startswith(b"id: "):
                ids.append(int(line[4:]))
            if line.startswith(b"data: "):
                entries.append(json.loads(line[6:]))
    run = client.get(route, timeout=5).json()
    report = client.get(route + "/report", timeout=5).json() if run["report_available"] else {}
    execution = report.get("execution", {})
    result = {"status": run["status"], "backend_status": report.get("status"),
              "roles": [item["role"] for item in execution.get("agent_executions", [])],
              "execution": {key: execution.get(key) for key in (
                  "model_calls_recorded", "token_usage_by_agent", "fred_http_requests", "duration_seconds")},
              "events": sorted({item["event"] for item in entries}), "event_count": len(entries),
              "stable_event_ids": ids == sorted(set(ids)) and len(ids) == len(entries),
              "terminal_event": entries[-1]["event"] if entries else None, "report_retrieved": bool(report),
              "evidence_count": len(report.get("evidence_ids", [])),
              "agent_statuses": {item["role"]: item["status"] for item in execution.get("agent_executions", [])},
              "limitations": report.get("limitations", []), "clarification": report.get("clarification", [])}
    return result, report


def case(case_id, base):
    with requests.Session() as client:
        if case_id == "I01":
            found = client.get(base + "/indicators/search", params={"q": "all employees total nonfarm"}, timeout=22)
            found.raise_for_status()
            rows = found.json()
            details = client.get(base + "/indicators/PAYEMS", timeout=30)
            details.raise_for_status()
            detail = details.json()
            match = any(item["series_id"] == "PAYEMS" for item in rows["indicators"])
            return {"passed": match and detail["status"] == "verified", "series": detail["indicator"]["series_id"],
                    "frequency": detail["indicator"]["frequency"], "search_found_payems": match,
                    "fred_http_requests": rows["fred_http_requests"] + detail["fred_http_requests"]}
        if case_id in {"I02", "I03", "I04", "I05"}:
            payload = {"I02": FEATURE, "I03": FULL, "I04": STANDALONE, "I05": FEATURE}[case_id]
            result, report = audit(client, base, payload)
            evaluation = report.get("model_evaluation") or {}
            result["model_status"] = evaluation.get("status")
            if case_id == "I02":
                alternatives = [row for feature in report.get("features", []) for row in feature["recommended_eligible_alternatives"]]
                result["eligible_dates"] = [row.get("recommended_observation_date") for row in alternatives]
                result["availability"] = [feature["historical_availability"] for feature in report.get("features", [])]
                result["passed"] = (result["status"] == "completed" and result["roles"] == ["availability"] and
                                    "2024-01-01" in result["eligible_dates"] and result["evidence_count"] > 0)
            elif case_id == "I03":
                result["remediation_reported"] = bool(report.get("remediation"))
                result["quantitative_metrics_count"] = len(evaluation.get("metrics") or [])
                result["passed"] = (result["status"] == "completed" and set(result["roles"]) == {"availability", "revision", "model_impact"}
                                    and result["model_status"] == "evaluation_planned" and result["remediation_reported"]
                                    and result["quantitative_metrics_count"] == 0)
            elif case_id == "I04":
                result["passed"] = (result["status"] == "completed" and result["roles"] == ["model_impact"] and
                                    result["model_status"] == "evaluation_planned" and result["execution"]["fred_http_requests"] == 0)
            else:
                result["passed"] = (result["status"] == "completed" and result["stable_event_ids"] and result["report_retrieved"]
                                    and result["terminal_event"] == "report_available" and {"specialist_started", "tool_started", "tool_completed"} <= set(result["events"]))
            return result
        if case_id == "I06":
            def read(section):
                response = client.get(base + "/experiments/" + section, timeout=20)
                response.raise_for_status()
                return response.json()
            historical, oot, provenance = (read(section) for section in ("historical", "out-of-time", "provenance"))
            pairs = lambda row: [row["metrics"][name]["rmse"] for name in ("C_point_in_time_ols", "D_selected")]
            past, future = pairs(historical), pairs(oot)
            pchange, fchange = past[1] / past[0] - 1, future[1] / future[0] - 1
            return {"passed": (historical["sample_size"], oot["sample_size"]) == (19, 3) and
                    abs(pchange + .0959652754) < 1e-9 and abs(fchange - .0041194754) < 1e-9 and bool(provenance["limitations"]),
                    "historical": {"sample_size": historical["sample_size"], "rmse_c_d": past, "change": pchange},
                    "out_of_time": {"sample_size": oot["sample_size"], "rmse_c_d": future, "change": fchange, "status": oot["status"]},
                    "protocol_sha256": provenance["protocol_sha256"], "limitations": provenance["limitations"]}
        client.post(base + "/session", timeout=5).raise_for_status()
        invalid = {**STANDALONE, "model_specification": {"prediction_task": "regression"}}
        response = client.post(base + "/audits", json=invalid, headers={"Idempotency-Key": uuid4().hex}, timeout=8)
        detail = response.json().get("error", {})
        return {"passed": response.status_code == 422 and any(field["field"] == "evaluation_configuration" for field in detail.get("fields", [])),
                "http_status": response.status_code, "code": detail.get("code"), "fields": detail.get("fields", []),
                "run_accepted": "run_id" in response.json()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", choices=("I01", "I02", "I03", "I04", "I05", "I06", "I08"), required=True)
    parser.add_argument("--phase", default="initial", choices=("initial", "recheck"))
    args = parser.parse_args()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    output = OUTPUT / f"http_{args.phase}.json"
    result = json.loads(output.read_text()) if output.exists() else {
        "source": "Live HTTP with FRED and Vertex ADC", "protocol_sha256": sha256(PROTOCOL.read_bytes()).hexdigest(),
        "recorded_at": datetime.now(timezone.utc).isoformat(), "cases": {},
    }
    for case_id in args.case:
        if case_id in result["cases"]:
            continue
        started = monotonic()
        try:
            row = case(case_id, "http://127.0.0.1:8000/api/v1")
        except (requests.RequestException, ValueError, KeyError, TypeError) as failure:
            row = {"passed": False, "error_type": type(failure).__name__}
            if isinstance(failure, requests.HTTPError) and failure.response is not None:
                row["http_status"] = failure.response.status_code
        row["elapsed_seconds"] = round(monotonic() - started, 3)
        result["cases"][case_id] = row
        output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
        print(case_id, "PASS" if row["passed"] else "FAIL", row.get("status", ""), flush=True)
    return int(any(not result["cases"][key]["passed"] for key in args.case))


if __name__ == "__main__":
    raise SystemExit(main())
