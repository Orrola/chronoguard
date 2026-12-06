"""Offline tests for quarter selection, feature construction, and alignment."""

import json
import unittest
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

from app.data.dataset_builder import (
    FEATURES, LOOKBACK_QUARTERS, TARGET_COLUMN, TARGET_DATA_END, TARGET_SERIES, VERSIONS, Inputs, Read, build_datasets,
    component_dates, forecast_cutoffs, quarter_months, quarter_start, select_quarter, shift_month, snapshot_start,
)
from app.data.fred_client import HistoricalArchiveUnavailable
from app.data.schemas import Observation, ObservationBatch, QueryMode, Retrieval, SeriesMetadata
from scripts.build_demo_datasets import read_data


FIRST = date(2015, 3, 31)
SECOND = date(2015, 6, 30)
FIRST_QUARTER = date(2015, 1, 1)
PRIOR_QUARTER = date(2014, 10, 1)
LATEST = date(2026, 1, 2)
STAMP = datetime(2026, 1, 2, tzinfo=timezone.utc)
GDP, CPI, UNEMPLOYMENT, FEDFUNDS = FEATURES


def observation(day, value, vintage=LATEST, *, first_recorded=None):
    return Observation(day, Decimal(value) if value is not None else None, vintage, vintage, first_recorded)


def read(series, rows, mode=QueryMode.LATEST, cutoff=None, start=date(2013, 1, 1)):
    retrieval = Retrieval("/fred/series/observations", mode, STAMP, cutoff)
    metadata = SeriesMetadata(series, "Fixture series", "Fixture units", "Fixture frequency", "Fixture adjustment",
                              start, TARGET_DATA_END, cutoff or LATEST, cutoff or LATEST, retrieval)
    return Read(ObservationBatch(metadata, start, cutoff or TARGET_DATA_END, tuple(rows), retrieval))


def fixture(cutoffs=(FIRST,)):
    latest, initial, snapshots = {}, {}, {}
    for feature in FEATURES:
        current_values = ("4", "4", "4")
        older_values = ("2", "2", "2")
        if feature == CPI:
            current_values = ("110", "100")
            older_values = ("108", "100")
        if feature == UNEMPLOYMENT:
            current_values = ("7", "8", "9")
            older_values = ("4", "5", "6")
        latest_rows, release_rows = {}, {}
        for cutoff in cutoffs:
            quarter = quarter_start(cutoff)
            older = shift_month(quarter, -3)
            for period, component_values in ((older, older_values), (quarter, current_values)):
                for day, value in zip(component_dates(feature, period), component_values):
                    latest_rows[day] = observation(day, value)
            older_dates = component_dates(feature, older)
            pit_values = ("103", "100") if feature == CPI else ("1", "2", "3")
            snapshot_rows = [observation(day, value, cutoff) for day, value in zip(older_dates, pit_values)]
            # One unavailable component is enough to disqualify the current quarter.
            blocked_day = component_dates(feature, quarter)[0] if feature in (GDP, CPI) else quarter_months(quarter)[-1]
            release_rows[blocked_day] = observation(blocked_day, "1", shift_month(cutoff, 1),
                                                    first_recorded=shift_month(cutoff, 1))
            snapshots[feature.series_id, cutoff] = read(feature.series_id, snapshot_rows, QueryMode.AS_OF, cutoff)
        latest[feature.series_id] = read(feature.series_id, latest_rows.values())
        initial[feature.series_id] = read(feature.series_id, release_rows.values(), QueryMode.INITIAL_RELEASE)

    latest_target, first_target = [], []
    for cutoff in cutoffs:
        quarter = shift_month(quarter_start(cutoff), 3)
        for day, value in zip(quarter_months(quarter), ("3", "4", "5"), strict=True):
            release = shift_month(day, 1).replace(day=5)
            latest_target.append(observation(day, value))
            first_target.append(observation(day, value, release, first_recorded=release))
    latest[TARGET_SERIES] = read(TARGET_SERIES, latest_target)
    initial[TARGET_SERIES] = read(TARGET_SERIES, first_target, QueryMode.INITIAL_RELEASE)
    return Inputs(latest, initial, snapshots)


def feature_record(tables, feature, version, cutoff=FIRST):
    return next(row for row in tables["feature_provenance"]
                if (row["forecast_cutoff"], row["feature_name"], row["dataset_version"]) ==
                (cutoff, feature.name, version))


