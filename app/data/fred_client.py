"""Session-scoped client for the official FRED and ALFRED V1 API."""

import json
import logging
import os
import re
from collections.abc import Iterator
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from pathlib import Path
from time import monotonic, sleep
from typing import Any, Self

import requests
from dotenv import dotenv_values

from app.data.schemas import Observation, ObservationBatch, QueryMode, Retrieval, SeriesMetadata, VintageDates


BASE_URL = "https://api.stlouisfed.org"
SERIES = "/fred/series"
SEARCH = f"{SERIES}/search"
OBSERVATIONS = f"{SERIES}/observations"
VINTAGES = f"{SERIES}/vintagedates"
DEFAULT_ENV = Path(__file__).resolve().parents[2] / ".env"
FULL_ARCHIVE = {"realtime_start": "1776-07-04", "realtime_end": "9999-12-31"}
DateInput = date | str


class FredError(Exception):
    """A sanitized FRED client failure."""


class AuthenticationError(FredError):
    """The API key is missing, invalid, or rejected."""


class InvalidSeriesError(FredError):
    """FRED does not recognize the series."""


class HistoricalArchiveUnavailable(FredError):
    """FRED cannot supply a snapshot for the requested real-time date."""


class NetworkError(FredError):
    """A connection failure or timeout exhausted the request attempts."""


class RateLimitError(FredError):
    """The request hit a rate limit and the client cannot retry further."""


class ResponseError(FredError):
    """The API response failed status or structure validation."""


class HistoricalLimitExceeded(FredError):
    """The run's aggregate historical HTTP or time budget is exhausted."""


class _AuthenticatedRequestFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        return not ("/fred/" in message and "api_key=" in message.lower())


_REQUEST_FILTER = _AuthenticatedRequestFilter()


def _retry_delay(header: str | None, attempt: int) -> float:
    if header is not None:
        try:
            return max(0, int(header))
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(header)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return max(0, (retry_at - datetime.now(timezone.utc)).total_seconds())
            except (ValueError, TypeError, OverflowError):
                pass
    return 2 ** attempt


def _date(value: DateInput) -> date:
    if type(value) is date:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError("Use a date or a valid YYYY-MM-DD string.")


def _series_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", value):
        raise ValueError("Provide a valid FRED series ID.")
    return value


def _metadata(row: Any, retrieval: Retrieval) -> SeriesMetadata:
    try:
        fields = [row[name] for name in ("id", "title", "units", "frequency", "seasonal_adjustment")]
        if any(not isinstance(field, str) or not field for field in fields):
            raise ValueError
        _series_id(fields[0])
        start, end = _date(row["observation_start"]), _date(row["observation_end"])
        realtime_start, realtime_end = _date(row["realtime_start"]), _date(row["realtime_end"])
        if start > end or realtime_start > realtime_end:
            raise ValueError
        if retrieval.requested_as_of and not realtime_start <= retrieval.requested_as_of <= realtime_end:
            raise ValueError
        return SeriesMetadata(*fields, start, end, realtime_start, realtime_end, retrieval)
    except (KeyError, TypeError, ValueError):
        raise ResponseError("Unexpected FRED series metadata.") from None


