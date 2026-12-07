"""Regression tests for frozen remediation, chronological evidence and saved results."""

import csv
import gzip
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from app.audit.remediation_experiment import REMEDIATION_ROOT, compare_remediation_results, inspect_saved_remediation_experiment
from app.data.dataset_builder import FEATURES, Read, component_dates
from app.data.schemas import QueryMode
from app.modeling.remediation import C, D, D2, D3, NAMES, _first_minimum, compare_metrics, fit_ridge, penalty_weights
from app.modeling.remediation import revision_exposure, score_predictions
from app.modeling.remediation_data import PITRow, load_protocol, restore_read, read_bundle, score_completed_target, target_calendar
from test_audit_tools import batch, datum


PROTOCOL = load_protocol(REMEDIATION_ROOT)


class RidgeTests(TestCase):
    def test_known_solution_and_unpenalized_intercept(self):
        fit = fit_ridge([[-1], [1]], [1, 3], 2)
        self.assertEqual(fit.centers, (0.0,))
        self.assertAlmostEqual(fit.original[0], 2)
        self.assertAlmostEqual(fit.original[1], .5)
        self.assertAlmostEqual(fit.predict([3]), 3.5)
        shifted = fit_ridge([[-1], [1]], [11, 13], 2, [5])
        self.assertAlmostEqual(shifted.original[0], 12)

    def test_training_only_scaling_constant_columns_and_reproducible_fit(self):
        x, y = [[0, 42], [2, 42], [4, 42]], [1, 2, 3]
        a = fit_ridge(x, y, 1)
        self.assertEqual(a, fit_ridge(x, y, 1))
        self.assertEqual(a.centers, (2, 42))
        self.assertEqual(a.constant_columns, (1,))
        self.assertEqual(a.standardized[2], 0)
        self.assertAlmostEqual(a.predict([1000, -1000]), a.predict([1000, 42]))
        self.assertTrue(np.isfinite(a.predict([1000, 42])))

    def test_invalid_penalties_fail_and_zero_alpha_equals_standard_ridge(self):
        x = [[0, 2, 4, 6], [1, 3, 6, 9], [2, 1, 3, 5]]
        rates = {name: {"exposure": .5} for name in NAMES}
        self.assertEqual(fit_ridge(x, [1, 4, 2], 10), fit_ridge(x, [1, 4, 2], 10, penalty_weights(rates, 0)))
        rates[NAMES[1]] = {"exposure": None}
        self.assertEqual(penalty_weights(rates, 3), (2.5, 1.0, 2.5, 2.5))
        for regularization, weight in ((-1, None), (1, [-1] * 4), (1, [float("nan")] * 4)):
            with self.subTest(weight=weight), self.assertRaises(ValueError):
                fit_ridge(x, [1, 4, 2], regularization, weight)
        with self.assertRaises(ValueError):
            penalty_weights(rates, -1)

    def test_augmented_solve_handles_near_collinearity(self):
        fit = fit_ridge([[1, 1], [2, 2.0000000001], [3, 3]], [2, 4, 6], .1)
        self.assertTrue(np.isfinite(fit.original).all())


class RiskAndChronologyTests(TestCase):
    def test_weights_use_same_original_observation_at_each_independent_fit_cutoff(self):
        original, first, later = date(2024, 6, 30), date(2024, 9, 30), date(2024, 12, 31)
        selected = date(2024, 1, 1)
        proofs = [{"series_id": feature.series_id, "days": component_dates(feature, selected),
                   "vintage": original, "validity": [(original, original)] * len(component_dates(feature, selected)),
                   "value": "1.6", "values": ["1.6"] * len(component_dates(feature, selected)), "retrieved_at": str(original)}
                  for feature in FEATURES]
        row = PITRow(original, date(2024, 7, 1), first, (1.6,) * 4, tuple(proofs))
        decision = SimpleNamespace(row=row)
        feature = FEATURES[0]
        base = {item.series_id: Read(issue="Archive unavailable.") for item in FEATURES}
        policy = {"minimum_matches": 1, "minimum_coverage": .75}

        def snapshots(at, value):
            return {**base, feature.series_id: Read(batch(QueryMode.AS_OF,
                    [replace(datum(value, at, at), observation_date=selected)], at))}

        a, _ = revision_exposure([decision], first, snapshots(first, "1.6"), policy)
        b, _ = revision_exposure([decision], later, snapshots(later, "2.0"), policy)
        unsafe, _ = revision_exposure([decision], first, snapshots(later, "2.0"), policy)
        self.assertEqual((a[feature.name]["exposure"], b[feature.name]["exposure"]), (0, 1))
        self.assertIsNone(unsafe[feature.name]["exposure"])
        self.assertEqual(penalty_weights(unsafe, 3), (1, 1, 1, 1))
        self.assertIsNone(a[NAMES[1]]["exposure"])

    def test_recorded_inner_folds_exclude_outer_rows_and_future_labels(self):
        with (REMEDIATION_ROOT / "inner_validation.csv").open() as file:
            rows = list(csv.DictReader(file))
        self.assertTrue(rows)
        for row in rows:
            self.assertLess(row["inner_origin"], row["outer_origin"])
            self.assertEqual(row["risk_weight_fit_cutoff"], row["inner_origin"])
            self.assertEqual(row["validation_vintage"], row["outer_origin"])
            self.assertTrue(all(day < row["inner_origin"] for day in json.loads(row["training_origins"])))
            if row["period"] == "out_of_time":
                self.assertLessEqual(row["inner_target_end"], "2025-12-31")
        with (REMEDIATION_ROOT / "training_provenance.csv").open() as file:
            training = [row for row in csv.DictReader(file) if row["label"]]
        self.assertTrue(all(row["vintage"] == row["fit_cutoff"] and
                            all(day <= row["fit_cutoff"] for day in json.loads(row["first_releases"])) and
                            all(lo <= row["fit_cutoff"] <= hi for lo, hi in json.loads(row["intervals"])) for row in training))

    def test_recorded_fit_risk_pairs_never_use_future_vintages(self):
        with gzip.open(REMEDIATION_ROOT / "feature_risk_pairs.csv.gz", "rt") as file:
            pairs = list(csv.DictReader(file))
        self.assertGreater(len(pairs), 100)
        self.assertTrue(all(row["original_vintage"] < row["fit_cutoff"] == row["comparison_vintage"] and
                            all(lo <= row["fit_cutoff"] <= hi for lo, hi in json.loads(row["comparison_intervals"]) if lo)
                            for row in pairs if row["status"] == "matched"))

    def test_ties_keep_predefined_order(self):
        self.assertEqual(_first_minimum([("a", 1 + 5e-13), ("b", 1.0), ("c", 1.1)], 1e-12)[0], "a")
        self.assertEqual(_first_minimum([("a", 1.1), ("b", 1.0)], 1e-12)[0], "b")

    def test_candidate_selection_matches_recorded_inner_scores_at_every_origin(self):
        data = json.loads((REMEDIATION_ROOT / "historical_results.json").read_text())
        with (REMEDIATION_ROOT / "inner_validation.csv").open() as file:
            rows = [row for row in csv.DictReader(file) if row["period"] == "historical"]
        for fold in data["selections"]:
            inner = [row for row in rows if row["outer_origin"] == fold["origin"] and json.loads(row["configuration"]) == fold["selected"]]
            rmse = (sum((float(row["validation_prediction"]) - float(row["validation_actual"])) ** 2 for row in inner) / len(inner)) ** .5
            self.assertAlmostEqual(rmse, fold["selected_inner_rmse"])
            self.assertAlmostEqual(rmse, min(score for _, score in fold["winning_configurations"]))