class DatasetBuilderTests(unittest.TestCase):
    def test_forecast_cutoffs_and_next_quarter_targets(self):
        cutoffs = forecast_cutoffs()
        self.assertEqual((len(cutoffs), cutoffs[0], cutoffs[-1]), (43, FIRST, date(2025, 9, 30)))
        self.assertEqual(cutoffs[3:5], (date(2015, 12, 31), date(2016, 3, 31)))
        with self.assertRaises(ValueError):
            forecast_cutoffs(date(2015, 3, 30), SECOND)
        tables = build_datasets(fixture((FIRST, SECOND)), (FIRST, SECOND))
        first, second = tables["target_provenance"]
        self.assertEqual((first["target_quarter_start"], first["target_quarter_end"]), (date(2015, 4, 1), SECOND))
        self.assertEqual(json.loads(first["target_observation_dates"]), ["2015-04-01", "2015-05-01", "2015-06-01"])
        self.assertEqual(first["all_components_first_recorded_available_on"], date(2015, 7, 5))
        self.assertEqual(second["target_quarter_start"], date(2015, 7, 1))

    def test_gdp_uses_native_value_and_latest_eligible_quarter(self):
        tables = build_datasets(fixture(), (FIRST,))
        self.assertEqual(tables["naive"][0][GDP.name], Decimal("4"))
        self.assertEqual(tables["lag_adjusted"][0][GDP.name], Decimal("2"))
        self.assertEqual(tables["point_in_time"][0][GDP.name], Decimal("1"))
        pit = feature_record(tables, GDP, "point_in_time")
        self.assertEqual(pit["selected_quarter_start"], PRIOR_QUARTER)
        self.assertEqual(pit["quarters_behind_cutoff"], 1)
        self.assertIn("2015-04-01", pit["rejected_newer_quarters"])

    def test_cpi_uses_both_observations_from_the_same_source(self):
        tables = build_datasets(fixture(), (FIRST,))
        self.assertEqual([tables[version][0][CPI.name] for version in VERSIONS], [10, 8, 3])
        row = feature_record(tables, CPI, "point_in_time")
        self.assertEqual(json.loads(row["component_observation_dates"]), ["2014-12-01", "2013-12-01"])
        self.assertEqual(json.loads(row["component_values"]), ["103", "100"])
        self.assertEqual(snapshot_start(CPI, FIRST), date(2013, 3, 1))

    def test_cpi_requires_prior_year_observation_even_with_available_numerator(self):
        inputs = fixture()
        current, prior_year = component_dates(CPI, FIRST_QUARTER)
        source = inputs.snapshots[CPI.series_id, FIRST]
        snapshot = read(CPI.series_id, [*source.rows.values(), observation(current, "110", FIRST)], QueryMode.AS_OF, FIRST)
        initial = read(CPI.series_id, [observation(prior_year, "100", date(2015, 4, 15),
                                                  first_recorded=date(2015, 4, 15))], QueryMode.INITIAL_RELEASE)
        self.assertEqual(select_quarter(CPI, FIRST, snapshot, initial).quarter, PRIOR_QUARTER)
        unknown = read(CPI.series_id, [], QueryMode.INITIAL_RELEASE)
        selected = select_quarter(CPI, FIRST, snapshot, unknown)
        self.assertIsNone(selected.quarter)
        self.assertEqual(selected.status, "archive_evidence_incomplete")

    def test_means_require_all_three_months_and_target_is_shared(self):
        inputs = fixture()
        tables = build_datasets(inputs, (FIRST,))
        self.assertEqual([tables[version][0][UNEMPLOYMENT.name] for version in VERSIONS], [8, 5, 2])
        self.assertEqual([tables[version][0][TARGET_COLUMN] for version in VERSIONS], [4, 4, 4])
        existing = inputs.latest[TARGET_SERIES]
        inputs.latest[TARGET_SERIES] = read(TARGET_SERIES, list(existing.rows.values())[:-1])
        tables = build_datasets(inputs, (FIRST,))
        self.assertTrue(all(tables[version][0][TARGET_COLUMN] is None for version in VERSIONS))
        self.assertEqual([tables[version][0][UNEMPLOYMENT.name] for version in VERSIONS], [8, 5, 2])
        self.assertTrue(all(not tables[f"{version}_aligned"] for version in VERSIONS))
        self.assertIn("2015-06-01", tables["target_provenance"][0]["missing_or_archive_reason"])

    def test_missing_month_is_preserved_and_alignment_uses_common_intersection(self):
        inputs = fixture((FIRST, SECOND))
        source = inputs.latest[UNEMPLOYMENT.series_id]
        rows = dict(source.rows)
        missing_day = date(2015, 6, 1)
        rows[missing_day] = replace(rows[missing_day], value=None)
        inputs.latest[UNEMPLOYMENT.series_id] = read(UNEMPLOYMENT.series_id, rows.values())
        tables = build_datasets(inputs, (FIRST, SECOND))
        self.assertTrue(all(len(tables[version]) == 2 for version in VERSIONS))
        for version in VERSIONS:
            self.assertEqual([row["forecast_cutoff"] for row in tables[f"{version}_aligned"]], [FIRST])
        self.assertIsNone(tables["naive"][1][UNEMPLOYMENT.name])
        self.assertIn("explicit missing value", tables["dataset_diagnostics"][1]["naive_feature_issues"])

    def test_lag_adjusted_and_pit_share_component_dates_and_pit_avoids_future_values(self):
        tables = build_datasets(fixture(), (FIRST,))
        for feature in FEATURES:
            lag = feature_record(tables, feature, "lag_adjusted")
            pit = feature_record(tables, feature, "point_in_time")
            self.assertEqual(lag["component_observation_dates"], pit["component_observation_dates"])
            self.assertEqual(lag["selection_snapshot_component_values"], pit["component_values"])
            self.assertEqual(pit["value_requested_as_of"], FIRST)
            self.assertIsNone(lag["value_requested_as_of"])
            self.assertTrue(all(start <= FIRST.isoformat() <= end
                                for start, end in json.loads(pit["returned_realtime_intervals"])))

    def test_failed_historical_archive_keeps_pit_and_lag_blank(self):
        inputs = fixture()
        fetch = Mock(side_effect=HistoricalArchiveUnavailable("Archive unavailable."))
        inputs.snapshots[GDP.series_id, FIRST] = read_data(fetch, GDP.series_id, PRIOR_QUARTER, FIRST, FIRST)
        tables = build_datasets(inputs, (FIRST,))
        self.assertEqual(tables["naive"][0][GDP.name], 4)
        for version in ("lag_adjusted", "point_in_time"):
            self.assertIsNone(tables[version][0][GDP.name])
            self.assertEqual(feature_record(tables, GDP, version)["availability_status"], "snapshot_unavailable")
            self.assertIn("Archive unavailable", tables["dataset_diagnostics"][0][f"{version}_feature_issues"])

    def test_wrong_mode_or_future_interval_cannot_supply_pit_values(self):
        inputs = fixture()
        inputs.snapshots[GDP.series_id, FIRST] = inputs.latest[GDP.series_id]
        tables = build_datasets(inputs, (FIRST,))
        self.assertEqual(feature_record(tables, GDP, "point_in_time")["availability_status"], "invalid_snapshot")

        future = observation(FIRST_QUARTER, "99", date(2015, 4, 1))
        inputs.snapshots[GDP.series_id, FIRST] = read(GDP.series_id, [future], QueryMode.AS_OF, FIRST)
        tables = build_datasets(inputs, (FIRST,))
        self.assertIsNone(tables["point_in_time"][0][GDP.name])
        self.assertEqual(feature_record(tables, GDP, "point_in_time")["availability_status"], "archive_evidence_incomplete")

    def test_latest_missing_component_does_not_change_shared_selected_period(self):
        inputs = fixture()
        source = inputs.latest[GDP.series_id]
        inputs.latest[GDP.series_id] = read(GDP.series_id, [row for day, row in source.rows.items() if day != PRIOR_QUARTER])
        tables = build_datasets(inputs, (FIRST,))
        lag = feature_record(tables, GDP, "lag_adjusted")
        pit = feature_record(tables, GDP, "point_in_time")
        self.assertEqual(lag["component_observation_dates"], pit["component_observation_dates"])
        self.assertIsNone(lag["final_feature_value"])
        self.assertEqual(pit["final_feature_value"], 1)

    def test_lookback_limit_excludes_an_older_available_quarter(self):
        rows = [observation(shift_month(FIRST_QUARTER, -3 * lag), None, FIRST)
                for lag in range(LOOKBACK_QUARTERS + 1)]
        rows.append(observation(shift_month(FIRST_QUARTER, -3 * (LOOKBACK_QUARTERS + 1)), "99", FIRST))
        snapshot = read(GDP.series_id, rows, QueryMode.AS_OF, FIRST)
        initial = read(GDP.series_id, [], QueryMode.INITIAL_RELEASE)
        selection = select_quarter(GDP, FIRST, snapshot, initial)
        self.assertEqual(selection.status, "lookback_exhausted")
        self.assertIsNone(selection.quarter)
        self.assertEqual(len(selection.rejected), LOOKBACK_QUARTERS + 1)


if __name__ == "__main__":
    unittest.main()
