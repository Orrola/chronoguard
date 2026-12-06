"""Typed FRED records and their retrieval provenance."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum


class QueryMode(StrEnum):
    SEARCH = "search"
    METADATA = "metadata"
    LATEST = "latest"
    AS_OF = "as_of"
    VINTAGE_DATES = "vintage_dates"
    INITIAL_RELEASE = "initial_release"
    REVISION_HISTORY = "revision_history"


class Availability(StrEnum):
    AVAILABLE = "available"
    MISSING_VALUE = "missing_value"
    NOT_YET_AVAILABLE = "not_yet_available"
    UNKNOWN_PUBLICATION_TIMING = "unknown_publication_timing"


@dataclass(frozen=True, slots=True)
class Retrieval:
    source_endpoint: str
    query_mode: QueryMode
    retrieved_at: datetime
    requested_as_of: date | None = None


@dataclass(frozen=True, slots=True)
class SeriesMetadata:
    series_id: str
    title: str
    units: str
    frequency: str
    seasonal_adjustment: str
    observation_start: date
    observation_end: date
    realtime_start: date
    realtime_end: date
    retrieval: Retrieval


@dataclass(frozen=True, slots=True)
class Observation:
    observation_date: date
    value: Decimal | None
    realtime_start: date
    realtime_end: date
    first_recorded_release_date: date | None = None

    @property
    def is_missing(self) -> bool:
        return self.value is None


@dataclass(frozen=True, slots=True)
class ObservationBatch:
    metadata: SeriesMetadata
    observation_start: date
    observation_end: date
    observations: tuple[Observation, ...]
    retrieval: Retrieval

    @property
    def series_id(self) -> str:
        return self.metadata.series_id

    def availability_on(
        self, observation_date: date, *, initial_releases: "ObservationBatch | None" = None,
    ) -> Availability:
        """Describe a snapshot row using only the supplied archive evidence."""
        as_of = self.retrieval.requested_as_of
        if self.retrieval.query_mode != QueryMode.AS_OF or as_of is None:
            raise ValueError("Availability requires an as-of snapshot.")
        if not self.observation_start <= observation_date <= self.observation_end:
            raise ValueError("The observation date is outside the requested snapshot range.")
        for row in self.observations:
            if row.observation_date == observation_date:
                return Availability.MISSING_VALUE if row.is_missing else Availability.AVAILABLE
        if initial_releases is not None:
            if (initial_releases.series_id != self.series_id
                    or initial_releases.retrieval.query_mode != QueryMode.INITIAL_RELEASE):
                raise ValueError("Initial-release evidence must be from the same series.")
            for row in initial_releases.observations:
                if (row.observation_date == observation_date and row.first_recorded_release_date
                        and row.first_recorded_release_date > as_of):
                    return Availability.NOT_YET_AVAILABLE
        return Availability.UNKNOWN_PUBLICATION_TIMING


@dataclass(frozen=True, slots=True)
class VintageDates:
    """Series-level change dates, independent of any one observation."""

    series_id: str
    dates: tuple[date, ...]
    retrieval: Retrieval
