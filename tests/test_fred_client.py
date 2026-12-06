"""Offline tests for the reusable FRED client."""

import logging
import os
import unittest
from datetime import date, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from time import monotonic
from unittest.mock import Mock, patch

import requests

from app.data.fred_client import (
    AuthenticationError,
    FredClient,
    HistoricalArchiveUnavailable,
    HistoricalLimitExceeded,
    InvalidSeriesError,
    NetworkError,
    RateLimitError,
    ResponseError,
)
from app.data.schemas import Availability, QueryMode
from app.audit.validation import HistoricalGate
from app.data.forecast_schedule import HistoricalBudget


KEY = "a" * 31 + "1"
DAY = "2024-01-01"
CUTOFF = "2024-05-01"
SERIES = "A191RL1Q225SBEA"


def response(payload, status=200, headers=None):
    return Mock(status_code=status, headers=headers or {}, json=Mock(return_value=payload))


def page(field, rows, *, offset=0, count=None):
    return response({field: rows, "offset": offset, "count": len(rows) if count is None else count})


def observation(value="1.4", *, start=CUTOFF, end=CUTOFF, day=DAY):
    return {"date": day, "value": value, "realtime_start": start, "realtime_end": end}


def series_metadata(cutoff=CUTOFF):
    return {"id": SERIES, "title": "Real Gross Domestic Product", "units": "Percent Change from Preceding Period",
            "frequency": "Quarterly", "seasonal_adjustment": "Seasonally Adjusted Annual Rate",
            "observation_start": "1947-04-01", "observation_end": DAY,
            "realtime_start": cutoff, "realtime_end": cutoff}