class ComparisonAndArchiveTests(TestCase):
    def test_matched_sample_rejects_duplicate_and_different_identities(self):
        row = {"variant": C, "origin": "a", "target_start": "x", "target_end": "z", "prediction": 1}
        for second in (row, {**row, "variant": D, "origin": "b"}, {**row, "variant": D, "target_end": "q"}):
            with self.subTest(second=second), self.assertRaises(ValueError):
                score_predictions([row, second], {"a": 1}, PROTOCOL)

    def test_deterioration_undefined_and_zero_baseline_are_preserved(self):
        results = {C: {"mse": 0, "rmse": 0, "mae": 0, "r_squared": None},
                   D: {"mse": 1, "rmse": 1, "mae": 1, "r_squared": -1}}
        four = compare_metrics(results, C, D, 4, PROTOCOL)
        self.assertEqual(four[1]["observed_status"], "observed_deterioration")
        self.assertIsNone(four[1]["relative_improvement"])
        self.assertEqual(four[3]["observed_status"], "insufficient_evidence")
        self.assertEqual(compare_metrics(results, C, D, 1, PROTOCOL)[1]["observed_status"], "insufficient_evidence")

    def test_baseline_and_alternatives_load_without_fitting(self):
        with patch("app.modeling.remediation.fit_ridge", side_effect=AssertionError), patch(
                "app.modeling.remediation.fit_ols", side_effect=AssertionError):
            report = inspect_saved_remediation_experiment(topics=("risk_weights",))
        self.assertEqual(report["historical"]["sample_size"], 19)
        self.assertAlmostEqual(report["historical"]["metrics"][C]["rmse"], 1.167916, places=6)
        self.assertGreater(len(report["diagnostics"]["risk_rows"]), 0)
        self.assertIn(D2, report["historical"]["metrics"])
        self.assertIn(D3, report["historical"]["metrics"])
        self.assertIn(D, report["historical"]["metrics"])
        self.assertTrue(any(row["observed_status"] == "observed_deterioration" for row in report["historical"]["comparisons"]))

    def test_protocol_tampering_is_rejected(self):
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / "remediation_protocol.json").write_text("{}")
            (directory / "remediation_protocol.sha256").write_bytes((REMEDIATION_ROOT / "remediation_protocol.sha256").read_bytes())
            with self.assertRaises(ValueError):
                load_protocol(directory)
            self.assertEqual(inspect_saved_remediation_experiment(directory=directory)["status"], "unavailable")

    def test_out_of_time_score_requires_completed_quarter_and_three_months(self):
        report = compare_remediation_results("out_of_time")
        self.assertEqual(report["sample_size"], 3)
        self.assertEqual(report["coverage"][0]["origin"], "2025-12-31")
        self.assertEqual(report["coverage"][0]["target_start"], "2026-01-01")
        self.assertIsNone(report["coverage"][-1]["actual"])
        bundle = read_bundle(REMEDIATION_ROOT / "fitting_inputs.json.gz")
        first = restore_read(bundle["initial"]["GS10"], release_dates_only=True)
        origins = (date(2025, 12, 31), date(2026, 9, 30))
        targets = target_calendar(origins, first)
        for origin, message in zip(origins, ("unavailable", "incomplete"), strict=True):
            value, issue = score_completed_target(origin, date(2026, 12, 6), targets[origin], Read(issue="Scoring unavailable."))
            self.assertIsNone(value)
            self.assertIn(message, issue)
