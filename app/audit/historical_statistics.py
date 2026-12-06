"""Deterministic, per-feature historical schedule statistics."""

from collections import Counter
from decimal import Decimal
from math import ceil
from statistics import median


ASCERTAINABLE = ("available", "not_yet_available", "explicit_missing")


def _rate(numerator, denominator):
    return Decimal(numerator) / denominator if denominator else None


def availability_statistics(rows, requested):
    counts = Counter(row["availability"] for row in rows)
    lags = sorted(row["publication_lag_days"] for row in rows if row["publication_lag_days"] is not None)
    assessed = sum(counts[key] for key in ASCERTAINABLE)
    return {"requested": requested, "assessed": assessed, "available": counts["available"],
            "not_yet_available": counts["not_yet_available"], "explicit_missing": counts["explicit_missing"],
            "unknown_or_archive_unavailable": counts["unknown"] + counts["archive_unavailable"] + counts["outside_coverage"],
            "execution_failure": counts["api_failure"], "unexamined": requested - len(rows),
            "historical_availability_rate": _rate(counts["available"], assessed), "evidence_coverage_rate": _rate(assessed, requested),
            "availability_denominator": assessed, "coverage_denominator": requested,
            "lag_sample_size": len(lags), "lag_mean_days": _rate(sum(lags), len(lags)),
            "lag_median_days": median(lags) if lags else None, "lag_min_days": min(lags, default=None),
            "lag_max_days": max(lags, default=None), "lag_p95_days": lags[ceil(.95 * len(lags)) - 1] if lags else None,
            "lag_definition": "First recorded release minus reference period end; P95 uses nearest rank.",
            "limitation": "Historical availability does not guarantee future publication timing."}


def revision_statistics(rows, requested):
    differences = [row["signed_difference"] for row in rows if row["signed_difference"] is not None]
    absolute = list(map(abs, differences))
    n = len(differences)
    up, down = sum(delta > 0 for delta in differences), sum(delta < 0 for delta in differences)
    counts = Counter(row["availability"] for row in rows)
    ascertainable = sum(counts[key] for key in ASCERTAINABLE)
    successful = sum(row["as_of_lookup_status"] == "verified" for row in rows)
    units = tuple(sorted({row["units"] for row in rows if row["signed_difference"] is not None}))
    comparable_units = len(units) <= 1
    return {"requested": requested, "matched": n, "changed": up + down, "unchanged": n - up - down,
            "difference_rate": _rate(up + down, n), "upward_count": up, "downward_count": down,
            "upward_share": _rate(up, n), "downward_share": _rate(down, n), "directional_denominator": n,
            "mean_absolute_difference": sum(absolute) / n if n and comparable_units else None,
            "median_absolute_difference": median(absolute) if n and comparable_units else None,
            "maximum_absolute_difference": max(absolute) if n and comparable_units else None,
            "mean_signed_difference": sum(differences) / n if n and comparable_units else None,
            "magnitude_units": units[0] if n and comparable_units else None,
            "archive_coverage_rate": _rate(ascertainable, requested), "comparison_coverage_rate": _rate(n, requested),
            "successful_archive_queries": successful, "archive_query_coverage_rate": _rate(successful, requested),
            "ascertainable_observations": ascertainable, "unknown_availability": counts["unknown"],
            "archive_unavailable": counts["archive_unavailable"], "outside_coverage": counts["outside_coverage"],
            "archive_query_failures": counts["api_failure"],
            "unknown_or_unmatched": requested - n, "unexamined": requested - len(rows),
            "limitation": "Endpoint differences are not a count of revision events or a probability of leakage. Magnitudes are withheld when units differ."}
