"""Deterministic evaluation and gold contract regression tests."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Barrier, Lock
from time import monotonic, sleep
from unittest.mock import Mock, patch

from app.agents.context import ExecutionBudget, LeadRequest, RunContext, ScopedFred, VerifiedReads
from app.agents.lead_agent import _parse_scope, _reported_usage, _scope_match, _scope_questions, run_audit
from app.agents.runtime import ModelError, ModelTurn
from app.audit.schemas import FeatureAuditSpec
from app.data.schemas import QueryMode
from evals.evaluator import measure, score_case
from evals.grounding_review import review_grounding
from evals.runner import _estimate_cost
from test_audit_tools import DAY, GDP, JUNE, MAY, batch, datum, fred_fixture
from test_orchestrator import Backend, FredSession, call, finish, scope


ROOT = Path(__file__).resolve().parents[1]
GOLD = json.loads((ROOT / "evals" / "cases.json").read_text(encoding="utf-8"))
CASES = {case["id"]: case for case in GOLD["cases"]}


class EvaluationTests(unittest.TestCase):
    def test_gold_has_identified_new_cases_and_prior_integration_cases(self):
        self.assertEqual(list(CASES), [f"E{number:02d}" for number in range(1, 15)])
        self.assertEqual(sum(case["development_seen"] for case in CASES.values()), 5)

    def test_completed_flag_alone_does_not_pass(self):
        score = score_case(CASES["E01"], {"report": {"status": "completed"}})
        self.assertFalse(score["passed"])
        self.assertIn("grounding", score["failed_checks"])
        self.assertIn("routing_coverage", score["failed_checks"])

    def test_clarification_does_not_certify_wrong_series_or_fabricated_cutoff(self):
        report = {"status": "clarification_required", "clarification": ["What is the historical forecast cutoff date?"]}
        self.assertTrue(score_case(CASES["E08"], {"report": report})["passed"])
        report["forecast_cutoff"] = "2024-05-01"
        self.assertIn("forbidden_claims", score_case(CASES["E08"], {"report": report})["failed_checks"])

    def test_reference_stage_3_2_demo_is_scored_from_artifacts(self):
        old_trace = json.loads((ROOT / "data/diagnostics/multi_agent_live.json").read_text(encoding="utf-8"))
        demo = next(row for row in old_trace["cases"] if row["case"] == "full_demo")
        self.assertTrue(score_case(CASES["E11"], demo)["passed"])
        self.assertEqual(measure(demo)["fred_requests"], 0)

    def test_equal_value_control_does_not_pass_with_missing_proof(self):
        result = score_case(CASES["E06"], {"report": {"status": "completed", "evidence_ids": ["invented"]}})
        self.assertIn("evidence_ids", result["failed_checks"])
        self.assertIn("grounding", result["failed_checks"])

    def test_grounding_review_keeps_cutoff_validation_for_historical_values(self):
        case = CASES["E06"]
        cutoff, day = case["cutoff"], case["dates"][0]
        evidence = {"m": {"query_mode": "series_resolution", "source": "/fred/series/search", "series_id": "GS10",
                          "forecast_cutoff": None, "observation_dates": []}}
        for key, mode in (("a", "as_of"), ("l", "latest"), ("c", "as_of_latest_comparison")):
            evidence[key] = {"query_mode": mode, "series_id": "GS10", "forecast_cutoff": cutoff,
                             "observation_dates": [day], "observed_values": ["4.54"],
                             "details": {"matched": 1, "changed": 0}}
        finding = {"series_id": "GS10", "forecast_cutoff": cutoff, "observation_start": day, "observation_end": day,
                   "risk_status": "INSUFFICIENT_EVIDENCE", "evidence_ids": ["a", "l", "c"]}
        report = {"status": "completed", "objective": ["revision"], "forecast_cutoff": cutoff,
                  "features": [{"feature_eligibility": "not_assessed", "actual_leakage_status": "INSUFFICIENT_EVIDENCE",
                                "revision_findings": [finding]}],
                  "resolved_indicators": [{"series_id": "GS10", "usage": "proposed"}],
                  "execution": {"routing": [{"roles": ["revision"]}]}, "evidence_ids": list(evidence)}
        trace = {"report": report, "merged_evidence": evidence, "evidence_attribution": dict.fromkeys(evidence, "owner"),
                 "specialist_results": [{"id": "owner", "role": "revision", "result": {"status": "completed"}}]}
        frozen = score_case(case, trace)
        self.assertEqual(frozen["failed_checks"], ["grounding"])
        self.assertTrue(review_grounding(case, {"score": frozen, "trace": trace})["passed"])
        evidence["a"]["forecast_cutoff"] = "2024-07-01"
        self.assertFalse(review_grounding(case, {"score": score_case(case, trace), "trace": trace})["passed"])

    def test_estimate_includes_thinking_at_the_output_rate_and_keeps_missing_unknown(self):
        pricing = {"input_usd_per_million": 1.5, "output_usd_per_million": 9}
        tokens = {"input_tokens": 2000, "output_tokens": 100, "thinking_tokens": 900, "total_tokens": 3000}
        self.assertAlmostEqual(_estimate_cost(tokens, pricing), .012)
        self.assertIsNone(_estimate_cost({**tokens, "input_tokens": None}, pricing))

    def test_hypothetical_conditional_and_negated_usage_is_not_reported(self):
        for text in (CASES["E13"]["request"], "Suppose I used this vintage.",
                     "I did not use this vintage.", "I used this value hypothetically, as a proposed use."):
            self.assertFalse(_reported_usage(text))
        self.assertTrue(_reported_usage(CASES["E03"]["request"]))
        ctx = RunContext(LeadRequest(CASES["E13"]["request"]), ExecutionBudget())
        with self.assertRaisesRegex(ValueError, "hypothetical"):
            _parse_scope({"mode": "custom", "cutoff": str(MAY), "dimensions": ["revision"], "features": [
                {"name": "real GDP growth", "series_id": GDP, "observation_start": str(DAY), "actual_vintage": str(JUNE)}]}, ctx)

    def test_observation_quarter_cannot_be_replaced_by_cutoff(self):
        ctx = RunContext(LeadRequest(CASES["E02"]["request"]), ExecutionBudget())
        with self.assertRaisesRegex(ValueError, "quarter label"):
            _parse_scope({"mode": "custom", "cutoff": str(MAY), "dimensions": ["availability"], "features": [
                {"name": "real GDP growth", "series_id": GDP, "observation_start": str(MAY)}]}, ctx)

    def test_unresolved_inputs_are_clarified_without_delegation(self):
        for case_id, field in (("E08", "forecast_cutoff"), ("E09", "economic_measurement"),
                               ("E12", "impact_scope"), ("E14", "economic_measurement")):
            prompt = CASES[case_id]["request"]
            self.assertIn(field, _scope_questions(LeadRequest(prompt)))
            backend = Backend([call("submit_report", evidence_ids=[], clarification_fields=[field])])
            result = run_audit(prompt, backend, client_factory=Mock(side_effect=AssertionError("No FRED call expected.")))
            self.assertEqual(result.report.status, "clarification_required")
            self.assertEqual(result.llm_calls, 1)
            self.assertFalse(result.context.specialists)

    def test_repeated_delegation_reuses_coverage_and_emits_progress(self):
        backend = Backend([scope("availability"), call("get_series_metadata", feature_index=0),
                           call("run_availability_auditor", feature_indices=[0], focus="general"),
                           call("run_availability_auditor", feature_indices=[0], focus="publication_timing"), finish])
        events = []
        result = run_audit(CASES["E02"]["request"], backend, client_factory=FredSession, on_progress=events.append)
        self.assertEqual(result.report.status, "completed")
        self.assertEqual(backend.starts.count("Availability Auditor"), 1)
        names = set(event["event"] for event in events)
        self.assertTrue({"run_started", "scope_validated", "specialists_dispatched", "specialist_started",
                         "tool_started", "tool_completed", "evidence_collected", "specialist_finished", "lead_review",
                         "investigation_reused", "run_finished"} <= names)

    def test_exact_verified_reads_are_shared_without_crossing_vintages(self):
        cache = VerifiedReads()
        barrier, lock = Barrier(2), Lock()
        attempts = []

        def fetch(series, start, end, cutoff):
            with lock:
                attempts.append(cutoff)
            sleep(.015)
            return batch(QueryMode.AS_OF, [datum("1.6", cutoff, cutoff)], cutoff, start, end)

        clients = [ScopedFred(Mock(get_as_of_observations=fetch), cache, monotonic() + 2) for _ in range(2)]
        def call_client(client):
            barrier.wait(timeout=1)
            return client.get_as_of_observations(GDP, DAY, DAY, MAY)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(call_client, clients)
        self.assertIs(first, second)
        self.assertEqual(attempts, [MAY])
        clients[0].get_as_of_observations(GDP, DAY, DAY, JUNE)
        self.assertEqual(attempts, [MAY, JUNE])

    def test_retryable_provider_error_is_preserved_in_the_same_run(self):
        backend = Backend([ModelError("Simulated provider 504.", retryable=True),
                           call("submit_report", evidence_ids=[], clarification_fields=["forecast_cutoff"])])
        result = run_audit(CASES["E08"]["request"], backend)
        self.assertEqual(result.report.status, "clarification_required")
        self.assertEqual(result.llm_calls, 2)
        self.assertIn("One bounded provider retry", result.context.errors[0])

    def test_late_finalization_cannot_report_success(self):
        backend = Backend([call("submit_report", evidence_ids=[], clarification_fields=["forecast_cutoff"])])
        with patch("app.agents.lead_agent.monotonic", return_value=float("inf")):
            result = run_audit(CASES["E08"]["request"], backend)
        self.assertEqual(result.report.status, "execution_failed")
        self.assertTrue(any("deadline" in issue for issue in result.report.limitations))

    def test_feature_measurements_are_not_interchangeable(self):
        from dataclasses import replace
        metadata = fred_fixture().get_initial_releases.return_value.metadata
        text = "Compare real GDP growth and the unemployment rate."
        unemployment = replace(metadata, series_id="UNRATE", title="Unemployment Rate", units="Percent")
        specs = (FeatureAuditSpec("Real GDP growth", GDP, DAY), FeatureAuditSpec("Unemployment rate", "UNRATE", DAY))
        self.assertTrue(_scope_match(text, specs[0], metadata))
        self.assertTrue(_scope_match(text, specs[1], unemployment))
        self.assertFalse(_scope_match(text, specs[0], unemployment))
        self.assertFalse(_scope_match(text, specs[1], metadata))


if __name__ == "__main__":
    unittest.main()
