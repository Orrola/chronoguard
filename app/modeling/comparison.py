"""Metrics and paired performance differences on common evaluation rows."""

from itertools import combinations
from math import fsum, sqrt

from app.data.dataset_builder import VERSIONS
from app.modeling.schemas import BacktestResult, Comparison, Metrics, Prediction


METRIC_NAMES = ("rmse", "mae", "r_squared", "mean_signed_error")


def compute_metrics(dataset_version: str, predictions: tuple[Prediction, ...]) -> Metrics:
    count = len(predictions)
    if not count:
        return Metrics(dataset_version, 0, None, None, None, None)
    mean_actual = fsum(row.actual for row in predictions) / count
    sse = fsum(row.error ** 2 for row in predictions)
    sst = fsum((row.actual - mean_actual) ** 2 for row in predictions)
    return Metrics(dataset_version, count, sqrt(sse / count),
                   fsum(abs(row.error) for row in predictions) / count,
                   1 - sse / sst if sst else None, fsum(row.error for row in predictions) / count)


def evaluate_models(result: BacktestResult) -> tuple[Metrics, ...]:
    common = tuple(fold.cutoff for fold in result.folds if not fold.issue)
    metrics = []
    for version in VERSIONS:
        rows = tuple(row for row in result.predictions if row.dataset_version == version)
        if tuple(row.cutoff for row in rows) != common:
            raise ValueError("The models must have identical successful evaluation cutoffs.")
        metrics.append(compute_metrics(version, rows))
    return tuple(metrics)


def compare_models(metrics: tuple[Metrics, ...]) -> tuple[Comparison, ...]:
    """Use first minus second, with relative differences divided by abs(second)."""
    comparisons = []
    for first, second in combinations(metrics, 2):
        for name in METRIC_NAMES:
            a, b = getattr(first, name), getattr(second, name)
            difference = a - b if a is not None and b is not None else None
            comparisons.append(Comparison(first.dataset_version, second.dataset_version, name, a, b, difference,
                                          abs(difference) if difference is not None else None,
                                          100 * difference / abs(b) if difference is not None and b else None))
    return tuple(comparisons)
