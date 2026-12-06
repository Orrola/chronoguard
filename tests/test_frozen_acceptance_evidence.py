"""Fail-closed regression assertions independent of the frozen Stage 3.4 scorer."""

import json
from copy import deepcopy
from pathlib import Path
from unittest import TestCase


RESULTS = (Path(__file__).resolve().parents[1] / "data" / "diagnostics" / "backend_acceptance"
           / "final_verification_results.json")


class FrozenAvailabilityEvidenceTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reports = {case["id"]: case["report"] for case in json.loads(RESULTS.read_text())["cases"]}

    def assert_availability_evidence(self, report):
        self.assertEqual(len(report["features"]), 1)
        feature, = report["features"]
        findings = feature["availability_findings"]
        self.assertTrue(findings)
        self.assertTrue(feature["publication_lag"])
        self.assertTrue(feature["recommended_eligible_alternatives"])
        registry = report["evidence_registry"]
        cutoff = report["forecast_cutoff"]
        matches = [finding for finding in findings if finding["risk_status"] == "POTENTIAL_RISK"
                   and finding["forecast_cutoff"] == cutoff and finding["series_id"] == "A191RL1Q225SBEA"]
        self.assertTrue(matches)
        self.assertTrue(all(finding["evidence_ids"] for finding in matches))
        evidence_ids = {key for finding in matches for key in finding["evidence_ids"]}
        self.assertTrue(evidence_ids <= registry.keys())
        for release in feature["publication_lag"]:
            self.assertIn(release["evidence_id"], evidence_ids)
            self.assertEqual(registry[release["evidence_id"]]["query_mode"], "initial_release")
        for alternative in feature["recommended_eligible_alternatives"]:
            self.assertIn(alternative["evidence_id"], evidence_ids)
            record = registry[alternative["evidence_id"]]
            self.assertEqual(record["forecast_cutoff"], cutoff)
            self.assertEqual(record["series_id"], "A191RL1Q225SBEA")
            self.assertTrue(alternative["units"])
            self.assertEqual(alternative["units"], record["units"])
            self.assertTrue(alternative["observation_dates"])
            self.assertEqual(alternative["observation_dates"], record["observation_dates"])
            self.assertEqual(alternative["values"], record["observed_values"])
            self.assertTrue(all(value is not None for value in alternative["values"]))
            self.assertTrue(all(start <= cutoff <= end for start, end in record["realtime_intervals"]))
            self.assertEqual(len(record["realtime_intervals"]), len(alternative["observation_dates"]))

    def test_saved_availability_cases_have_required_findings_and_grounding(self):
        for case in ("A01", "A09"):
            with self.subTest(case=case):
                self.assert_availability_evidence(self.reports[case])

    def test_empty_findings_and_missing_evidence_fail_closed(self):
        original = self.reports["A01"]
        for field in ("features", "availability_findings", "publication_lag", "recommended_eligible_alternatives", "evidence_registry"):
            with self.subTest(field=field):
                report = deepcopy(original)
                if field in ("features", "evidence_registry"):
                    report[field].clear()
                else:
                    report["features"][0][field].clear()
                with self.assertRaises(AssertionError):
                    self.assert_availability_evidence(report)
