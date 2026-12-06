"""Verified indicator catalog, FRED search, and observation coverage services."""

from dataclasses import asdict
from datetime import date
import re

from app.data.fred_client import FredError, HistoricalArchiveUnavailable, InvalidSeriesError
from app.data.forecast_schedule import period_label


CURATED = {
    "A191RL1Q225SBEA": ("Economic Output", "Real GDP growth", "United States"),
    "CPIAUCSL": ("Inflation and Prices", "Consumer price index level", "United States"),
    "UNRATE": ("Labor Market", "Unemployment rate", "United States"),
    "FEDFUNDS": ("Monetary Policy and Interest Rates", "Nominal effective federal funds rate", "United States"),
    "GS10": ("Monetary Policy and Interest Rates", "Nominal 10-year Treasury yield", "United States"),
    "SP500": ("Financial Markets", "Equity price index", "United States"),
    "HOUST": ("Housing", "Housing starts", "United States"),
    "M2SL": ("Money and Credit", "M2 money stock", "United States"),
    "DEXUSEU": ("International Economics", "U.S. dollar/euro exchange rate", "United States and euro area"),
}


def measurement_matches(metadata, measurement):
    if measurement is None or measurement == "native":
        return True
    title, units = metadata.title.lower(), metadata.units.lower()
    gdp = "gross domestic product" in title
    rate = "percent" in units or "rate" in units
    checks = {
        "nominal_gdp": gdp and "real" not in title and "dollar" in units and not rate,
        "real_gdp": gdp and "real" in title and not rate,
        "real_gdp_growth": gdp and "real" in title and "percent change" in units,
        "cpi_index": "consumer price index" in title and "index" in units,
        "inflation_rate": rate and ("inflation" in title or "consumer price index" in title) and "expectation" not in title,
        "nominal_interest_rate": rate and ("rate" in title or "yield" in title) and "inflation-indexed" not in title
                                 and re.search(r"\breal\b", title) is None,
        "real_interest_rate": rate and ("rate" in title or "yield" in title) and
                              ("inflation-indexed" in title or re.search(r"\breal\b", title) is not None),
    }
    return checks.get(measurement, False)


def _record(metadata):
    values = CURATED.get(metadata.series_id)
    return {**asdict(metadata), "category": values[0] if values else "Other FRED indicators",
            "economic_concept": values[1] if values else metadata.title,
            "geography": values[2] if values else None, "vintage_coverage": None}


