"""Deterministic expanding-window remediation with fold-local evidence."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from math import isfinite, sqrt

import numpy as np

from app.data.dataset_builder import FEATURES, transform
from app.data.schemas import QueryMode
from app.modeling.backtest import select_training
from app.modeling.metric_engine import evaluate_predictions
from app.modeling.metric_registry import METRICS
from app.modeling.ols import fit_ols, predict_ols


NAMES = tuple(feature.name for feature in FEATURES)
C = "C_point_in_time_ols"
D1, D2, D3, D = "D1_ablation_selected", "D2_standard_ridge", "D3_risk_aware_ridge", "D_selected"
ABLATIONS = ("all", *(f"exclude_{name}" for name in NAMES))


@dataclass(frozen=True, slots=True)
class RidgeFit:
    centers: tuple
    scales: tuple
    standardized: tuple
    original: tuple
    constant_columns: tuple

    def predict(self, features):
        values = np.asarray(features, dtype=float)
        if values.shape != (len(self.centers),) or not np.isfinite(values).all():
            raise ValueError("Ridge prediction requires matching finite features.")
        return float(self.standardized[0] + np.dot((values - self.centers) / self.scales, self.standardized[1:]))


def fit_ridge(features, labels, regularization, weights=None):
    x, y = np.asarray(features, dtype=float), np.asarray(labels, dtype=float)
    if (x.ndim != 2 or not len(x) or y.shape != (len(x),) or not np.isfinite(x).all() or not np.isfinite(y).all()
            or not isfinite(regularization) or regularization < 0):
        raise ValueError("Ridge requires finite training arrays and nonnegative regularization.")
    weights = np.ones(x.shape[1]) if weights is None else np.asarray(weights, dtype=float)
    if weights.shape != (x.shape[1],) or not np.isfinite(weights).all() or np.any(weights < 0):
        raise ValueError("Ridge requires one finite nonnegative penalty per feature.")
    active = np.any(x != x[0], axis=0)
    centers, scales = x.mean(axis=0), x.std(axis=0)
    centers[~active] = x[0, ~active]
    scales[~active] = 1
    z = (x[:, active] - centers[active]) / scales[active]
    mean = float(y.mean())
    penalty = np.diag(np.sqrt(regularization) * np.sqrt(weights[active]))
    slopes, _, _, _ = np.linalg.lstsq(np.vstack((z, penalty)), np.r_[y - mean, np.zeros(active.sum())], rcond=None)
    standardized = np.zeros(x.shape[1])
    standardized[active] = slopes
    original = standardized / scales
    if not np.isfinite(np.r_[centers, scales, standardized, original]).all():
        raise ValueError("Nonfinite Ridge fit.")
    return RidgeFit(tuple(map(float, centers)), tuple(map(float, scales)), (mean, *map(float, standardized)),
                    (mean - float(np.dot(centers, original)), *map(float, original)), tuple(map(int, np.flatnonzero(~active))))


def revision_exposure(training, cutoff, snapshots, policy):
    summary, details = {}, []
    for index, feature in enumerate(FEATURES):
        read = snapshots[feature.series_id]
        batch = read.batch
        usable = (batch is not None and batch.series_id == feature.series_id and batch.retrieval.query_mode == QueryMode.AS_OF
                  and batch.retrieval.requested_as_of == cutoff)
        matched = changed = 0
        for decision in training:
            row = decision.row
            source = row.components[index]
            days = tuple(map(str, source["days"]))
            original_cutoff = str(row.cutoff)
            if (row.cutoff >= cutoff or str(source["vintage"]) != original_cutoff or source["series_id"] != feature.series_id
                    or len(source["validity"]) != len(days) or any(not str(lo) <= original_cutoff <= str(hi) for lo, hi in source["validity"])):
                raise ValueError("Revision exposure requires verified earlier point-in-time feature vintages.")
            observed = tuple(read.rows.get(date.fromisoformat(day)) for day in days) if usable else ()
            comparable = usable and all(item is not None and item.observation_date <= cutoff and
                                        item.realtime_start <= cutoff <= item.realtime_end for item in observed)
            value, _ = transform(observed, feature.transformation) if comparable else (None, "")
            original = Decimal(source["value"])
            differs = value != original if value is not None else None
            matched += value is not None
            changed += differs is True
            details.append({"feature": feature.name, "series_id": feature.series_id, "original_forecast_cutoff": row.cutoff,
                            "fit_cutoff": cutoff, "original_vintage": source["vintage"], "comparison_vintage": cutoff if usable else None,
                            "component_dates": days, "original_component_values": source["values"],
                            "original_intervals": source["validity"], "original_retrieved_at": source["retrieved_at"],
                            "comparison_retrieved_at": read.retrieved_at,
                            "comparison_component_values": [item.value if item else None for item in observed],
                            "comparison_intervals": [(item.realtime_start, item.realtime_end) if item else None for item in observed],
                            "original_value": original, "comparison_value": value, "changed": differs,
                            "status": "matched" if value is not None else read.issue or "No verified complete fitting-vintage comparison."})
        coverage = matched / len(training) if training else 0.0
        sufficient = matched >= policy["minimum_matches"] and coverage >= policy["minimum_coverage"]
        summary[feature.name] = {"feature": feature.name, "fit_cutoff": cutoff,
                                 "comparison_vintage": cutoff if usable else None,
                                 "matched": matched, "changed": changed, "requested": len(training), "coverage": coverage,
                                 "exposure": changed / matched if sufficient else None,
                                 "status": "verified" if sufficient else "insufficient_evidence_neutral_penalty"}
    return summary, details


def penalty_weights(exposures, alpha):
    if not isfinite(alpha) or alpha < 0:
        raise ValueError("Risk-aware Ridge requires nonnegative finite alpha.")
    rates = [exposures[name]["exposure"] for name in NAMES]
    if any(rate is not None and not 0 <= rate <= 1 for rate in rates):
        raise ValueError("Revision exposure must be a fraction.")
    return tuple(1.0 if rate is None else 1 + alpha * rate for rate in rates)


def _configurations(protocol):
    yield from ((D1, choice, 0.0, 0.0) for choice in protocol["ablation_order"])
    yield from ((D2, "all", strength, 0.0) for strength in protocol["ridge_lambdas"])
    yield from ((D3, "all", strength, alpha) for strength in protocol["ridge_lambdas"] for alpha in protocol["risk_alphas"])


def _fit_predict(config, training, row, exposures):
    family, subset, regularization, alpha = config
    active = [j for j, name in enumerate(NAMES) if subset != f"exclude_{name}"]
    x = [[decision.row.features[j] for j in active] for decision in training]
    y = [float(decision.value) for decision in training]
    vector = tuple(row.features[j] for j in active)
    if family in (C, D1):
        fit = fit_ols(x, y)
        if fit.issue:
            raise ValueError(fit.issue)
        forecast = predict_ols(fit, vector)
        x = np.asarray(x)
        center, scale = x.mean(axis=0), x.std(axis=0)
        intercept, *slopes = fit.coefficients
        original = fit.coefficients
        standardized = (intercept + float(np.dot(slopes, center)), *map(float, np.asarray(slopes) * scale))
        weights = (1.0,) * len(active)
        constant = ()
    else:
        weights = penalty_weights(exposures, alpha)
        fit = fit_ridge(x, y, regularization, weights)
        forecast = fit.predict(vector)
        original, standardized, constant = fit.original, fit.standardized, fit.constant_columns
        center, scale = fit.centers, fit.scales
    if not isfinite(forecast):
        raise ValueError("Nonfinite remediation prediction.")
    diagnostic = {"features": [NAMES[j] for j in active], "center": tuple(map(float, center)),
                  "scale": tuple(map(float, scale)), "standardized_coefficients": standardized,
                  "original_coefficients": original, "penalty_weights": weights, "constant_columns": constant}
    return forecast, diagnostic


def _first_minimum(ranked, tolerance):
    minimum = min(value for _, value in ranked)
    return next((key, value) for key, value in ranked if value <= minimum + tolerance)


def run_walk_forward(rows, targets, snapshots, origins, protocol, *, out_of_time=False):
    """Fit without accepting any outer outcome values as a function argument."""
    indexed = {row.cutoff: row for row in rows}
    if tuple(indexed) != tuple(sorted(indexed)) or len(indexed) != len(rows):
        raise ValueError("Point-in-time rows must be unique and chronological.")
    predictions, selections, validation, coefficients, failures = [], [], [], [], {}
    fits, training_log, risk_summary, risk_pairs = {}, [], [], []

    def fitting_inputs(cutoff):
        if cutoff not in fits:
            reads = snapshots[cutoff]
            gs10 = reads["GS10"]
            decisions = select_training(rows, targets, cutoff, gs10.batch or gs10.issue)
            eligible = tuple(item for item in decisions if item.value is not None)
            exposures, pairs = revision_exposure(eligible, cutoff, reads, protocol["risk_weight"])
            fits[cutoff] = eligible, exposures
            risk_summary.extend(exposures.values())
            risk_pairs.extend(pairs)
            for item in decisions:
                training_log.append({"fit_cutoff": cutoff, "training_origin": item.row.cutoff,
                                     "target_start": item.row.target_start, "target_end": item.row.target_end,
                                     "target_months": item.evidence.observation_dates, "first_releases": item.evidence.first_releases,
                                     "label": item.value, "issue": item.issue, "vintage": item.retrieval.requested_as_of if item.retrieval else None,
                                     "retrieved_at": item.retrieval.retrieved_at if item.retrieval else None,
                                     "components": [row.value if row else None for row in item.components],
                                     "intervals": [(row.realtime_start, row.realtime_end) if row else None for row in item.components]})
        return fits[cutoff]

    configs = tuple(_configurations(protocol))
    tolerance = protocol["metric_equality_tolerance"]
    for origin in origins:
        if origin not in indexed or origin not in snapshots:
            failures[str(origin)] = "Missing historically eligible forecast features or fitting snapshot."
            continue
        try:
            outer, exposure = fitting_inputs(origin)
            if len(outer) < protocol["minimum_outer_training"]:
                raise ValueError("Insufficient verified outer training labels.")
            inner = []
            for item in reversed(outer):
                inner_origin = item.row.cutoff
                if out_of_time and item.row.target_end > date.fromisoformat(protocol["out_of_time_tuning_target_end_max"]):
                    continue
                if inner_origin in snapshots:
                    training, weights = fitting_inputs(inner_origin)
                    if len(training) >= protocol["minimum_inner_training"]:
                        inner.append((item, training, weights))
                if len(inner) == protocol["inner_validation_count"]:
                    break
            if len(inner) != protocol["inner_validation_count"]:
                raise ValueError("Insufficient eligible chronological inner folds.")
            inner.reverse()
            ranked = []
            fold_validation = []
            for config in configs:
                errors = []
                for item, training, weights in inner:
                    predicted, _ = _fit_predict(config, training, item.row, weights)
                    actual = float(item.value)
                    errors.append((predicted - actual) ** 2)
                    fold_validation.append({"outer_origin": origin, "inner_origin": item.row.cutoff, "inner_target_end": item.row.target_end,
                                            "configuration": config, "validation_actual": actual, "validation_prediction": predicted,
                                            "validation_vintage": origin, "training_origins": [d.row.cutoff for d in training],
                                            "training_size": len(training), "risk_weight_fit_cutoff": item.row.cutoff})
                ranked.append((config, sqrt(sum(errors) / len(errors))))
            winners = [_first_minimum([(key, value) for key, value in ranked if key[0] == family], tolerance)
                       for family in (D1, D2, D3)]
            selected, selected_score = _first_minimum(winners, tolerance)
            fitting = [(C, (C, "all", 0.0, 0.0)), *((key[0], key) for key, _ in winners),
                       *((f"ablation_{key[1]}", key) for key in configs if key[0] == D1)]
            fold_predictions, fold_coefficients = {}, {}
            for name, config in fitting:
                predicted, proof = _fit_predict(config, outer, indexed[origin], exposure)
                fold_predictions[name] = predicted
                fold_coefficients[name] = proof
            fold_predictions[D] = fold_predictions[selected[0]]
            fold_coefficients[D] = fold_coefficients[selected[0]]
        except (ValueError, ArithmeticError, np.linalg.LinAlgError) as error:
            failures[str(origin)] = str(error)
            continue
        validation.extend(fold_validation)
        row = indexed[origin]
        for name, value in fold_predictions.items():
            predictions.append({"variant": name, "origin": origin, "target_start": row.target_start, "target_end": row.target_end,
                                "prediction": value, "training_size": len(outer)})
            coefficients.append({"variant": name, "origin": origin, **fold_coefficients[name]})
        selections.append({"origin": origin, "training_size": len(outer), "training_origins": [d.row.cutoff for d in outer],
                           "inner_origins": [item.row.cutoff for item, _, _ in inner], "winning_configurations": winners,
                           "selected": selected, "selected_inner_rmse": selected_score})
    return {"predictions": predictions, "selections": selections, "inner_validation": validation, "coefficients": coefficients,
            "fit_failures": failures, "training_provenance": training_log, "risk_summary": risk_summary, "risk_pairs": risk_pairs}


def score_predictions(predictions, actuals, protocol):
    grouped = {}
    for row in predictions:
        key = str(row["origin"])
        by_variant = grouped.setdefault(row["variant"], {})
        if key in by_variant:
            raise ValueError("Duplicate remediation evaluation identity.")
        by_variant[key] = row
    identities = tuple(grouped.get(C, {}))
    if any(set(rows) != set(identities) for rows in grouped.values()):
        raise ValueError("Remediation comparisons require identical forecast identities.")
    for key in identities:
        reference = grouped[C][key]
        if any((rows[key]["target_start"], rows[key]["target_end"]) != (reference["target_start"], reference["target_end"])
               for rows in grouped.values()):
            raise ValueError("Remediation comparisons require identical target definitions.")
    eligible = tuple(key for key in identities if key in actuals)
    evaluated, results = [], {}
    for variant, forecast in grouped.items():
        if not eligible:
            continue
        labels = [float(actuals[key]) for key in eligible]
        values = [forecast[key]["prediction"] for key in eligible]
        metrics = evaluate_predictions(labels, values, "regression", ["mse", "rmse", "mae", "r_squared"],
                                       target_units="percentage points", evaluation_ids=eligible)["metrics"]
        results[variant] = {row["metric_id"]: row["value"] for row in metrics}
        results[variant]["mean_signed_error"] = sum(p - a for p, a in zip(values, labels, strict=True)) / len(labels)
        evaluated.extend({**forecast[key], "actual": float(actuals[key]), "error": forecast[key]["prediction"] - float(actuals[key])}
                         for key in eligible)
    comparisons = []
    for baseline, candidate in ((C, name) for name in results if name != C):
        comparisons.extend(compare_metrics(results, baseline, candidate, len(eligible), protocol))
    if D2 in results and D3 in results:
        comparisons.extend(compare_metrics(results, D2, D3, len(eligible), protocol))
    return {"sample_size": len(eligible), "matched_origins": eligible, "unscored_origins": tuple(key for key in identities if key not in actuals),
            "metrics": results, "comparisons": comparisons, "scored_predictions": evaluated}


def compare_metrics(results, baseline, candidate, sample_size, protocol):
    comparisons = []
    for metric in ("mse", "rmse", "mae", "r_squared"):
        first, second = results[baseline][metric], results[candidate][metric]
        delta = second - first if first is not None and second is not None else None
        direction = METRICS[metric].optimization_direction
        favorable = -delta if direction == "minimize" and delta is not None else delta
        observed = ("insufficient_evidence" if favorable is None or sample_size < protocol["minimum_comparison_sample"] else
                    "no_material_observed_difference" if abs(favorable) <= protocol["metric_equality_tolerance"] else
                    "observed_improvement" if favorable > 0 else "observed_deterioration")
        comparisons.append({"baseline": baseline, "candidate": candidate, "metric": metric, "baseline_value": first,
                            "candidate_value": second, "signed_candidate_minus_baseline": delta,
                            "absolute_difference": abs(delta) if delta is not None else None,
                            "relative_improvement": -delta / first if metric in ("rmse", "mae") and first and delta is not None else None,
                            "direction": direction, "observed_status": observed, "sample_size": sample_size})
    return comparisons
