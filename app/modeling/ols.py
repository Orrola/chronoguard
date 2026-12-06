"""Ordinary least squares with explicit numerical diagnostics."""

from math import isfinite

import numpy as np

from app.modeling.schemas import OLSFit


CONDITION_LIMIT = float(1 / np.sqrt(np.finfo(np.float64).eps))


def fit_ols(features, labels) -> OLSFit:
    """Fit OLS with an intercept using the fold's native feature scales."""
    x, y = np.asarray(features, dtype=float), np.asarray(labels, dtype=float)
    if x.ndim != 2 or not len(x) or y.shape != (len(x),) or not (np.isfinite(x).all() and np.isfinite(y).all()):
        raise ValueError("OLS requires a finite, nonempty feature matrix and a matching label vector.")
    design = np.column_stack((np.ones(len(x)), x))
    columns = design.shape[1]
    try:
        coefficients, _, rank, singular_values = np.linalg.lstsq(design, y, rcond=None)
    except np.linalg.LinAlgError:
        return OLSFit(None, 0, columns, None, "Least-squares solver did not converge.")
    rank = int(rank)
    smallest = float(singular_values[-1])
    condition = float(singular_values[0]) / smallest if smallest else None
    condition = condition if condition is not None and isfinite(condition) else None
    if rank < columns:
        return OLSFit(None, rank, columns, condition, "Rank-deficient design matrix.")
    if condition is None or condition > CONDITION_LIMIT or not np.isfinite(coefficients).all():
        return OLSFit(None, rank, columns, condition, "Numerically unstable least-squares solution.")
    return OLSFit(tuple(map(float, coefficients)), rank, columns, condition)


def predict_ols(fit: OLSFit, features: tuple[float, ...]) -> float:
    if fit.coefficients is None or len(features) != fit.columns - 1:
        raise ValueError("Prediction requires a valid OLS fit and matching features.")
    value = float(np.dot(fit.coefficients, (1.0, *features)))
    if not isfinite(value):
        raise ValueError("OLS returned a nonfinite prediction.")
    return value
