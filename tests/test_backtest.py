"""Deterministic tests for historical labels and paired expanding-window OLS."""

import json
import unittest
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from math import sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.data.dataset_builder import (
    FEATURES, TARGET_SERIES, VERSIONS, component_dates, forecast_cutoffs, quarter_end,
    quarter_months, quarter_start, shift_month,
)
from app.data.schemas import Observation, ObservationBatch, QueryMode, Retrieval, SeriesMetadata
from app.modeling.backtest import (
    _validate_feature_provenance, load_aligned_data, run_backtest, select_training, validate_aligned,
)
from app.modeling.comparison import compare_models, compute_metrics, evaluate_models
from app.modeling.ols import fit_ols, predict_ols
from app.modeling.schemas import AlignedData, BacktestConfig, ForecastRow, Metrics, Prediction, TargetEvidence


DAYS = forecast_cutoffs(date(2018, 3, 31), date(2019, 12, 31))
CONFIG = BacktestConfig(6, DAYS[-2], DAYS[-1], 2, 5)
STAMP = datetime(2026, 1, 1, tzinfo=timezone.utc)


def fixture() -> AlignedData:
    rows = {name: [] for name in VERSIONS}
    targets = {}
    for index, cutoff in enumerate(DAYS, start=1):
        start = shift_month(quarter_start(cutoff), 3)
        months = quarter_months(start)
        releases = tuple(shift_month(day, 1).replace(day=5) for day in months)
        targets[cutoff] = TargetEvidence(months, releases, max(releases), (Decimal("9"),) * 3,
                                         tuple((day, date.max) for day in releases), (Decimal("99"),) * 3)
        for version_index, name in enumerate(VERSIONS, start=1):
            features = tuple((index / 10) ** power + version_index for power in range(1, 5))
            rows[name].append(ForecastRow(cutoff, start, quarter_end(start), features, Decimal("99")))
    return AlignedData({name: tuple(items) for name, items in rows.items()}, targets)


def snapshot(data, cutoff, *, mode=QueryMode.AS_OF, requested=None) -> ObservationBatch:
    start = min(target.observation_dates[0] for target in data.targets.values())
    rows = []
    for index, target in enumerate(data.targets.values(), start=1):
        for day, first in zip(target.observation_dates, target.first_releases, strict=True):
            if first is not None and first <= cutoff:
                rows.append(Observation(day, Decimal(index), cutoff, cutoff))
    retrieval = Retrieval("/fred/series/observations", mode, STAMP, requested or cutoff)
    metadata = SeriesMetadata(TARGET_SERIES, "Treasury yield", "Percent", "Monthly", "Not Seasonally Adjusted",
                              start, cutoff, cutoff, cutoff, retrieval)
    return ObservationBatch(metadata, start, cutoff, tuple(rows), retrieval)