class FredClientTests(unittest.TestCase):
    def setUp(self):
        self.client = FredClient(api_key=KEY)
        self.addCleanup(self.client.close)
        self.get = Mock()
        self.client._session.get = self.get
        self.sleep = self.enterContext(patch("app.data.fred_client.sleep"))

    def test_shared_gate_charges_metadata_pages_and_retries(self):
        gate = HistoricalGate(HistoricalBudget(3), monotonic() + 25)
        self.client.request_gate = gate
        self.get.side_effect = [response({"seriess": [series_metadata()]}),
            page("vintage_dates", ["2024-01-01"], count=2), response({}, status=503)]
        self.client.get_series_metadata(SERIES)
        self.client.get_series_metadata(SERIES)
        with self.assertRaises(HistoricalLimitExceeded):
            self.client.get_vintage_dates(SERIES)
        self.assertEqual(self.get.call_count, 3)
        self.assertEqual(self.client.request_count, gate.count)
        self.assertEqual(self.get.call_args.kwargs["params"]["offset"], 1)

    def test_retry_after_cannot_sleep_past_historical_deadline(self):
        gate = HistoricalGate(HistoricalBudget(), monotonic() + 2)
        self.client.request_gate = gate
        self.get.return_value = response({}, status=429, headers={"Retry-After": "10"})
        with self.assertRaises(HistoricalLimitExceeded):
            self.client.get_series_metadata(SERIES)
        self.assertEqual(gate.count, 1)
        self.assertLessEqual(self.get.call_args.kwargs["timeout"], 2)
        self.sleep.assert_not_called()

    def test_latest_observations_preserve_dates_values_and_metadata(self):
        self.get.side_effect = [page("observations", [observation()]), response({"seriess": [series_metadata()]})]
        result = self.client.get_latest_observations(SERIES, DAY, date.fromisoformat(DAY))
        row = result.observations[0]
        self.assertEqual(result.series_id, SERIES)
        self.assertEqual(result.metadata.units, "Percent Change from Preceding Period")
        self.assertEqual(result.metadata.frequency, "Quarterly")
        self.assertEqual(result.metadata.seasonal_adjustment, "Seasonally Adjusted Annual Rate")
        self.assertEqual((row.observation_date, row.value), (date.fromisoformat(DAY), Decimal("1.4")))
        self.assertEqual((row.realtime_start, row.realtime_end), (date.fromisoformat(CUTOFF),) * 2)
        self.assertIsNone(row.first_recorded_release_date)
        self.assertEqual(result.retrieval.source_endpoint, "/fred/series/observations")
        self.assertEqual(result.retrieval.query_mode, QueryMode.LATEST)
        self.assertIsNone(result.retrieval.requested_as_of)
        self.assertEqual(result.retrieval.retrieved_at.utcoffset(), timedelta(0))
        request = self.get.call_args_list[0]
        self.assertNotIn("realtime_start", request.kwargs["params"])
        self.assertEqual(request.kwargs["timeout"], 15)
        self.assertFalse(request.kwargs["allow_redirects"])

    def test_historical_parameters_and_availability_are_separate_from_release_dates(self):
        self.get.side_effect = [
            page("observations", [observation("1.6", start="2024-04-25", end="2024-05-29")]),
            response({"seriess": [series_metadata()]}),
        ]
        snapshot = self.client.get_as_of_observations(SERIES, DAY, DAY, CUTOFF)
        for call in self.get.call_args_list:
            params = call.kwargs["params"]
            self.assertEqual((params["realtime_start"], params["realtime_end"]), (CUTOFF, CUTOFF))
        row = snapshot.observations[0]
        self.assertEqual(snapshot.retrieval.requested_as_of, date(2024, 5, 1))
        self.assertEqual(row.realtime_start, date(2024, 4, 25))
        self.assertEqual(row.realtime_end, date(2024, 5, 29))
        self.assertIsNone(row.first_recorded_release_date)
        self.assertEqual(snapshot.availability_on(date.fromisoformat(DAY)), Availability.AVAILABLE)

    def test_explicit_missing_value_preserves_zero_as_a_numeric_value(self):
        self.get.side_effect = [
            page("observations", [observation("."), observation("0", day="2024-02-01")]),
            response({"seriess": [series_metadata()]}),
        ]
        snapshot = self.client.get_as_of_observations(SERIES, DAY, "2024-02-01", CUTOFF)
        missing, zero = snapshot.observations
        self.assertTrue(missing.is_missing)
        self.assertIsNone(missing.value)
        self.assertFalse(zero.is_missing)
        self.assertEqual(zero.value, Decimal(0))
        self.assertEqual(snapshot.availability_on(date.fromisoformat(DAY)), Availability.MISSING_VALUE)

    def test_empty_snapshot_can_have_unknown_or_later_publication(self):
        before = "2024-03-31"
        self.get.side_effect = [
            page("observations", []), page("vintage_dates", ["2014-09-26"]),
            response({"seriess": [series_metadata(before)]}),
            page("observations", [observation("1.6", start="2024-04-25", end="2024-05-29")]),
            response({"seriess": [series_metadata()]}),
        ]
        snapshot = self.client.get_as_of_observations(SERIES, DAY, DAY, before)
        self.assertEqual(snapshot.observations, ())
        self.assertEqual(snapshot.availability_on(date.fromisoformat(DAY)), Availability.UNKNOWN_PUBLICATION_TIMING)
        initial = self.client.get_initial_releases(SERIES, DAY, DAY)
        self.assertEqual(initial.observations[0].first_recorded_release_date, date(2024, 4, 25))
        self.assertEqual(snapshot.availability_on(date.fromisoformat(DAY), initial_releases=initial),
                         Availability.NOT_YET_AVAILABLE)
        params = self.get.call_args_list[3].kwargs["params"]
        self.assertEqual((params["output_type"], params["realtime_start"], params["realtime_end"]),
                         (4, "1776-07-04", "9999-12-31"))

    def test_archive_unavailable_error_never_falls_back_to_latest(self):
        self.get.return_value = response({"error_message": "The series does not exist for the specified realtime period."}, 400)
        with self.assertRaises(HistoricalArchiveUnavailable):
            self.client.get_as_of_observations(SERIES, "2010-04-01", "2010-04-01", "2010-06-30")
        self.get.assert_called_once()

    def test_empty_snapshot_before_series_archive_is_unavailable(self):
        self.get.side_effect = [page("observations", []), page("vintage_dates", ["2014-09-26"])]
        with self.assertRaises(HistoricalArchiveUnavailable):
            self.client.get_as_of_observations(SERIES, "2010-04-01", "2010-04-01", "2010-06-30")

    def test_invalid_series_and_malformed_response(self):
        self.get.side_effect = [
            response({"error_message": "Bad Request. The series does not exist."}, 400),
            page("observations", [observation(day="2024-02-01")]),
        ]
        with self.assertRaises(InvalidSeriesError):
            self.client.get_series_metadata("UNKNOWN")
        with self.assertRaises(ResponseError):
            self.client.get_latest_observations(SERIES, DAY, DAY)

    def test_revision_history_preserves_actual_versions_of_one_observation(self):
        self.get.side_effect = [page("observations", [
            observation("1.3", start="2024-05-30", end="2024-06-26"),
            observation("1.6", start="2024-04-25", end="2024-05-29"),
        ]), response({"seriess": [series_metadata()]})]
        history = self.client.get_revision_history(SERIES, DAY)
        self.assertEqual(history.retrieval.query_mode, QueryMode.REVISION_HISTORY)
        self.assertEqual([row.value for row in history.observations], [Decimal("1.6"), Decimal("1.3")])
        self.assertEqual([row.realtime_start.day for row in history.observations], [25, 30])
        self.assertTrue(all(row.observation_date == date.fromisoformat(DAY) for row in history.observations))
        params = self.get.call_args_list[0].kwargs["params"]
        self.assertEqual((params["observation_start"], params["observation_end"], params["output_type"]), (DAY, DAY, 1))

    def test_vintage_pagination_uses_returned_row_count_as_next_offset(self):
        self.get.side_effect = [
            page("vintage_dates", ["2024-04-25", "2024-05-30"], count=3),
            page("vintage_dates", ["2024-06-27"], count=3, offset=2),
        ]
        vintages = self.client.get_vintage_dates(SERIES)
        self.assertEqual(vintages.dates, (date(2024, 4, 25), date(2024, 5, 30), date(2024, 6, 27)))
        self.assertEqual([call.kwargs["params"]["offset"] for call in self.get.call_args_list], [0, 2])

    def test_search_returns_structured_metadata_and_checks_limit(self):
        self.get.return_value = page("seriess", [series_metadata()], count=99)
        match, = self.client.search_series("real GDP growth", 1)
        self.assertEqual(match.retrieval.query_mode, QueryMode.SEARCH)
        self.assertEqual(self.get.call_args.kwargs["params"]["search_text"], "real GDP growth")
        with self.assertRaises(ValueError):
            self.client.search_series("real GDP growth", 0)
        self.get.assert_called_once()

    def test_rate_limit_respects_retry_after_and_can_recover(self):
        self.get.side_effect = [response({}, 429, {"Retry-After": "3"}), response({"seriess": [series_metadata()]})]
        self.assertEqual(self.client.get_series_metadata(SERIES).series_id, SERIES)
        self.sleep.assert_called_once_with(3)
        self.assertEqual(self.get.call_count, 2)

    def test_rate_limit_retries_are_bounded(self):
        self.get.return_value = response({}, 429)
        with self.assertRaises(RateLimitError):
            self.client.get_series_metadata(SERIES)
        self.assertEqual(self.get.call_count, 3)
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [1, 2])

    def test_rate_limit_does_not_retry_earlier_than_long_server_delay(self):
        self.get.return_value = response({}, 429, {"Retry-After": "120"})
        with self.assertRaises(RateLimitError):
            self.client.get_series_metadata(SERIES)
        self.get.assert_called_once()
        self.sleep.assert_not_called()

    def test_cache_reuse_separation_and_clear(self):
        self.get.side_effect = [
            page("observations", [observation("1.4")]), response({"seriess": [series_metadata()]}),
            page("observations", [observation("1.6")]), response({"seriess": [series_metadata()]}),
            page("observations", [observation("1.7")]), response({"seriess": [series_metadata()]}),
        ]
        latest = self.client.get_latest_observations(SERIES, DAY, DAY)
        self.assertEqual(latest, self.client.get_latest_observations(SERIES, DAY, DAY))
        snapshot = self.client.get_as_of_observations(SERIES, DAY, DAY, CUTOFF)
        self.assertEqual(snapshot, self.client.get_as_of_observations(SERIES, DAY, DAY, CUTOFF))
        self.assertEqual((latest.observations[0].value, snapshot.observations[0].value), (Decimal("1.4"), Decimal("1.6")))
        self.assertEqual(self.get.call_count, 4)
        self.assertNotIn(KEY, repr(self.client._cache))
        self.client.clear_cache()
        self.assertEqual(self.client.get_latest_observations(SERIES, DAY, DAY).observations[0].value, Decimal("1.7"))
        self.assertEqual(self.get.call_count, 6)

    def test_api_key_is_excluded_from_http_and_network_errors_and_debug_logs(self):
        url = f"https://api.stlouisfed.org/fred/series?api_key={KEY}"
        self.get.return_value = response({"error_message": f"Invalid api_key: {url}"}, 400)
        with self.assertRaises(AuthenticationError) as caught:
            self.client.get_series_metadata(SERIES)
        self.assertNotIn(KEY, str(caught.exception))

        def fail(*args, **kwargs):
            logger = logging.getLogger("urllib3.connectionpool")
            logger.debug("GET %s", url)
            logger.debug("Transport diagnostic test marker")
            raise requests.ConnectionError(url)

        self.get.side_effect = fail
        with self.assertLogs("urllib3.connectionpool", "DEBUG") as logs:
            with self.assertRaises(NetworkError) as caught:
                self.client.get_series_metadata(SERIES)
        self.assertTrue(all("Transport diagnostic test marker" in line for line in logs.output))
        self.assertNotIn(KEY, str(caught.exception))
        self.assertIsNone(caught.exception.__context__)

    def test_success_response_cannot_echo_the_key_into_the_cache(self):
        self.get.return_value = response({"seriess": [{**series_metadata(), "notes": KEY}]})
        with self.assertRaises(ResponseError) as caught:
            self.client.get_series_metadata(SERIES)
        self.assertNotIn(KEY, str(caught.exception))
        self.assertFalse(self.client._cache)

    def test_process_environment_takes_priority_and_file_is_optional(self):
        with patch.dict(os.environ, {"FRED_API_KEY": KEY}, clear=True):
            with patch("app.data.fred_client.dotenv_values") as read_file:
                with FredClient(env_file=None):
                    pass
                with FredClient(env_file=Path("unused.env")):
                    pass
                read_file.assert_not_called()
        with patch.dict(os.environ, {}, clear=True):
            with patch("app.data.fred_client.dotenv_values", return_value={"FRED_API_KEY": KEY}) as read_file:
                with FredClient(env_file=Path("local.env")):
                    pass
                read_file.assert_called_once_with(Path("local.env"), interpolate=False)
            with self.assertRaises(AuthenticationError):
                FredClient(env_file=None)

    def test_invalid_date_range_is_rejected_before_request(self):
        with self.assertRaises(ValueError):
            self.client.get_latest_observations(SERIES, "2024-02-01", DAY)
        with self.assertRaises(ValueError):
            self.client.get_as_of_observations(SERIES, DAY, DAY, "20240201")
        self.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
