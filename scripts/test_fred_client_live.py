"""Check the live FRED client with python -m scripts.test_fred_client_live."""

from datetime import date
from decimal import Decimal

from app.data.fred_client import FredClient, FredError, HistoricalArchiveUnavailable
from app.data.schemas import Availability


GDP = "A191RL1Q225SBEA"
GDP_DAY = date(2024, 1, 1)
SERIES = (GDP, "CPIAUCSL", "UNRATE", "FEDFUNDS", "GS10")
REFERENCES = {"2024-05-01": Decimal("1.6"), "2024-06-01": Decimal("1.3"), "2024-07-01": Decimal("1.4")}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise FredError(message)


def main() -> int:
    try:
        with FredClient() as client:
            matches = client.search_series("real GDP growth", limit=10)
            require(bool(matches), "The real GDP growth search returned no series.")
            print(f"Real GDP growth search returned {len(matches)} series.")

            for series in SERIES:
                metadata = client.get_series_metadata(series)
                last_date = GDP_DAY if series == GDP else date(2024, 2, 1)
                latest = client.get_latest_observations(series, GDP_DAY, last_date)
                expected_dates = (GDP_DAY,) if series == GDP else (GDP_DAY, last_date)
                require(tuple(row.observation_date for row in latest.observations) == expected_dates,
                        "Unexpected observation dates in the latest sample.")
                require(all(not row.is_missing for row in latest.observations), "A latest sample value is missing.")
                print(f"{series} | {metadata.title} | {metadata.frequency} | {metadata.units}")
                for row in latest.observations:
                    print(f"  Latest {row.observation_date} = {row.value}")

            for cutoff, expected in REFERENCES.items():
                snapshot = client.get_as_of_observations(GDP, GDP_DAY, GDP_DAY, cutoff)
                require(len(snapshot.observations) == 1, "Expected one historical GDP observation.")
                row = snapshot.observations[0]
                print(f"GDP as of {cutoff} = {row.value} | returned interval {row.realtime_start} to {row.realtime_end}")
                require(row.value == expected, "Historical GDP value differs from the regression reference.")

            history = client.get_revision_history(GDP, GDP_DAY)
            require(len(history.observations) > 1, "Expected multiple recorded versions of Q1 2024 GDP.")
            print(f"GDP revision history returned {len(history.observations)} recorded versions.")
            for row in history.observations:
                print(f"  {row.realtime_start} to {row.realtime_end} | {row.value}")
            for cutoff, expected in REFERENCES.items():
                day = date.fromisoformat(cutoff)
                covered = [row.value for row in history.observations if row.realtime_start <= day <= row.realtime_end]
                require(covered == [expected], "Revision history disagrees with a historical GDP snapshot.")

            initial = client.get_initial_releases(GDP, GDP_DAY, GDP_DAY)
            require(len(initial.observations) == 1, "Expected one first recorded GDP release.")
            first = initial.observations[0]
            require(first.first_recorded_release_date == history.observations[0].realtime_start
                    and first.value == history.observations[0].value,
                    "Initial-release data disagree with the first recorded revision.")
            print(f"GDP first recorded release: {first.first_recorded_release_date} = {first.value}")
            cutoff = first.first_recorded_release_date
            require(cutoff is not None, "Initial-release date was missing.")
            before_release = client.get_as_of_observations(GDP, GDP_DAY, GDP_DAY, date(2024, 3, 31))
            require(before_release.availability_on(GDP_DAY, initial_releases=initial) == Availability.NOT_YET_AVAILABLE,
                    "The archive evidence should place the initial release after this cutoff.")
            print("GDP at 2024-03-31: first recorded release follows the cutoff.")

            vintages = client.get_vintage_dates(GDP)
            require(bool(vintages.dates), "GDP series vintage index is empty.")
            try:
                client.get_as_of_observations(GDP, "2010-04-01", "2010-04-01", "2010-06-30")
            except HistoricalArchiveUnavailable:
                print(f"GDP at 2010-06-30: archive unavailable. First series vintage: {vintages.dates[0]}.")
            else:
                raise FredError("Expected an unavailable historical GDP archive for 2010-06-30.")
    except FredError as error:
        print(f"Live integration failed: {error}")
        return 1
    print("FRED live integration passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
