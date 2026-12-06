"""Offline function-calling, scope enforcement, and evidence validation tests."""

import unittest
from datetime import date
from decimal import Decimal

from app.agents.availability_agent import run_availability_audit
from app.agents.revision_agent import run_revision_audit
from app.agents.runtime import ModelCall, ModelError, ModelTurn
from app.audit.schemas import AuditRequest, FeatureAuditSpec, RiskStatus
from test_audit_tools import DAY, GDP, JUNE, MARCH, MAY, fred_fixture


class MockBackend:
    model = "offline-mock"

    def __init__(self, *turns):
        self.turns = iter(turns)

    def start(self, instructions, context, declarations):
        self.instructions = instructions
        self.context = context
        self.declarations = {item["name"] for item in declarations}
        return self

    def next_turn(self, feedback):
        step = next(self.turns)
        call = step(feedback) if callable(step) else step
        return ModelTurn((call,), {"total_tokens": 3})


def select_result(feedback):
    result = feedback[-1][1]
    return ModelCall("submit_findings", {"findings": [{"evidence_id": result["details"]["primary_evidence_id"],
                                                     "risk_status": result["finding"]["risk_status"]}]})


class SpecialistTests(unittest.TestCase):
    def setUp(self):
        self.client = fred_fixture()
        self.availability = AuditRequest(MARCH, (FeatureAuditSpec("GDP", GDP, DAY),))
        self.revision = AuditRequest(MAY, (FeatureAuditSpec("GDP", GDP, DAY, actual_vintage=JUNE,
                                                          actual_values=((DAY, Decimal("1.3")),)),))

    def test_availability_model_selects_tool_and_submits_evidence(self):
        model = MockBackend(ModelCall("inspect_availability", {"feature_index": 0}), select_result)
        result = run_availability_audit(model, self.client, self.availability)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.llm_calls, 2)
        self.assertEqual(result.token_usage, {"total_tokens": 6})
        self.assertEqual(result.findings[0].risk_status, RiskStatus.POTENTIAL_RISK)
        self.assertNotIn("verify_reported_usage", model.declarations)
        self.assertNotIn("screen_feature", model.declarations)

    def test_revision_permissions_and_tool_driven_confirmation(self):
        model = MockBackend(ModelCall("verify_reported_usage", {"feature_index": 0}), select_result)
        result = run_revision_audit(model, self.client, self.revision)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.findings[0].risk_status, RiskStatus.CONFIRMED_LEAKAGE)
        self.assertIn("revision_history", model.declarations)
        self.assertNotIn("inspect_availability", model.declarations)

    def test_fabricated_evidence_is_rejected_and_corrected(self):
        def recover(feedback):
            self.assertIn("fabricated", feedback[0][1]["error"])
            return ModelCall("inspect_availability", {"feature_index": 0})
        fake = ModelCall("submit_findings", {"findings": [{"evidence_id": "fabricated", "risk_status": "CONFIRMED_LEAKAGE"}]})
        result = run_availability_audit(MockBackend(fake, recover, select_result), self.client, self.availability)
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(result.errors), 1)
        self.assertNotIn("fabricated", str(result.findings))

    def test_valid_evidence_cannot_support_invented_risk(self):
        def exaggerate(feedback):
            answer = select_result(feedback)
            answer.arguments["findings"][0]["risk_status"] = "CONFIRMED_LEAKAGE"
            return answer
        model = MockBackend(ModelCall("inspect_availability", {"feature_index": 0}), exaggerate)
        result = run_availability_audit(model, self.client, self.availability, correction_budget=0)
        self.assertEqual(result.status, "validation_failed")
        self.assertFalse(result.findings)

    def test_unexpected_dates_arguments_and_forbidden_tool_are_rejected_without_api(self):
        bad = ModelCall("revision_history", {"feature_index": 0, "observation_date": date(2022, 1, 1).isoformat()})
        first = run_revision_audit(MockBackend(bad), self.client, self.revision, correction_budget=0)
        self.assertEqual(first.status, "validation_failed")
        second = run_availability_audit(MockBackend(bad), self.client, self.availability, correction_budget=0)
        self.assertEqual(second.status, "validation_failed")
        extra = ModelCall("inspect_availability", {"feature_index": 0, "api_key": "test-credential"})
        third = run_availability_audit(MockBackend(extra), self.client, self.availability, correction_budget=0)
        self.assertEqual(third.status, "validation_failed")
        self.assertNotIn("test-credential", str(third))
        self.assertFalse(self.client.mock_calls)

    def test_tool_budget_exhaustion_does_not_execute_extra_tools(self):
        inspect = ModelCall("inspect_availability", {"feature_index": 0})
        result = run_availability_audit(MockBackend(inspect, inspect), self.client, self.availability, max_tools=1)
        self.assertEqual(result.status, "budget_exhausted")
        self.assertEqual(len(result.tool_calls), 1)
        self.client.get_as_of_observations.assert_called_once()

    def test_offline_provider_failure_has_no_findings_or_fake_tokens(self):
        def fail(feedback):
            raise ModelError("Vertex AI ADC token refresh failed (invalid_grant).")
        result = run_revision_audit(MockBackend(fail), self.client, self.revision)
        self.assertEqual(result.status, "model_error")
        self.assertIsNone(result.token_usage)
        self.assertFalse(result.findings)


if __name__ == "__main__":
    unittest.main()
