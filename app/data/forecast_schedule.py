"""Deterministic native-frequency schedule generation and query planning."""

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from zoneinfo import ZoneInfo
from datetime import datetime

from app.data.dataset_builder import quarter_end, quarter_start, shift_month


def historical_today():
    return datetime.now(ZoneInfo("America/New_York")).date()


@dataclass(frozen=True, slots=True)
class ForecastScheduleSpec:
    start_period: date
    end_period: date
    frequency: str
    offset_days: int = 0


@dataclass(frozen=True, slots=True)
class ScheduleRow:
    identity: str
    feature_index: int
    series_id: str
    observation_date: date
    observation_period: str
    reference_start: date
    reference_end: date
    forecast_cutoff: date
    mapping: str = "native_period_start"


@dataclass(frozen=True, slots=True)
class HistoricalBudget:
    maximum_http_requests: int = 120
    deadline_seconds: int = 125

    def __post_init__(self):
        if (type(self.maximum_http_requests) is not int or not 1 <= self.maximum_http_requests <= 500
                or type(self.deadline_seconds) is not int or not 1 <= self.deadline_seconds <= 300):
            raise ValueError("Invalid historical execution budget.")


def period_label(day, frequency):
    if frequency.lower() == "quarterly":
        return f"{day.year} Q{(day.month - 1) // 3 + 1}"
    if frequency.lower() == "monthly":
        return f"{calendar.month_name[day.month]} {day.year}"
    return day.isoformat()


def generate_forecast_schedule(spec, features, metadata=None, *, today=None):
    """Generate all feature-cutoff identities before any historical lookup."""
    if (spec.frequency not in {"monthly", "quarterly"} or type(spec.offset_days) is not int
            or not 0 <= spec.offset_days <= 60 or not 1 <= len(features) <= 5):
        raise ValueError("Use one to five features, monthly or quarterly frequency, and a 0–60 day offset.")
    start, end = spec.start_period, spec.end_period
    if (type(start) is not date or type(end) is not date or start > end or start.day != 1 or end.day != 1
            or spec.frequency == "quarterly" and (quarter_start(start) != start or quarter_start(end) != end)):
        raise ValueError("Schedule bounds must be ordered native period start dates.")
    step = 1 if spec.frequency == "monthly" else 3
    length = ((end.year - start.year) * 12 + end.month - start.month) // step + 1
    if length > 60:
        raise ValueError("A schedule may contain at most 60 cutoffs. Shorten the historical period.")
    rows = []
    for index, feature in enumerate(features):
        if not feature.series_id or feature.demo_version:
            raise ValueError("Historical schedules currently require native custom FRED series.")
        if metadata is not None and metadata[index].frequency.lower() != spec.frequency:
            raise ValueError("The forecast schedule must match each indicator's native frequency.")
        for offset in range(length):
            day = shift_month(start, offset * step)
            end_day = quarter_end(day) if step == 3 else day.replace(day=calendar.monthrange(day.year, day.month)[1])
            cutoff = end_day + timedelta(days=spec.offset_days)
            if cutoff > (today or historical_today()):
                raise ValueError("All forecast cutoffs must be historical dates.")
            rows.append(ScheduleRow(f"{index}:{day.isoformat()}", index, feature.series_id, day,
                                    period_label(day, spec.frequency), day, end_day, cutoff))
    return tuple(rows)


def estimate_investigation_size(schedule, dimensions, *, full=False, reported_features=(), revision_history_pairs=0, budget=None):
    features = {row.feature_index for row in schedule}
    roles = set(dimensions) & {"availability", "revision"}
    # A shared cutoff snapshot commonly takes two HTTP requests; reserve a third
    # for an empty snapshot's vintage probe. Full alternatives are conservatively reserved.
    expected = (len(features) + 3 * len(schedule) + 3 * len(features) * len(roles)
                + (3 * len(schedule) if full and "availability" in roles else 0)
                + 3 * len(set(reported_features)) + 2 * revision_history_pairs)
    limit = (budget or HistoricalBudget()).maximum_http_requests
    return {"cutoffs": len({row.forecast_cutoff for row in schedule}), "feature_cutoff_pairs": len(schedule),
            "estimated_http_requests": expected, "maximum_http_requests": limit, "accepted": expected <= limit}
