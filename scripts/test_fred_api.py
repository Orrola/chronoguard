"""Compare the latest FRED GDP growth observation with three historical vintages."""

from pathlib import Path
import re

import requests
from dotenv import dotenv_values


ENDPOINT = "https://api.stlouisfed.org/fred/series/observations"
SERIES_ID = "A191RL1Q225SBEA"
OBSERVATION_DATE = "2024-01-01"
AS_OF_DATES = (None, "2024-05-01", "2024-06-01", "2024-07-01")


def fetch_observation(api_key, as_of_date):
    params = {
        "api_key": api_key,
        "file_type": "json",
        "series_id": SERIES_ID,
        "observation_start": OBSERVATION_DATE,
        "observation_end": OBSERVATION_DATE,
    }
    if as_of_date is not None:
        params.update(realtime_start=as_of_date, realtime_end=as_of_date)

    try:
        response = requests.get(ENDPOINT, params=params, timeout=10, allow_redirects=False)
    except requests.Timeout:
        return None, "Request timed out"
    except requests.RequestException:
        return None, "Request failed"

    try:
        payload = response.json()
    except ValueError:
        payload = None

    if response.status_code != 200:
        message = payload.get("error_message") if isinstance(payload, dict) else None
        if response.status_code == 401 or (
            response.status_code == 400 and isinstance(message, str) and "api_key" in message
        ):
            return None, f"Invalid API key (HTTP {response.status_code})"
        return None, f"HTTP {response.status_code}"

    observations = payload.get("observations") if isinstance(payload, dict) else None
    if not isinstance(observations, list):
        return None, "Unexpected API response"
    if not observations:
        return None, "No observations"

    observation = observations[0]
    if (
        len(observations) != 1
        or not isinstance(observation, dict)
        or observation.get("date") != OBSERVATION_DATE
    ):
        return None, "Unexpected API response"

    value = observation.get("value")
    if value in (None, "", "."):
        return None, "Missing observation value"
    if (
        not isinstance(value, str)
        or api_key in value
        or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", value)
    ):
        return None, "Unexpected API response"
    return f"{value}%", "OK"


def main():
    env_file = Path(__file__).resolve().parents[1] / ".env"
    api_key = (dotenv_values(env_file, interpolate=False).get("FRED_API_KEY") or "").strip()
    blocked_status = None
    if not api_key:
        blocked_status = "Missing FRED_API_KEY in .env"
    elif not re.fullmatch(r"[a-z0-9]{32}", api_key):
        blocked_status = "Invalid API key format"

    row = "{:<17}  {:<16}  {:<15}  {:>8}  {}"
    print("Real GDP Growth, 2024 Q1")
    print(row.format("Series ID", "Observation date", "Requested as-of", "Value", "Request status"))
    successes = []
    for as_of_date in AS_OF_DATES:
        value, status = (
            (None, blocked_status) if blocked_status else fetch_observation(api_key, as_of_date)
        )
        print(row.format(SERIES_ID, OBSERVATION_DATE, as_of_date or "Latest", value or "—", status))
        successes.append(value is not None)

    latest_ok = successes[0]
    historical_count = sum(successes[1:])
    print()
    print(f"Latest-data retrieval {'succeeded' if latest_ok else 'did not succeed'}.")
    print(f"Historical-vintage retrieval succeeded for {historical_count} of {len(AS_OF_DATES) - 1} dates.")
    return 0 if all(successes) else 1


if __name__ == "__main__":
    raise SystemExit(main())