class FredClient:
    """Retrieve native-frequency FRED records and cache requests for this client."""

    def __init__(
        self, *, api_key: str | None = None, env_file: Path | None = DEFAULT_ENV, timeout: float = 15,
    ) -> None:
        key = api_key if api_key is not None else os.environ.get("FRED_API_KEY", "")
        if not key.strip() and api_key is None and env_file is not None:
            key = dotenv_values(env_file, interpolate=False).get("FRED_API_KEY") or ""
        self._api_key = key.strip()
        if not re.fullmatch(r"[a-z0-9]{32}", self._api_key):
            raise AuthenticationError("Missing or invalid FRED_API_KEY.")
        if not 0 < timeout < float("inf"):
            raise ValueError("The request timeout must be finite and positive.")
        self._timeout = timeout
        self._session = requests.Session()
        self._request_count = 0
        self.request_gate = None
        self._cache: dict[tuple[str, tuple[tuple[str, str | int], ...]], tuple[dict, datetime]] = {}
        for name in ("urllib3.connectionpool", "urllib3.util.retry"):
            logging.getLogger(name).addFilter(_REQUEST_FILTER)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._session.close()

    def clear_cache(self) -> None:
        self._cache.clear()

    @property
    def request_count(self) -> int:
        """Count HTTP request attempts, including retries and excluding cache hits."""
        return self._request_count

    def _get_json(self, endpoint: str, **params: str | int) -> tuple[dict, datetime]:
        if any(self._api_key in str(value) for value in params.values()):
            raise ValueError("A query parameter contains the FRED credential.")
        identity = endpoint, tuple(sorted(params.items()))
        if identity in self._cache:
            return self._cache[identity]

        for attempt in range(3):
            response = None
            failure = "Network request failed"
            remaining = self.request_gate() if self.request_gate else None
            attempt_deadline = monotonic() + remaining if remaining is not None else None
            try:
                self._request_count += 1
                response = self._session.get(
                    BASE_URL + endpoint, params={**params, "file_type": "json", "api_key": self._api_key},
                    timeout=min(self._timeout, remaining) if remaining is not None else self._timeout,
                    allow_redirects=False,
                )
            except requests.Timeout:
                failure = "Request timed out"
            except requests.RequestException:
                pass
            if response is None:
                if attempt == 2:
                    raise NetworkError(f"{failure} after three attempts.")
                delay = _retry_delay(None, attempt)
            elif response.status_code not in (429, 500, 502, 503, 504) or attempt == 2:
                break
            else:
                delay = _retry_delay(response.headers.get("Retry-After"), attempt)
                if delay > 30:
                    break
            if attempt_deadline is not None and delay >= attempt_deadline - monotonic():
                raise HistoricalLimitExceeded("The historical deadline does not allow another HTTP retry.")
            sleep(delay)

        try:
            payload = response.json()
        except ValueError:
            payload = None
        status = response.status_code
        message = payload.get("error_message") if isinstance(payload, dict) else None
        message = message.lower() if isinstance(message, str) else ""
        if status == 429:
            raise RateLimitError("FRED rate limit reached (HTTP 429).")
        if status in (401, 403) or (status == 400 and "api_key" in message):
            raise AuthenticationError(f"FRED rejected authentication (HTTP {status}).")
        if status == 400 and "invalid value for variable series_id" in message:
            raise InvalidSeriesError("FRED rejected the series ID.")
        if status in (400, 404) and "does not exist" in message and "series" in message:
            if "realtime" in message or "real-time" in message:
                raise HistoricalArchiveUnavailable("FRED has no series archive for the requested real-time period.")
            raise InvalidSeriesError("FRED does not recognize the series ID.")
        if status != 200:
            raise ResponseError(f"FRED request failed (HTTP {status}).")
        if not isinstance(payload, dict):
            raise ResponseError("Unexpected FRED JSON response.")
        serialized = json.dumps(payload)
        if self._api_key in serialized or "api_key=" in serialized.lower():
            raise ResponseError("FRED returned credential material in the response.")
        result = payload, datetime.now(timezone.utc)
        self._cache[identity] = result
        return result

    def _pages(
        self, endpoint: str, field: str, *, maximum: int | None = None, **params: str | int,
    ) -> Iterator[tuple[list, datetime]]:
        offset = 0
        count = None
        limit = 1000 if maximum is None else min(maximum, 1000)
        while True:
            payload, retrieved_at = self._get_json(endpoint, limit=limit, offset=offset, **params)
            page, total = payload.get(field), payload.get("count")
            if (not isinstance(page, list) or type(total) is not int or payload.get("offset") != offset
                    or offset + len(page) > total or (count is not None and total != count)):
                raise ResponseError("Unexpected paginated FRED response.")
            count = total
            target = count if maximum is None else min(count, maximum)
            remaining = target - offset
            if remaining and not page:
                raise ResponseError("Incomplete paginated FRED response.")
            yield page[:remaining], retrieved_at
            offset += len(page)
            if offset >= target:
                return

    def search_series(self, query: str, limit: int = 10) -> tuple[SeriesMetadata, ...]:
        """Return up to 1,000 series in FRED search rank order."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("Provide nonempty search text.")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("The search limit must be an integer between 1 and 1000.")
        return tuple(
            _metadata(row, Retrieval(SEARCH, QueryMode.SEARCH, retrieved_at))
            for rows, retrieved_at in self._pages(SEARCH, "seriess", maximum=limit, search_text=query.strip())
            for row in rows
        )

    def search_series_page(self, query: str, limit: int = 10, offset: int = 0) -> tuple[tuple[SeriesMetadata, ...], int]:
        """Return a bounded FRED-ranked page and its server-reported total."""
        if not isinstance(query, str) or not query.strip() or type(limit) is not int or not 1 <= limit <= 25 or (
                type(offset) is not int or offset < 0):
            raise ValueError("Invalid FRED search page.")
        payload, retrieved_at = self._get_json(SEARCH, limit=limit, offset=offset, search_text=query.strip())
        rows, total = payload.get("seriess"), payload.get("count")
        if (not isinstance(rows, list) or type(total) is not int or total < 0 or payload.get("offset") != offset
                or len(rows) > limit or rows and offset + len(rows) > total):
            raise ResponseError("Unexpected FRED search page.")
        return tuple(_metadata(row, Retrieval(SEARCH, QueryMode.SEARCH, retrieved_at)) for row in rows), total

    def get_series_metadata(self, series_id: str) -> SeriesMetadata:
        """Return the current native series metadata."""
        return self._series_metadata(_series_id(series_id))

    def _series_metadata(self, series_id: str, as_of: date | None = None) -> SeriesMetadata:
        params = {"realtime_start": as_of.isoformat(), "realtime_end": as_of.isoformat()} if as_of else {}
        payload, retrieved_at = self._get_json(SERIES, series_id=series_id, **params)
        rows = payload.get("seriess")
        if not isinstance(rows, list) or len(rows) != 1:
            raise ResponseError("Unexpected FRED series metadata response.")
        metadata = _metadata(rows[0], Retrieval(SERIES, QueryMode.METADATA, retrieved_at, as_of))
        if metadata.series_id != series_id:
            raise ResponseError("FRED metadata returned a different series ID.")
        return metadata

    def get_latest_observations(self, series_id: str, start_date: DateInput, end_date: DateInput) -> ObservationBatch:
        """Retrieve the latest values in an inclusive observation range."""
        return self._observations(series_id, start_date, end_date, QueryMode.LATEST)

    def get_as_of_observations(
        self, series_id: str, start_date: DateInput, end_date: DateInput, as_of_date: DateInput,
    ) -> ObservationBatch:
        """Retrieve observations and series metadata as of one archive date."""
        return self._observations(series_id, start_date, end_date, QueryMode.AS_OF, _date(as_of_date))

    def get_vintage_dates(self, series_id: str) -> VintageDates:
        """Retrieve recorded change dates for the series as a whole."""
        series_id = _series_id(series_id)
        dates = []
        retrieved_at = None
        for page, timestamp in self._pages(VINTAGES, "vintage_dates", series_id=series_id, sort_order="asc"):
            retrieved_at = retrieved_at or timestamp
            try:
                dates.extend(_date(day) for day in page)
            except ValueError:
                raise ResponseError("Unexpected FRED vintage date.") from None
        if dates != sorted(set(dates)):
            raise ResponseError("Unordered or duplicate FRED vintage dates.")
        return VintageDates(series_id, tuple(dates), Retrieval(VINTAGES, QueryMode.VINTAGE_DATES, retrieved_at))

    def get_initial_releases(self, series_id: str, start_date: DateInput, end_date: DateInput) -> ObservationBatch:
        """Retrieve ALFRED's first recorded version of each observation."""
        return self._observations(series_id, start_date, end_date, QueryMode.INITIAL_RELEASE)

    def get_revision_history(self, series_id: str, observation_date: DateInput) -> ObservationBatch:
        """Retrieve actual recorded values and validity intervals for one observation."""
        return self._observations(series_id, observation_date, observation_date, QueryMode.REVISION_HISTORY)

    def _observations(
        self, series_id: str, start_date: DateInput, end_date: DateInput, mode: QueryMode, as_of: date | None = None,
    ) -> ObservationBatch:
        series_id, start, end = _series_id(series_id), _date(start_date), _date(end_date)
        if start > end:
            raise ValueError("The observation start date must not follow the end date.")
        params = {"observation_start": start.isoformat(), "observation_end": end.isoformat(), "output_type": 1}
        if as_of is not None:
            params.update(realtime_start=as_of.isoformat(), realtime_end=as_of.isoformat())
        if mode in (QueryMode.INITIAL_RELEASE, QueryMode.REVISION_HISTORY):
            params.update(FULL_ARCHIVE)
        if mode == QueryMode.INITIAL_RELEASE:
            params["output_type"] = 4

        observations = []
        retrieved_at = None
        for page, timestamp in self._pages(OBSERVATIONS, "observations", series_id=series_id, **params):
            retrieved_at = retrieved_at or timestamp
            for row in page:
                try:
                    day = _date(row["date"])
                    first, last = _date(row["realtime_start"]), _date(row["realtime_end"])
                    raw = row["value"]
                    if raw is not None and not isinstance(raw, str):
                        raise ValueError
                    value = None if raw in (None, "", ".") else Decimal(raw)
                    if (not start <= day <= end or first > last
                            or (as_of is not None and not first <= as_of <= last)
                            or (value is not None and not value.is_finite())):
                        raise ValueError
                except (KeyError, TypeError, ValueError, InvalidOperation):
                    raise ResponseError("Unexpected FRED observation date or value.") from None
                initial_date = first if mode == QueryMode.INITIAL_RELEASE and value is not None else None
                observations.append(Observation(day, value, first, last, initial_date))

        observations.sort(key=lambda row: (row.observation_date, row.realtime_start))
        for previous, current in zip(observations, observations[1:]):
            if previous.observation_date == current.observation_date and (
                mode != QueryMode.REVISION_HISTORY or previous.realtime_end >= current.realtime_start
            ):
                raise ResponseError("Conflicting FRED versions for the same observation.")
        if as_of is not None and not observations:
            vintage_dates = self.get_vintage_dates(series_id).dates
            if vintage_dates and as_of < vintage_dates[0]:
                raise HistoricalArchiveUnavailable("The cutoff precedes the first recorded series vintage.")
        metadata = self._series_metadata(series_id, as_of)
        retrieval = Retrieval(OBSERVATIONS, mode, retrieved_at, as_of)
        return ObservationBatch(metadata, start, end, tuple(observations), retrieval)