def resolve_indicator(client, series_id, *, measurement=None, frequency=None, geography=None, seasonal_adjustment=None):
    if not isinstance(series_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", series_id):
        return {"status": "unsupported_indicator"}
    try:
        metadata = client.get_series_metadata(series_id)
    except InvalidSeriesError:
        return {"status": "unsupported_indicator", "series_id": series_id}
    except FredError:
        return {"status": "api_failure", "series_id": series_id}
    record = _record(metadata)
    mismatch = (not measurement_matches(metadata, measurement)
                or frequency is not None and frequency.casefold() != metadata.frequency.casefold()
                or seasonal_adjustment is not None and seasonal_adjustment.casefold() != metadata.seasonal_adjustment.casefold()
                or geography is not None and geography.casefold() not in ((record["geography"] or "").casefold(),)
                and geography.casefold() not in metadata.title.casefold())
    return {"status": "measurement_mismatch" if mismatch else "verified", "indicator": record}


def list_indicator_catalog(client):
    """Return actual verified metadata for the curated identifiers."""
    resolutions = [resolve_indicator(client, key) for key in CURATED]
    return {"indicators": [row["indicator"] for row in resolutions if row["status"] == "verified"],
            "issues": [row for row in resolutions if row["status"] != "verified"]}


def _vintage(client, series_id):
    try:
        batch = client.get_vintage_dates(series_id)
        days = batch.dates
    except HistoricalArchiveUnavailable:
        return {"status": "archive_unavailable"}
    except FredError:
        return {"status": "api_failure"}
    return {"status": "verified" if days else "archive_unavailable", "first": days[0] if days else None,
            "last": days[-1] if days else None, "count": len(days), "retrieval": asdict(batch.retrieval),
            "meaning": "Recorded series vintage bounds; availability of an individual observation must be checked separately."}


def search_indicators(client, query, *, limit=10, offset=0, include_vintages=False, explicit=False):
    if not isinstance(query, str) or not query.strip() or type(limit) is not int or not 1 <= limit <= 25 or (
            type(offset) is not int or not 0 <= offset <= 1000) or include_vintages and limit > 5:
        raise ValueError("Invalid search query or bounded page.")
    if explicit:
        resolved = resolve_indicator(client, query.strip())
        records = [resolved["indicator"]] if resolved["status"] == "verified" and offset == 0 else []
        total = int(resolved["status"] == "verified")
        status = resolved["status"]
    else:
        try:
            likely_id = bool(offset == 0 and re.fullmatch(r"[A-Z0-9][A-Z0-9_.-]{1,39}", query.strip()))
            resolved = resolve_indicator(client, query.strip()) if likely_id else {}
            if resolved.get("status") == "verified":
                records, total = [resolved["indicator"]], 1
            else:
                page, total = client.search_series_page(query.strip(), limit, offset)
                records = [_record(row) for row in page]
        except FredError:
            return {"status": "api_failure", "indicators": [], "total": None, "next_offset": None}
        status = "verified" if total else "unsupported_indicator"
    if include_vintages:
        for record in records:
            record["vintage_coverage"] = _vintage(client, record["series_id"])
    next_offset = offset + len(records)
    return {"status": status, "indicators": records, "total": total,
            "next_offset": next_offset if records and next_offset <= 1000 and next_offset < total else None}


def get_indicator_coverage(client, series_id):
    resolved = resolve_indicator(client, series_id)
    if resolved["status"] != "verified":
        return resolved
    indicator = resolved["indicator"]
    return {**resolved, "observation_coverage": {"start": indicator["observation_start"], "end": indicator["observation_end"]},
            "vintage_coverage": _vintage(client, series_id), "historical_availability": "not_assessed"}


def list_observation_periods(client, series_id, start, end, *, limit=25, offset=0):
    """Page actual observations inside a bounded one-year query window."""
    if (type(start) is not date or type(end) is not date or not 0 <= (end - start).days < 366
            or type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0):
        raise ValueError("Use an ordered observation window of at most 366 days and a bounded page.")
    resolved = resolve_indicator(client, series_id)
    if resolved["status"] != "verified":
        return resolved
    indicator = resolved["indicator"]
    lower, upper = max(start, indicator["observation_start"]), min(end, indicator["observation_end"])
    if lower > upper:
        return {"status": "outside_observation_coverage", "periods": [], "next_offset": None}
    # FRED normalizes mid-period lower bounds for period-start series.
    frequency = indicator["frequency"].lower()
    lower_query = lower.replace(day=1) if frequency == "monthly" else lower
    if frequency == "quarterly":
        lower_query = lower.replace(month=((lower.month - 1) // 3) * 3 + 1, day=1)
    elif frequency == "annual":
        lower_query = lower.replace(month=1, day=1)
    try:
        batch = client.get_latest_observations(series_id, lower_query, upper)
    except FredError:
        return {"status": "api_failure", "periods": [], "next_offset": None}
    rows = [row for row in batch.observations if lower <= row.observation_date <= upper]
    return {"status": "verified", "frequency": batch.metadata.frequency, "units": batch.metadata.units,
            "total": len(rows), "retrieval": asdict(batch.retrieval),
            "next_offset": offset + limit if offset + limit < len(rows) else None,
            "periods": [{"label": period_label(row.observation_date, frequency), "observation_date": row.observation_date,
                         "status": "explicit_missing" if row.is_missing else "valid_value", "value": row.value}
                        for row in rows[offset:offset + limit]]}
