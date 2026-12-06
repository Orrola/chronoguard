"""Read and verify the saved OLS comparison without training a model."""

import csv
import json
from collections import Counter
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from math import isclose, isfinite

from app.audit.tools import DEMO_ROOT
from app.audit.risk_registry import RISKS
from app.data.dataset_builder import FEATURES, VERSIONS, component_dates, quarter_end, quarter_months, quarter_start, shift_month
from app.modeling.comparison import compare_models, compute_metrics
from app.modeling.metric_engine import PredictionOutput
from app.modeling.model_specification import EvaluationConfiguration, SAVED_OLS
from app.modeling.prediction_comparison import compare_prediction_outputs
from app.modeling.schemas import Prediction


class ModelImpactTools:
    def __init__(self, root=DEMO_ROOT):
        self.root = root
        self._manifest = None
        self._predictions = None

    def _json(self, name):
        return json.loads((self.root / name).read_text(encoding="utf-8"))

    def _rows(self, name):
        with (self.root / name).open(newline="", encoding="utf-8") as file:
            return list(csv.DictReader(file))

    @property
    def manifest(self):
        if self._manifest is None:
            data = self._json("backtest_manifest.json")
            sources = ("build_manifest.json", "feature_provenance.csv", "target_provenance.csv",
                       *(f"{name}_aligned.csv" for name in VERSIONS))
            for name in sources:
                if sha256((self.root / name).read_bytes()).hexdigest() != data["data_sources"]["source_sha256"][name]:
                    raise ValueError("An experiment input does not match the saved backtest manifest.")
            self._manifest = data
        return self._manifest

    @property
    def timestamp(self):
        return datetime.fromisoformat(self.manifest["generated_at"])

    @property
    def predictions(self):
        if self._predictions is not None:
            return self._predictions
        manifest_folds = {date.fromisoformat(row["forecast_cutoff"]): row["eligible_training_rows"]
                          for row in self.manifest["folds"] if row["included"]}
        result = {version: [] for version in VERSIONS}
        for row in self._rows("backtest_predictions.csv"):
            version = row["dataset_version"]
            day, start, end = (date.fromisoformat(row[key]) for key in ("forecast_cutoff", "target_quarter_start", "target_quarter_end"))
            actual, predicted, error = (float(row[key]) for key in ("actual_target", "predicted_target", "prediction_error"))
            count = int(row["training_sample_size"])
            if (version not in result or day not in manifest_folds or start != shift_month(quarter_start(day), 3)
                    or end != quarter_end(start) or row["training_cutoff"] != str(day) or count != manifest_folds[day]
                    or not all(map(isfinite, (actual, predicted, error))) or not isclose(predicted - actual, error, abs_tol=1e-12)):
                raise ValueError("Invalid saved prediction or fold identity.")
            result[version].append(Prediction(version, day, start, end, actual, predicted, count))
        reference = [(row.cutoff, row.actual) for row in result[VERSIONS[0]]]
        if not reference or any([(row.cutoff, row.actual) for row in rows] != reference for rows in result.values()) or (
                [day for day, _ in reference] != sorted(manifest_folds)):
            raise ValueError("Predictions do not share the saved evaluation cutoffs and outcomes.")
        self._predictions = {version: tuple(rows) for version, rows in result.items()}
        return self._predictions

    def inspect_experiment_specification(self):
        build = self._json("build_manifest.json")
        data = self.manifest
        return {"model": data["model"]["method"], "features": data["model"]["features_in_order"],
                "forecast": build["forecast_specification"], "training": data["training_strategy"],
                "evaluation_cutoffs": len(self.predictions[VERSIONS[0]]), "limitations": data["limitations"]}

    @staticmethod
    def _verify_numeric_rows(saved, computed, keys):
        index = {tuple(row[key] for key in keys): row for row in saved}
        if len(index) != len(saved) or len(saved) != len(computed):
            raise ValueError("Saved summary keys or row counts are inconsistent.")
        for row in computed:
            other = index.get(tuple(row[key] for key in keys))
            if other is None or any((other[key] != "" if value is None else
                                     not isclose(float(other[key]), value, rel_tol=1e-11, abs_tol=1e-12))
                                    for key, value in row.items() if key not in keys):
                raise ValueError("Saved summary disagrees with recomputed predictions.")

    def compare_model_performance(self, pair="all", configuration=None, model=SAVED_OLS):
        metrics = tuple(compute_metrics(name, rows) for name, rows in self.predictions.items())
        comparisons = [asdict(item) for item in compare_models(metrics)]
        summaries = [asdict(item) for item in metrics]
        self._verify_numeric_rows(self._rows("backtest_metrics.csv"), summaries, ("dataset_version",))
        self._verify_numeric_rows(self._rows("backtest_comparisons.csv"), comparisons, ("first_dataset", "second_dataset", "metric"))
        days = self.predictions[VERSIONS[0]]
        pairs = {"publication_lag": ("naive", "lag_adjusted"), "revision": ("lag_adjusted", "point_in_time"),
                 "naive_vs_pit": ("naive", "point_in_time"), "all": VERSIONS}
        if pair not in pairs:
            raise ValueError("Unknown comparison pair.")
        versions = pairs[pair]
        selected = configuration if configuration is not None else EvaluationConfiguration("rmse", ("mae", "r_squared"))
        generic = self._evaluate_saved_outputs(versions, selected, {row["dataset_version"]: row for row in summaries}, model)
        return {"metrics": [row for row in summaries if row["dataset_version"] in versions],
                "comparisons": [row for row in comparisons if row["first_dataset"] in versions and row["second_dataset"] in versions],
                "evaluation_cutoffs": len(days), "first_cutoff": days[0].cutoff, "last_cutoff": days[-1].cutoff,
                "error_units": "percentage points", "r_squared_units": "dimensionless",
                "comparison_direction": self.manifest["metric_definitions"]["comparison"], "model_evaluation": generic,
                "legacy_result_role": "Saved comparison reference. The model_evaluation field contains the selected metrics."}

    def _evaluate_saved_outputs(self, versions, configuration, references, model):
        cutoffs = tuple(str(row.cutoff) for row in self.predictions[versions[0]])
        inputs = tuple(PredictionOutput(tuple(row.actual for row in self.predictions[version]),
                                       tuple(row.predicted for row in self.predictions[version]), evaluation_ids=cutoffs,
                                       forecast_cutoffs=cutoffs, variant=version, source="data/demo/backtest_predictions.csv")
                       for version in versions)
        if (model.target_type != "continuous" or model.prediction_target != SAVED_OLS.prediction_target or
                model.target_units != SAVED_OLS.target_units):
            raise ValueError("The saved experiment requires its original continuous target and units.")
        report = compare_prediction_outputs(inputs, model, configuration)
        for variant, result in report["variant_results"].items():
            for metric in result["metrics"]:
                name, value = metric["metric_id"], metric["value"]
                if name in ("rmse", "mae", "r_squared") and (value is None or
                        not isclose(value, references[variant][name], rel_tol=1e-11, abs_tol=1e-12)):
                    raise ValueError("Generic metrics disagree with the verified saved predictions.")
        controls, training = self._verify_saved_controls(cutoffs)
        assessed = {key: risk.comparison for key, risk in RISKS.items() if key in controls and set(risk.comparison) <= set(versions)}
        for pair in report["comparisons"]:
            pair["applicable_risk_ids"] = [key for key, comparison in assessed.items()
                                          if comparison == (pair["first_variant"], pair["second_variant"])]
        provenance = {
            "experiment_id": "chronoguard_saved_quarterly_ols", "model_specification": self.manifest["model"],
            "dataset_variants": self._json("build_manifest.json")["dataset_versions"],
            "training_procedure": self.manifest["training_strategy"], "training_label_validation": training,
            "training_sample_id_source": "data/demo/backtest_training_provenance.csv",
            "feature_reconstruction_source": "data/demo/feature_provenance.csv",
            "prediction_source": "data/demo/backtest_predictions.csv", "verified_risk_controls": controls,
            "predictions_from_prior_fits": sum(len(self.predictions[version]) for version in versions)}
        return {**report, "evaluation_mode": "predefined_experiment", "model_specification": asdict(model),
                "evaluation_configuration": asdict(configuration), "comparison_kind": "risk_linked_controlled_experiment"
                if assessed else "controlled_experiment",
                "controlled_experiment_verified": True, "applicable_risk_ids": list(assessed),
                "risk_to_model_pairs": assessed, "experiment_provenance": provenance,
                "readiness": report["comparison_status"],
                "limitations": ["Archived predictions were produced by prior fits. This tool only recomputes metrics.",
                                "Paired results are descriptive and do not identify independent causal effects."]}

    def _verify_saved_controls(self, cutoffs):
        training = self.inspect_training_provenance()
        self.inspect_feature_revision_impact()
        selected = set(cutoffs)
        records = [row for row in self._rows("feature_provenance.csv") if row["forecast_cutoff"] in selected
                   and row["dataset_version"] in VERSIONS]
        keys = {(row["dataset_version"], row["forecast_cutoff"], row["feature_name"]) for row in records}
        expected = {(variant, cutoff, feature.name) for variant in VERSIONS for cutoff in selected for feature in FEATURES}
        if len(keys) != len(records) or keys != expected:
            raise ValueError("The saved feature provenance does not cover the experiment sample.")
        naive_uses_unreleased = False
        features = {feature.name: feature for feature in FEATURES}
        for row in records:
            variant, cutoff = row["dataset_version"], row["forecast_cutoff"]
            dates = json.loads(row["component_observation_dates"])
            releases = json.loads(row["first_recorded_release_dates"])
            intervals = json.loads(row["selection_snapshot_realtime_intervals"])
            feature = features[row["feature_name"]]
            selected_quarter = date.fromisoformat(row["selected_quarter_start"])
            if (row["availability_status"] != "complete" or row["series_id"] != feature.series_id
                    or dates != [str(day) for day in component_dates(feature, selected_quarter)]):
                raise ValueError("The saved experiment contains incomplete feature provenance.")
            if variant == "naive":
                if selected_quarter != quarter_start(date.fromisoformat(cutoff)):
                    raise ValueError("The naive comparator does not use its forecast-cutoff quarter.")
                naive_uses_unreleased |= any(day is not None and day > cutoff for day in releases)
            elif row["requested_as_of"] != cutoff or len(dates) != len(intervals) or any(
                    not interval or not interval[0] <= cutoff <= interval[1] for interval in intervals):
                raise ValueError("Feature selection lacks historical cutoff evidence.")
            if variant == "point_in_time":
                validity = json.loads(row["returned_realtime_intervals"])
                if row["value_query_mode"] != "as_of" or row["value_requested_as_of"] != cutoff or len(validity) != len(dates) or any(
                        not interval or not interval[0] <= cutoff <= interval[1] for interval in validity):
                    raise ValueError("The point-in-time feature values lack cutoff-valid intervals.")
            elif row["value_query_mode"] != "latest" or row["value_requested_as_of"]:
                raise ValueError("The latest-vintage comparator has an unexpected feature reconstruction.")
        controls = {"R02": "Lag-adjusted and point-in-time features share observation dates, with distinct verified vintage handling."}
        if naive_uses_unreleased:
            controls["R01"] = "Naive contains unreleased components; lag-adjusted selection has verified cutoff evidence."
        return controls, training

    def inspect_prediction_differences(self, cutoffs=()):
        dates = tuple(row.cutoff for row in self.predictions[VERSIONS[0]])
        selected = tuple(cutoffs) or (dates[0], dates[-1])
        if len(set(selected)) != len(selected) or len(selected) > 3 or not set(selected) <= set(dates):
            raise ValueError("Select up to three distinct saved evaluation cutoffs.")
        return {"prediction_units": "percent yield", "difference_units": "percentage points", "cutoffs": [
            {"cutoff": day, "actual": self.predictions[VERSIONS[0]][dates.index(day)].actual,
             "predicted": {version: rows[dates.index(day)].predicted for version, rows in self.predictions.items()},
             "lag_adjusted_minus_pit": self.predictions["lag_adjusted"][dates.index(day)].predicted -
             self.predictions["point_in_time"][dates.index(day)].predicted} for day in selected]}

    def inspect_training_provenance(self):
        rows = self._rows("backtest_training_provenance.csv")
        folds = self.manifest["folds"]
        counts, exclusions, seen = Counter(), Counter(), set()
        timestamps = []
        for row in rows:
            cutoff, training = row["training_cutoff"], row["training_forecast_cutoff"]
            key = cutoff, training
            if key in seen or training >= cutoff or cutoff != row["evaluation_cutoff"] or row["series_id"] != "GS10":
                raise ValueError("Invalid training provenance identity.")
            seen.add(key)
            if row["used_by_all_models"] != "True":
                exclusions[row["exclusion_reason"]] += 1
                continue
            releases = json.loads(row["first_recorded_release_dates"])
            intervals = json.loads(row["snapshot_realtime_intervals"])
            values = json.loads(row["snapshot_component_values"])
            dates = json.loads(row["target_observation_dates"])
            target_start = shift_month(quarter_start(date.fromisoformat(training)), 3)
            if (dates != [str(day) for day in quarter_months(target_start)] or row["target_quarter_start"] != str(target_start)
                    or row["target_quarter_end"] != str(quarter_end(target_start))
                    or len(releases) != 3 or len(intervals) != 3 or len(values) != 3
                    or any(not day or not observed <= day <= cutoff for observed, day in zip(dates, releases, strict=True))
                    or row["all_components_first_recorded_available_on"] != max(releases)
                    or any(not pair or not pair[0] <= cutoff <= pair[1] for pair in intervals)
                    or row["snapshot_requested_as_of"] != cutoff or row["snapshot_query_mode"] != "as_of"
                    or sum(map(Decimal, values)) / 3 != Decimal(row["historical_training_label"])
                    or row["eligible"] != "True"):
                raise ValueError("Invalid historical training label or release evidence.")
            timestamps.append(row["snapshot_retrieved_at"])
            counts[cutoff] += 1
        expected = {row["forecast_cutoff"]: row["eligible_training_rows"] for row in folds if row["included"]}
        if dict(counts) != expected or len(seen) != sum(row["historical_candidate_rows"] for row in folds):
            raise ValueError("Historical label counts do not match the saved folds.")
        return {"candidate_training_rows_across_folds": len(rows), "used_training_rows_across_folds": sum(counts.values()),
                "minimum_training_rows": min(counts.values()), "maximum_training_rows": max(counts.values()),
                "exclusions": dict(exclusions), "first_snapshot_retrieved_at": min(timestamps),
                "last_snapshot_retrieved_at": max(timestamps), "label_series": "GS10",
                "eligibility": "Three verified monthly snapshot values valid at each training cutoff."}

    def inspect_coefficient_stability(self):
        columns = ("intercept", *(feature.name for feature in FEATURES))
        rows = self._rows("backtest_coefficients.csv")
        keys = [(row["dataset_version"], row["forecast_cutoff"]) for row in rows if not row["fold_issue"]]
        expected = {(name, str(row.cutoff)) for name, predictions in self.predictions.items() for row in predictions}
        if len(keys) != len(expected) or set(keys) != expected:
            raise ValueError("Coefficient folds do not match prediction folds.")
        summary = []
        for version in VERSIONS:
            group = [row for row in rows if row["dataset_version"] == version and not row["fold_issue"]]
            conditions = [float(row["condition_number"]) for row in group]
            values = {column: [float(row[column]) for row in group] for column in columns}
            if not all(isfinite(value) for value in (*conditions, *(value for series in values.values() for value in series))):
                raise ValueError("Nonfinite saved coefficients or condition numbers.")
            summary.append({"dataset": version, "fits": len(group),
                            "full_rank": sum(int(row["design_rank"]) == len(columns) == int(row["design_columns"]) for row in group),
                            "condition_min": min(conditions), "condition_max": max(conditions),
                            "coefficient_ranges": {column: (min(series), max(series)) for column, series in values.items()},
                            "sign_changes_across_folds": [column for column, series in values.items() if min(series) < 0 < max(series)]})
        return {"models": summary, "excluded_coefficient_rows": len(rows) - len(keys),
                "interpretation": "Coefficient ranges describe expanding windows; they are not causal effects."}

    def inspect_feature_revision_impact(self):
        self.manifest
        rows = self._rows("feature_provenance.csv")
        dates = sorted({row["forecast_cutoff"] for row in self._rows("point_in_time_aligned.csv")})
        selected_dates = set(dates)
        report = []
        for feature in FEATURES:
            selected = [row for row in rows if row["forecast_cutoff"] in selected_dates and
                        row["feature_name"] == feature.name and row["dataset_version"] in ("lag_adjusted", "point_in_time")]
            records = {(row["dataset_version"], row["forecast_cutoff"]): row for row in selected}
            if len(selected) != len(records) or len(records) != len(dates) * 2:
                raise ValueError("Feature provenance does not contain aligned B/C records.")
            differences, timestamps = [], []
            for day in dates:
                a, b = (records[(name, day)] for name in ("lag_adjusted", "point_in_time"))
                if (a["series_id"] != feature.series_id or b["series_id"] != feature.series_id
                        or a["component_observation_dates"] != b["component_observation_dates"]):
                    raise ValueError("Feature component scope differs across saved variants.")
                if a["final_feature_value"] and b["final_feature_value"]:
                    differences.append(abs(Decimal(a["final_feature_value"]) - Decimal(b["final_feature_value"])))
                    timestamps.extend((a["retrieval_timestamp"], b["retrieval_timestamp"]))
            report.append({"feature": feature.name, "series_id": feature.series_id, "matched": len(differences),
                           "changed": sum(bool(value) for value in differences), "units": "percentage points",
                           "mean_absolute_feature_difference": sum(differences) / len(differences) if differences else None,
                           "max_absolute_feature_difference": max(differences, default=None),
                           "latest_component_retrieval_at": max(timestamps, default=None)})
        return {"features": report, "scope": "Same-date B/C feature variants across the saved aligned quarterly dataset.",
                "interpretation": "Revision exposure and forecast errors are separate quantities; this does not identify feature-level effects."}