class BacktestTests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        self.snapshots = {cutoff: snapshot(self.data, cutoff) for cutoff in DAYS[-2:]}

    def training(self, cutoff, evidence):
        return select_training(self.data.rows["naive"], self.data.targets, cutoff, evidence)

    def test_chronological_training_and_late_labels(self):
        cutoff = DAYS[-2]
        decisions = self.training(cutoff, self.snapshots[cutoff])
        self.assertEqual(tuple(item.row.cutoff for item in decisions), DAYS[:6])
        self.assertEqual(tuple(item.row.cutoff for item in decisions if item.value is not None), DAYS[:5])
        self.assertIn("after the training cutoff", decisions[-1].issue)

    def test_same_day_release_is_eligible(self):
        cutoff = DAYS[-2]
        target = self.data.targets[DAYS[5]]
        self.data.targets[DAYS[5]] = replace(target, first_releases=(*target.first_releases[:2], cutoff), complete_on=cutoff)
        decisions = self.training(cutoff, snapshot(self.data, cutoff))
        self.assertEqual(decisions[-1].value, Decimal("6"))

    def test_historical_vintage_values_are_used_per_fold(self):
        cutoff = DAYS[-2]
        stored = self.snapshots[cutoff]
        changed_day = self.data.targets[DAYS[0]].observation_dates[0]
        revised = replace(stored, observations=tuple(replace(row, value=Decimal("4")) if row.observation_date == changed_day
                                                     else row for row in stored.observations))
        audited = self.training(cutoff, revised)[0]
        self.assertEqual(audited.value, Decimal("2"))
        self.assertEqual(audited.evidence.initial_values, (Decimal("9"),) * 3)
        self.assertEqual(audited.row.actual, Decimal("99"))
        self.assertEqual(self.training(DAYS[-1], self.snapshots[DAYS[-1]])[0].value, Decimal("1"))

    def test_no_fallback_for_future_invalid_missing_or_latest_snapshot(self):
        cutoff = DAYS[-2]
        batch = self.snapshots[cutoff]
        first, *rest = batch.observations
        cases = (
            (replace(batch, observations=tuple(rest)), "lacks a valid"),
            (replace(batch, observations=(replace(first, realtime_start=DAYS[-1], realtime_end=DAYS[-1]), *rest)), "invalid at"),
            (replace(batch, observations=(replace(first, value=None), *rest)), "lacks a valid"),
            (snapshot(self.data, cutoff, mode=QueryMode.LATEST), "is invalid"),
            (snapshot(self.data, cutoff, requested=DAYS[-1]), "is invalid"),
            ("Historical archive unavailable.", "archive unavailable"),
        )
        for evidence, reason in cases:
            with self.subTest(reason=reason):
                audit = self.training(cutoff, evidence)[0]
                self.assertIsNone(audit.value)
                self.assertIn(reason, audit.issue)

    def test_unknown_first_release_is_excluded_even_when_a_version_is_present(self):
        cutoff = DAYS[-2]
        target = self.data.targets[DAYS[0]]
        self.data.targets[DAYS[0]] = replace(target, first_releases=(None, *target.first_releases[1:]), complete_on=None)
        decision = self.training(cutoff, self.snapshots[cutoff])[0]
        self.assertIsNone(decision.value)
        self.assertIn("unknown", decision.issue)

    def test_ols_intercept_and_slopes(self):
        features = [(0, 0), (1, 0), (0, 1), (1, 1), (2, 3)]
        labels = [2 + 3 * x - 4 * y for x, y in features]
        result = fit_ols(features, labels)
        self.assertEqual(result.rank, 3)
        for actual, expected in zip(result.coefficients, (2, 3, -4), strict=True):
            self.assertAlmostEqual(actual, expected)
        self.assertAlmostEqual(predict_ols(result, (3, 4)), -5)

    def test_metrics_and_constant_outcome(self):
        rows = tuple(Prediction("naive", day, day, day, actual, predicted, 5) for day, actual, predicted in
                     zip(DAYS[:3], (1, 2, 3), (2, 2, 1), strict=True))
        metrics = compute_metrics("naive", rows)
        self.assertAlmostEqual(metrics.rmse, sqrt(5 / 3))
        self.assertEqual(metrics.mae, 1)
        self.assertEqual(metrics.r_squared, -1.5)
        self.assertAlmostEqual(metrics.mean_signed_error, -1 / 3)
        self.assertEqual(metrics.predictions, 3)
        self.assertIsNone(compute_metrics("naive", rows[:1]).r_squared)
        self.assertIsNone(compute_metrics("naive", ()).rmse)

    def test_common_training_identities_and_evaluation_rows(self):
        with patch("app.modeling.backtest.fit_ols", wraps=fit_ols) as fit:
            result = run_backtest(self.data, self.snapshots, CONFIG)
        self.assertEqual([fold.training_sample_size for fold in result.folds], [5, 6])
        self.assertEqual([metric.predictions for metric in evaluate_models(result)], [2, 2, 2])
        for fold_index, fold in enumerate(result.folds):
            for version_index, version in enumerate(VERSIONS):
                call = fit.call_args_list[fold_index * 3 + version_index]
                self.assertEqual(call.args[0], [row.features for row in self.data.rows[version][:5 + fold_index]])
                self.assertEqual(call.args[1], list(range(1, 6 + fold_index)))
                self.assertEqual(fold.predictions[version_index].cutoff, DAYS[6 + fold_index])
                self.assertTrue(all(row.row.cutoff < fold.cutoff for row in fold.training))

    def test_insufficient_training_excludes_the_fold_for_all_models(self):
        result = run_backtest(self.data, self.snapshots, replace(CONFIG, minimum_training=6))
        self.assertIn("Insufficient", result.folds[0].issue)
        self.assertEqual(result.folds[0].predictions, ())
        self.assertEqual([metric.predictions for metric in evaluate_models(result)], [1, 1, 1])

    def test_rank_deficiency_excludes_the_fold_for_all_models(self):
        self.data.rows["naive"] = tuple(replace(row, features=(1, 1, 1, 1)) for row in self.data.rows["naive"])
        result = run_backtest(self.data, self.snapshots, CONFIG)
        for fold in result.folds:
            self.assertIn("Rank-deficient", fold.issue)
            self.assertEqual(fold.fits["naive"].rank, 1)
            self.assertIsNone(fold.fits["naive"].coefficients)
            self.assertEqual(fold.predictions, ())

    def test_rejects_mismatched_or_invalid_datasets_and_columns(self):
        rows = self.data.rows["naive"]
        for changed in (rows[::-1], (rows[0], rows[0], *rows[2:]),
                        (replace(rows[0], actual=Decimal("98")), *rows[1:]),
                        (replace(rows[0], features=(float("nan"), 1, 2, 3)), *rows[1:])):
            with self.subTest(changed=changed[0]):
                self.data.rows["naive"] = changed
                with self.assertRaises(ValueError):
                    validate_aligned(self.data)
        with TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "naive_aligned.csv").write_text("forecast_cutoff,not_a_feature\n2018-03-31,1\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid columns"):
                load_aligned_data(path)

    def test_feature_provenance_rejects_future_pit_versions_and_inconsistent_component_dates(self):
        cutoff = DAYS[0]
        quarter = shift_month(quarter_start(cutoff), -3)
        aligned = AlignedData({name: (replace(rows[0], features=(1, 1, 1, 1)),)
                               for name, rows in self.data.rows.items()}, {cutoff: self.data.targets[cutoff]})
        raw = []
        for version in VERSIONS:
            for feature in FEATURES:
                days = component_dates(feature, quarter)
                values = ["101", "100"] if feature.name == "inflation_yoy" else ["1"] * len(days)
                raw.append({"dataset_version": version, "forecast_cutoff": str(cutoff), "feature_name": feature.name,
                            "selected_quarter_start": str(quarter), "selected_quarter_end": str(quarter_end(quarter)),
                            "series_id": feature.series_id, "component_observation_dates": json.dumps(list(map(str, days))),
                            "component_values": json.dumps(values), "selection_snapshot_component_values": json.dumps(values),
                            "requested_as_of": str(cutoff), "value_requested_as_of": str(cutoff), "value_query_mode": "as_of",
                            "first_recorded_release_dates": json.dumps([str(cutoff)] * len(days)),
                            "returned_realtime_intervals": json.dumps([[str(cutoff), str(cutoff)]] * len(days)),
                            "final_feature_value": "1", "availability_status": "complete"})
        with patch("app.modeling.backtest._read_csv", return_value=raw):
            _validate_feature_provenance(Path("fixture.csv"), aligned)
            pit_gdp = raw[8]
            original = pit_gdp["returned_realtime_intervals"]
            pit_gdp["returned_realtime_intervals"] = '[ ["2020-01-01", "9999-12-31"] ]'
            with self.assertRaisesRegex(ValueError, "invalid historical evidence"):
                _validate_feature_provenance(Path("fixture.csv"), aligned)
            pit_gdp["returned_realtime_intervals"] = original
            selected = shift_month(quarter, -3)
            pit_gdp.update(selected_quarter_start=str(selected), selected_quarter_end=str(quarter_end(selected)),
                           component_observation_dates=json.dumps([str(selected)]))
            with self.assertRaisesRegex(ValueError, "component evidence differs"):
                _validate_feature_provenance(Path("fixture.csv"), aligned)

    def test_pairwise_direction_and_zero_denominator(self):
        first = Metrics("naive", 3, 3, 1, -0.2, 0.5)
        second = Metrics("lag_adjusted", 3, 2, 1, -0.5, 0)
        comparisons = {row.metric: row for row in compare_models((first, second))}
        self.assertEqual(comparisons["rmse"].signed_difference, 1)
        self.assertEqual(comparisons["rmse"].relative_difference_percent, 50)
        self.assertEqual(comparisons["r_squared"].relative_difference_percent, 60)
        self.assertEqual(comparisons["mean_signed_error"].absolute_difference, 0.5)
        self.assertIsNone(comparisons["mean_signed_error"].relative_difference_percent)


if __name__ == "__main__":
    unittest.main()
