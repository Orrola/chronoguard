"""Check native-frequency FRED coverage and sample ALFRED vintages for ChronoGuard."""

import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from functools import partial
import logging
from pathlib import Path
import re
from time import sleep
from typing import NamedTuple

import requests
from dotenv import dotenv_values


BASE_URL = "https://api.stlouisfed.org/fred/series"
ROOT = Path(__file__).resolve().parents[1]
SERIES = {
    "A191RL1Q225SBEA": ("Feature", 3),
    "CPIAUCSL": ("Feature", 1),
    "UNRATE": ("Feature", 1),
    "FEDFUNDS": ("Feature", 1),
    "GS10": ("Target", 1),
}
LATEST_START = date(1990, 1, 1)
LATEST_END = date(2025, 12, 31)
AS_OF_DATES = tuple(date(year, 6, 30) for year in (2000, 2005, 2010, 2015, 2020, 2025))
METADATA_FIELDS = (
    "title", "frequency", "units", "seasonal_adjustment", "observation_start", "observation_end",
)


class FredError(Exception):
    """A sanitized FRED failure that can be written to a diagnostic."""


class Observation(NamedTuple):
    value: Decimal | None
    realtime_start: date


def retry_delay(header, attempt):
    if header is None:
        return 2 ** attempt
    try:
        return max(0, int(header))
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(header)
            return max(0, (retry_at - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 2 ** attempt


def get_json(session, api_key, endpoint, series_id, **params):
    query = {"api_key": api_key, "file_type": "json", "series_id": series_id, **params}
    for attempt in range(3):
        try:
            response = session.get(BASE_URL + endpoint, params=query, timeout=15, allow_redirects=False)
        except requests.Timeout:
            raise FredError("Request timed out") from None
        except requests.RequestException:
            raise FredError("Network request failed") from None

        if response.status_code != 429 or attempt == 2:
            break
        delay = retry_delay(response.headers.get("Retry-After"), attempt)
        if delay > 30:
            raise FredError("HTTP 429 (Retry-After exceeds 30 seconds)")
        print(f"FRED returned HTTP 429 for {series_id}. Retrying in {delay:g}s.", flush=True)
        sleep(delay)

    try:
        payload = response.json()
    except ValueError:
        payload = None
    if response.status_code != 200:
        message = payload.get("error_message", "") if isinstance(payload, dict) else ""
        message = message.lower() if isinstance(message, str) else ""
        if response.status_code == 401 or (response.status_code == 400 and "api_key" in message):
            raise FredError(f"API key rejected (HTTP {response.status_code})")
        if response.status_code == 400 and "does not exist" in message and "realtime" in message:
            raise FredError("Series unavailable for real-time period (HTTP 400)")
        raise FredError(f"HTTP {response.status_code}")
    if not isinstance(payload, dict):
        raise FredError("Unexpected JSON response")
    return payload


def get_pages(fetch, endpoint, series_id, field, **params):
    rows = []
    while True:
        payload = fetch(endpoint, series_id, limit=1000, offset=len(rows), **params)
        page = payload.get(field)
        count = payload.get("count")
        if (
            not isinstance(page, list) or type(count) is not int
            or payload.get("offset") != len(rows) or len(rows) + len(page) > count
        ):
            raise FredError("Unexpected paginated response")
        rows.extend(page)
        if len(rows) == count:
            return rows
        if not page:
            raise FredError("Incomplete paginated response")


def get_observations(fetch, series_id, start, end, **params):
    rows = get_pages(
        fetch, "/observations", series_id, "observations",
        observation_start=start.isoformat(), observation_end=end.isoformat(), **params,
    )
    observations = {}
    try:
        for row in rows:
            day = date.fromisoformat(row["date"])
            realtime_start = date.fromisoformat(row["realtime_start"])
            raw_value = row["value"]
            value = None if raw_value in (None, "", ".") else Decimal(raw_value)
            if not start <= day <= end or day in observations or (value is not None and not value.is_finite()):
                raise ValueError
            observations[day] = Observation(value, realtime_start)
    except (KeyError, TypeError, ValueError, InvalidOperation):
        raise FredError("Unexpected observation date or value") from None
    return observations


def period_dates(start, end, months):
    first_month = start.year * 12 + start.month - 1
    last_month = end.year * 12 + end.month - 1
    return [date(month // 12, month % 12 + 1, 1) for month in range(first_month, last_month + 1, months)]


def trailing_year_start(as_of):
    return as_of.replace(year=as_of.year - 1) + timedelta(days=1)


def latest_coverage(series_id, observations, months, error):
    expected = period_dates(LATEST_START, LATEST_END, months)
    valid_dates = sorted(day for day, observation in observations.items() if observation.value is not None)
    first = valid_dates[0] if valid_dates else None
    last = valid_dates[-1] if valid_dates else None
    missing = sorted(day for day, observation in observations.items() if observation.value is None)
    absent = sorted(set(expected) - observations.keys())
    return {
        "series_id": series_id, "window_start": LATEST_START, "window_end": LATEST_END,
        "first_valid_date": first, "first_valid_value": observations[first].value if first else None,
        "last_valid_date": last, "last_valid_value": observations[last].value if last else None,
        "expected_periods": len(expected), "total_observations": None if error else len(observations),
        "valid_observations": None if error else len(valid_dates),
        "missing_values": None if error else len(missing),
        "missing_value_dates": ", ".join(map(str, missing)),
        "absent_periods": None if error else len(absent),
        "absent_period_dates": ", ".join(map(str, absent)) if not error else None,
        "coverage_limitations": error or (
            f"{len(missing)} missing values, {len(absent)} absent periods"
            if missing or absent else "None in latest window"
        ),
    }


def period_status(day, observations, initial, as_of):
    if day in observations:
        return "Available" if observations[day].value is not None else "Missing value"
    first = initial.get(day)
    if first and first.value is not None:
        if first.realtime_start > as_of:
            return "First recorded release after cutoff"
        return "Absent despite initial release by cutoff"
    return "Absent, publication timing unknown"


def snapshot_check(series_id, months, as_of, observations, initial, earliest, error):
    start = trailing_year_start(as_of)
    expected = period_dates(start, as_of, months)
    current, previous = expected[-1], expected[-2]
    before_archive = earliest is not None and as_of < earliest
    valid_dates = sorted(day for day, observation in observations.items() if observation.value is not None)
    retrieved = error is None
    unavailable_response = retrieved or error.startswith("Series unavailable")
    if before_archive and not observations and unavailable_response:
        archive = "Unavailable before first recorded vintage"
    elif earliest is None:
        archive = "Vintage boundary unknown"
    elif before_archive:
        archive = "Cutoff predates vintage index"
    else:
        archive = "Cutoff within recorded archive span"

    assessed = retrieved and archive != "Unavailable before first recorded vintage"
    statuses = [period_status(day, observations, initial, as_of) for day in expected] if assessed else []
    limitations = [f"{statuses.count(status)} {status.lower()}" for status in dict.fromkeys(statuses)
                   if status != "Available"]
    if error:
        limitations.append(error)
    if not assessed or before_archive or earliest is None:
        limitations.append(archive)
    if assessed:
        current_status, previous_status = statuses[-1], statuses[-2]
    else:
        current_status = previous_status = "Not assessable"

    return {
        "series_id": series_id, "as_of_date": as_of, "window_start": start, "window_end": as_of,
        "snapshot_retrieved": retrieved, "archive_status": archive,
        "expected_periods": len(expected), "valid_observations": len(valid_dates) if retrieved else None,
        "most_recent_valid_date": valid_dates[-1] if valid_dates else None,
        "expected_recent_observation_date": current,
        "expected_recent_observation_missing": current_status != "Available" if assessed else None,
        "expected_recent_observation_status": current_status,
        "current_period_first_recorded_release": initial[current].realtime_start if current in initial else None,
        "previous_period_date": previous, "previous_period_status": previous_status,
        "previous_period_first_recorded_release": initial[previous].realtime_start if previous in initial else None,
        "missing_values": sum(item.value is None for item in observations.values()) if retrieved else None,
        "coverage_limitations": "; ".join(limitations) if limitations else "None in sampled window",
    }


def revision_summary(series_id, units, as_of, changes, complete):
    matched = len(changes)
    changed = sum(change != 0 for change in changes)
    return {
        "series_id": series_id, "as_of_date": as_of, "units": units,
        "matched_observations": matched if complete else None,
        "changed_observations": changed if complete else None,
        "percent_changed": round(Decimal(changed) * 100 / matched, 6) if matched else None,
        "mean_absolute_revision": round(sum(changes) / matched, 6) if matched else None,
        "max_absolute_revision": max(changes) if matched else None,
        "status": "Compared" if matched else "No comparable values" if complete else "Comparison unavailable",
    }


def print_table(title, rows, columns):
    print(f"\n{title}")
    rendered = [[heading for _, heading in columns]]
    rendered.extend([str(row[key]) if row[key] is not None else "—" for key, _ in columns] for row in rows)
    widths = [max(map(len, column)) for column in zip(*rendered)]
    for row in rendered:
        print("  ".join(value.ljust(width) for value, width in zip(row, widths)).rstrip())


def assess_periods(latest, coverage, vintage, snapshots):
    rows = []
    latest_errors = [row["series_id"] for row in coverage if row["total_observations"] is None]
    for year in (1990, 2000, 2010, 2015):
        start = date(year, 1, 1)
        gaps = [series_id for series_id, (_, months) in SERIES.items()
                if series_id not in latest_errors and any(
                    day not in latest[series_id] or latest[series_id][day].value is None
                    for day in period_dates(start, LATEST_END, months)
                )]
        archive_limits = [row["series_id"] for row in vintage
                          if row["earliest_vintage"] is None or row["earliest_vintage"] > start]
        sampled = [as_of for as_of in AS_OF_DATES if as_of >= start]
        available = sum(all(
            (row["valid_observations"] or 0) > 0 for row in snapshots if row["as_of_date"] == as_of
        ) for as_of in sampled)
        candidate = not latest_errors and not archive_limits and available == len(sampled)
        assessment = "Limits to resolve"
        if candidate:
            assessment = "Candidate with latest-data gaps" if gaps else "Preliminary candidate"
        rows.append({"period": f"{year}–2025", "latest_gaps": ", ".join(gaps) or "None",
                     "archive_limits": ", ".join(archive_limits) or "None",
                     "all_series": f"{available}/{len(sampled)}", "assessment": assessment,
                     "candidate": candidate})
    print_table("Candidate periods", rows, (
        ("period", "Period"), ("latest_gaps", "Latest-data gaps"),
        ("archive_limits", "Archive starts after period start or unknown"),
        ("all_series", "Sample dates with valid values for all series"), ("assessment", "Assessment"),
    ))
    if latest_errors:
        print(f"Latest coverage unverified for {', '.join(latest_errors)}.")
    candidate = next((row["period"] for row in rows if row["candidate"]), None)
    if candidate:
        print(f"\nPreliminary candidate: {candidate}. Verify every quarterly cutoff and decide how to handle any gaps.")
    else:
        print("\nNo candidate passed the preliminary latest-data and sampled archive checks.")


def main():
    api_key = (dotenv_values(ROOT / ".env", interpolate=False).get("FRED_API_KEY") or "").strip()
    if not re.fullmatch(r"[a-z0-9]{32}", api_key):
        print("Missing or invalid FRED_API_KEY in .env.")
        return 1
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    metadata, latest_coverage_rows, vintage, snapshots, revisions = [], [], [], [], []
    latest = {}
    errors = []
    with requests.Session() as session:
        fetch = partial(get_json, session, api_key)
        for series_id, (role, months) in SERIES.items():
            print(f"Checking {series_id}...", flush=True)
            meta = {}
            meta_status = "OK"
            try:
                rows = fetch("", series_id).get("seriess")
                if (not isinstance(rows, list) or len(rows) != 1
                        or not isinstance(rows[0], dict) or rows[0].get("id") != series_id):
                    raise FredError("Unexpected series metadata")
                fields = {field: rows[0].get(field) for field in METADATA_FIELDS}
                if not all(isinstance(value, str) for value in fields.values()):
                    raise FredError("Missing series metadata fields")
                meta = {field: value.replace(api_key, "[REDACTED]") for field, value in fields.items()}
            except FredError as error:
                meta_status = str(error)
                errors.append((series_id, "metadata", meta_status))
            metadata.append({"series_id": series_id, "role": role,
                             **{field: meta.get(field) for field in METADATA_FIELDS}, "status": meta_status})

            dates = []
            vintage_status = "OK"
            try:
                rows = get_pages(fetch, "/vintagedates", series_id, "vintage_dates", sort_order="asc")
                dates = sorted(date.fromisoformat(day) for day in rows)
                if len(dates) != len(set(dates)):
                    raise ValueError
                if not dates:
                    vintage_status = "No vintage dates returned"
            except (FredError, TypeError, ValueError) as error:
                dates = []
                vintage_status = str(error) if isinstance(error, FredError) else "Unexpected vintage date"
                errors.append((series_id, "vintage index", vintage_status))
            earliest = dates[0] if dates else None
            vintage.append({"series_id": series_id, "earliest_vintage": earliest,
                            "latest_vintage": dates[-1] if dates else None,
                            "vintage_count": len(dates) if vintage_status in ("OK", "No vintage dates returned") else None,
                            "status": vintage_status})

            latest_error = None
            try:
                latest[series_id] = get_observations(fetch, series_id, LATEST_START, LATEST_END)
            except FredError as error:
                latest[series_id] = {}
                latest_error = str(error)
                errors.append((series_id, "latest observations", latest_error))
            latest_coverage_rows.append(latest_coverage(series_id, latest[series_id], months, latest_error))

            try:
                initial = get_observations(
                    fetch, series_id, trailing_year_start(AS_OF_DATES[0]), AS_OF_DATES[-1],
                    realtime_start="1776-07-04", realtime_end="9999-12-31", output_type=4,
                )
            except FredError as error:
                initial = {}
                errors.append((series_id, "initial-release records", str(error)))

            all_changes = []
            available_comparisons = 0
            for as_of in AS_OF_DATES:
                snapshot_error = None
                try:
                    historical = get_observations(
                        fetch, series_id, trailing_year_start(as_of), as_of,
                        realtime_start=as_of.isoformat(), realtime_end=as_of.isoformat(),
                    )
                except FredError as error:
                    historical = {}
                    snapshot_error = str(error)
                check = snapshot_check(series_id, months, as_of, historical, initial, earliest, snapshot_error)
                snapshots.append(check)
                if snapshot_error and check["archive_status"] != "Unavailable before first recorded vintage":
                    errors.append((series_id, f"snapshot {as_of}", snapshot_error))

                comparable = snapshot_error is None and latest_error is None
                available_comparisons += comparable
                changes = [abs(historical[day].value - latest[series_id][day].value)
                           for day in historical.keys() & latest[series_id].keys()
                           if historical[day].value is not None and latest[series_id][day].value is not None]
                all_changes.extend(changes)
                revisions.append(revision_summary(series_id, meta.get("units"), as_of, changes, comparable))
            summary = revision_summary(series_id, meta.get("units"), "All sampled dates", all_changes,
                                       available_comparisons > 0)
            summary["status"] += f" ({available_comparisons}/{len(AS_OF_DATES)} snapshots queryable with latest data)"
            revisions.append(summary)

    reports = {
        "series_metadata": metadata, "latest_coverage": latest_coverage_rows,
        "vintage_coverage": vintage, "historical_snapshot_checks": snapshots, "revision_summary": revisions,
    }
    output_dir = ROOT / "data" / "diagnostics"
    output_dir.mkdir(parents=True, exist_ok=True)
    for name, rows in reports.items():
        with (output_dir / f"{name}.csv").open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)

    print_table("Series metadata", metadata, (
        ("series_id", "Series"), ("role", "Role"), ("title", "Official title"),
        ("frequency", "Frequency"), ("units", "Units"), ("seasonal_adjustment", "Seasonal adjustment"),
        ("observation_start", "Series start"), ("observation_end", "Series end"), ("status", "Status"),
    ))
    print_table("Latest observations, 1990–2025", latest_coverage_rows, (
        ("series_id", "Series"), ("first_valid_date", "First valid"), ("first_valid_value", "Value"),
        ("last_valid_date", "Last valid"), ("last_valid_value", "Value"), ("total_observations", "Rows"),
        ("missing_values", "Missing"), ("missing_value_dates", "Missing dates"),
        ("absent_periods", "Absent"), ("coverage_limitations", "Limitations"),
    ))
    print_table("Recorded series-level vintage dates", vintage, (
        ("series_id", "Series"), ("earliest_vintage", "Earliest"), ("latest_vintage", "Latest"),
        ("vintage_count", "Count"), ("status", "Status"),
    ))
    print_table("Historical snapshots, trailing 12 months including the current period", snapshots, (
        ("series_id", "Series"), ("as_of_date", "As of"), ("snapshot_retrieved", "Retrieved"),
        ("valid_observations", "Valid"), ("most_recent_valid_date", "Most recent"),
        ("expected_recent_observation_status", "Current period"), ("previous_period_status", "Previous period"),
        ("coverage_limitations", "Limitations"),
    ))
    print_table("Sampled revisions versus latest, in original series units",
                [row for row in revisions if row["as_of_date"] == "All sampled dates"], (
                    ("series_id", "Series"), ("matched_observations", "Matched"),
                    ("changed_observations", "Changed"), ("percent_changed", "% changed"),
                    ("mean_absolute_revision", "Mean abs."), ("max_absolute_revision", "Max abs."),
                ))
    assess_periods(latest, latest_coverage_rows, vintage, snapshots)
    for series_id, request, error in errors:
        print(f"Request issue for {series_id} ({request}) — {error}")
    print("\nWrote five CSVs to data/diagnostics/.")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
