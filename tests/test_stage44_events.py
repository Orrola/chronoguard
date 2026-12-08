"""HTTP forwarding tests for the new observable historical progress fields."""

from datetime import datetime, timezone
from unittest import TestCase

from fastapi.testclient import TestClient

from app.http_api.main import API, create_app
from test_http_api import PLAN, stream, submit


class HistoricalEventDeliveryTests(TestCase):
    def test_forwards_observable_checkpoints_evidence_and_retry_without_private_fields(self):
        def execute(_request, publish):
            now = datetime.now(timezone.utc)
            publish({"event": "historical_progress", "at": now, "role": "availability", "invocation_id": "skill-01",
                     "requested": 3, "completed": 1, "schedule_identity": "0:2024-01-01", "arguments": "private-fixture"})
            publish({"event": "evidence_collected", "at": now, "role": "availability", "invocation_id": "skill-01",
                     "evidence_ids": ("E01",), "prompt": "private-fixture"})
            publish({"event": "provider_retry", "at": now, "role": "lead", "private_reason": "private-fixture"})
            return {"status": "completed"}

        with TestClient(create_app(audit_executor=execute)) as client:
            client.post(API + "/session").raise_for_status()
            response = submit(client, PLAN)
            response.raise_for_status()
            result, event_ids, data = stream(client, response.json()["run_id"])
        self.assertEqual(event_ids, [1, 2, 3, 4])
        self.assertEqual([item["event"] for item in data], ["historical_progress", "evidence_collected", "provider_retry", "report_available"])
        self.assertEqual((data[0]["completed"], data[0]["requested"]), (1, 3))
        self.assertEqual(data[1]["evidence_ids"], ["E01"])
        self.assertNotIn("private-fixture", result.text)
