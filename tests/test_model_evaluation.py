"""Offline contract, numerical, and alignment checks for model-aware evaluation."""

import unittest
from dataclasses import replace
from math import log, sqrt

from app.backend import (compare_prediction_outputs, evaluate_predictions, get_applicable_metrics, inspect_evaluation_readiness,
                         list_metric_catalog, list_model_catalog, list_prediction_tasks, validate_evaluation_configuration,
                         validate_model_specification)
from app.modeling.metric_registry import METRICS
from app.modeling.model_specification import EvaluationConfiguration, ModelSpecification


REGRESSION = ModelSpecification("regression", model_type="XGBoost", prediction_target="Return estimate", target_units="percent")
BINARY = ModelSpecification("classification", model_type="XGBoost", classification_subtype="binary", prediction_target="Spread widens",
                            target_units="binary label")


def values(result):
    return {row["metric_id"]: row["value"] for row in result["metrics"]}


class ModelSpecificationTests(unittest.TestCase):
    def test_catalog_lists_all_tasks_and_does_not_imply_training(self):
        self.assertEqual({item["prediction_task"] for item in list_prediction_tasks()},
                         {"regression", "classification", "time_series_forecasting", "ranking", "financial_strategy", "other"})
        models = list_model_catalog()
        self.assertTrue(all(item["model_name_accepted"] and not item["model_training_supported"] for item in models))
        self.assertEqual({item["prediction_task"] for item in models if item["model_type"] == "Neural Network"},
                         {"regression", "classification"})

    def test_model_family_and_task_are_independent(self):
        self.assertTrue(validate_model_specification(REGRESSION)["prediction_metrics_computable"])
        self.assertTrue(validate_model_specification(BINARY)["prediction_metrics_computable"])
        self.assertIn("rmse", {item["metric_id"] for item in get_applicable_metrics(REGRESSION)})
        self.assertNotIn("rmse", {item["metric_id"] for item in get_applicable_metrics(BINARY)})

    def test_custom_model_and_unsupported_classification_subtypes(self):
        custom = ModelSpecification("other", custom_model_name="Custom Desk Engine")
        self.assertEqual(validate_model_specification(custom)["model_identity"], "Custom Desk Engine")
        for subtype in ("multiclass", "multilabel"):
            with self.subTest(subtype=subtype):
                model = replace(BINARY, classification_subtype=subtype)
                result = validate_model_specification(model)
                self.assertEqual(result["status"], "configuration_accepted")
                self.assertEqual(result["implementation_status"], "configuration_only")
                self.assertFalse(result["prediction_metrics_computable"])

    def test_conflicting_or_ambiguous_target_requests_clarification(self):
        for model in (replace(REGRESSION, target_type="binary"), replace(BINARY, target_type="continuous"),
                      ModelSpecification("time_series_forecasting"), ModelSpecification("classification", target_type="binary"),
                      ModelSpecification("unknown")):
            with self.subTest(model=model):
                self.assertEqual(validate_model_specification(model)["status"], "clarification_required")
        self.assertEqual(validate_model_specification(ModelSpecification("time_series_forecasting",
                                                                       target_type="binary"))["status"], "configuration_accepted")


class MetricRegistryTests(unittest.TestCase):
    def test_definitions_are_fixed_and_expose_scope(self):
        self.assertEqual(len(list_metric_catalog()), 23)
        self.assertEqual(METRICS["mse"].optimization_direction, "minimize")
        self.assertEqual(METRICS["roc_auc"].optimization_direction, "maximize")
        self.assertEqual(METRICS["brier_score"].required_inputs, ("y_true", "y_probability"))
        self.assertEqual(METRICS["mase"].implementation_status, "configuration_only")
        self.assertEqual(METRICS["r_squared"].relative_comparison_policy, "disabled")
        with self.assertRaises(TypeError):
            METRICS["rmse"] = METRICS["mse"]

    def test_custom_definition_and_configuration_are_data(self):
        config = {"primary_metric": "Efficiency", "custom_metrics": [{"name": "Efficiency", "definition": "1 / 0",
                  "optimization_direction": "maximize", "required_inputs": ["cost"]}]}
        result = validate_evaluation_configuration(REGRESSION, config)
        self.assertEqual(result["metrics"][0]["status"], "configuration_only")
        self.assertEqual(result["metrics"][0]["definition"]["definition"], "1 / 0")
        with self.assertRaises(ValueError):
            EvaluationConfiguration.from_json({**config, "custom_metrics": [{**config["custom_metrics"][0], "code": "0"}]})

    def test_incompatible_and_unimplemented_metrics_have_distinct_statuses(self):
        incompatible = validate_evaluation_configuration(REGRESSION, {"primary_metric": "roc_auc"})
        self.assertEqual(incompatible["status"], "clarification_required")
        self.assertEqual(incompatible["metrics"][0]["status"], "incompatible")
        ranking = ModelSpecification("ranking")
        missing = validate_evaluation_configuration(ranking, {"primary_metric": "ndcg_at_k"})
        self.assertEqual(missing["metrics"][0]["missing_parameters"], ["k", "relevance_convention"])
        configured = validate_evaluation_configuration(ranking, {"primary_metric": "ndcg_at_k",
            "metric_config": {"ndcg_at_k": {"k": 5, "relevance_convention": "graded"}}})
        self.assertEqual(configured["metrics"][0]["status"], "configuration_only")
        value = validate_evaluation_configuration(ranking, {"primary_metric": "imaginary"})
        self.assertEqual(value["metrics"][0]["status"], "unsupported")

    def test_unsupported_metric_parameters_are_rejected(self):
        for parameter in ({"threshold": .5}, {"method": "arbitrary"}):
            with self.subTest(parameter=parameter):
                result = validate_evaluation_configuration(REGRESSION, {"primary_metric": "rmse",
                                                           "metric_config": {"rmse": parameter}})
                self.assertEqual(result["status"], "clarification_required")

    def test_plan_retains_explicit_metrics_and_required_evidence(self):
        result = inspect_evaluation_readiness(REGRESSION, {"primary_metric": "mse", "secondary_metrics": ["mae"]})
        self.assertEqual(result["primary_metric"], "mse")
        self.assertEqual({row["metric_id"] for row in result["metrics"]}, {"mse", "mae"})
        self.assertTrue(all(row["missing_inputs"] == ["y_true", "y_pred"] for row in result["metrics"]))


class RegressionMetricTests(unittest.TestCase):
    def evaluate(self, actual, predicted, metrics=("mse", "rmse", "mae", "r_squared"), **options):
        return evaluate_predictions(actual, predicted, "regression", metrics, **options)

    def test_known_results_and_explicit_units(self):
        report = self.evaluate([1, 2, 3], [1, 3, 2], target_units="dollars")
        self.assertEqual(values(report), {"mse": 2 / 3, "rmse": sqrt(2 / 3), "mae": 2 / 3, "r_squared": 0})
        self.assertEqual(report["metrics"][0]["units"], "(dollars)^2")
        self.assertEqual(report["metrics"][1]["units"], "dollars")
        self.assertEqual(report["sample_size"], 3)

    def test_perfect_predictions_and_negative_r_squared(self):
        self.assertEqual(values(self.evaluate([1, 2], [1, 2])), {"mse": 0, "rmse": 0, "mae": 0, "r_squared": 1})
        self.assertEqual(values(self.evaluate([1, 2], [5, 5], ("r_squared",))), {"r_squared": -49})

    def test_constant_outcomes_can_be_undefined_with_other_metrics_computed(self):
        rows = self.evaluate([.1, .1, .1], [.2, .1, .1])["metrics"]
        self.assertEqual(rows[-1]["status"], "undefined")
        self.assertIsNone(rows[-1]["value"])
        self.assertIn("constant", rows[-1]["reason"])
        self.assertEqual(rows[0]["status"], "computed")

    def test_invalid_inputs_are_rejected_without_filtering(self):
        for actual, predicted in (([], []), ([1], [1, 2]), ([float("nan")], [1]), ([True], [1]), ([1], [float("inf")])):
            with self.subTest(actual=actual, predicted=predicted), self.assertRaises(ValueError):
                self.evaluate(actual, predicted)
        with self.assertRaisesRegex(ValueError, "unique"):
            self.evaluate([1, 2], [1, 2], evaluation_ids=["a", "a"])
        with self.assertRaisesRegex(ValueError, "at most|between"):
            self.evaluate([1, 2], [1, 2], max_rows=1)

    def test_finite_inputs_can_trigger_an_explicit_execution_failure(self):
        metric, = self.evaluate([1e307], [-1e307], ("mse",))["metrics"]
        self.assertEqual(metric["status"], "execution_failure")
        self.assertIsNone(metric["value"])


class BinaryMetricTests(unittest.TestCase):
    metrics = ("accuracy", "precision", "recall", "f1", "roc_auc", "average_precision", "log_loss", "brier_score")

    def evaluate(self, actual, predicted=None, *, metrics=None, score=None, probability=None, positive="up", parameters=None, subtype="binary"):
        selected = metrics or self.metrics
        config = {name: {"positive_label": positive, **(parameters or {}).get(name, {})} for name in selected}
        return evaluate_predictions(actual, predicted, "classification", selected, y_score=score, y_probability=probability,
                                    metric_config=config, classification_subtype=subtype)

    def test_all_binary_metrics_with_explicit_string_labels(self):
        result = self.evaluate(["up", "down", "up", "down"], ["up", "down", "down", "up"],
                               score=[.9, .3, .4, .6], probability=[.9, .3, .4, .6])
        actual = values(result)
        references = dict(zip(self.metrics, (.5, .5, .5, .5, .75, 5 / 6, -log(.9 * .7 * .4 * .4) / 4, .205), strict=True))
        for name, reference in references.items():
            self.assertAlmostEqual(actual[name], reference, places=14)

    def test_tied_scores_have_half_auc_credit_and_step_weighted_precision(self):
        result = self.evaluate(["down", "up", "up", "down"], metrics=("roc_auc", "average_precision"), score=[.7] * 4)
        self.assertEqual(values(result), {"roc_auc": .5, "average_precision": .5})

    def test_threshold_is_explicit_and_can_use_unbounded_scores(self):
        result = self.evaluate(["up", "down"], metrics=("accuracy",), score=[2, -1],
                               parameters={"accuracy": {"threshold": 1, "threshold_source": "score"}})
        self.assertEqual(values(result), {"accuracy": 1})
        absent = self.evaluate(["up", "down"], metrics=("accuracy",), probability=[.9, .1])
        self.assertEqual(absent["metrics"][0]["status"], "missing_required_inputs")

    def test_scores_and_probabilities_have_distinct_requirements(self):
        no_probability = self.evaluate(["up", "down"], metrics=("brier_score",), score=[2, -1])
        self.assertEqual(no_probability["metrics"][0]["missing_inputs"], ["y_probability"])
        no_score = self.evaluate(["up", "down"], ["up", "down"], metrics=("roc_auc",))
        self.assertEqual(no_score["metrics"][0]["missing_inputs"], ["y_score or y_probability"])
        with self.assertRaisesRegex(ValueError, "Probabilities"):
            self.evaluate(["up", "down"], metrics=("log_loss",), probability=[2, -1])

    def test_one_class_zero_division_and_log_loss_boundaries(self):
        no_positive = self.evaluate(["down", "down"], ["down", "down"], score=[0, 0], probability=[0, 0])
        states = {row["metric_id"]: row["status"] for row in no_positive["metrics"]}
        for name in ("precision", "recall", "f1", "roc_auc", "average_precision"):
            self.assertEqual(states[name], "undefined")
        self.assertEqual(values(no_positive)["brier_score"], 0)
        only_positive = self.evaluate(["up", "up"], metrics=("roc_auc", "average_precision"), score=[0, 1])
        self.assertEqual(values(only_positive), {"roc_auc": None, "average_precision": 1})

    def test_invalid_encodings_and_unknown_positive_class_are_rejected(self):
        for labels, positive in (([1, "up"], "up"), ([0, 1], 2), ([False, True], 1)):
            with self.subTest(labels=labels, positive=positive), self.assertRaises(ValueError):
                self.evaluate(labels, metrics=("roc_auc",), score=[0, 1], positive=positive)
        missing = evaluate_predictions([0, 1], prediction_task="classification", metrics=["roc_auc"],
                                       y_score=[0, 1], classification_subtype="binary")
        self.assertEqual(missing["metrics"][0]["missing_parameters"], ["positive_label"])

    def test_multiclass_and_multilabel_metrics_are_incompatible_with_binary_engine(self):
        for subtype in ("multiclass", "multilabel"):
            with self.subTest(subtype=subtype):
                result = self.evaluate(["up", "down"], metrics=("roc_auc",), score=[1, 0], subtype=subtype)
                self.assertEqual(result["metrics"][0]["status"], "incompatible")
                self.assertIsNone(result["metrics"][0]["value"])


class PredictionComparisonTests(unittest.TestCase):
    def setUp(self):
        self.first = {"variant": "naive", "evaluation_ids": ["a", "b", "c"], "y_true": [1, 2, 3], "y_pred": [1, 2, 3]}
        self.second = {"variant": "point_in_time", "evaluation_ids": ["c", "a", "b"], "y_true": [3, 1, 2], "y_pred": [4, 2, 3]}
        self.configuration = {"primary_metric": "rmse", "secondary_metrics": ["r_squared"]}

    def compare(self, second=None, first=None):
        return compare_prediction_outputs([first or self.first, second or self.second], REGRESSION, self.configuration)

    def test_reordered_identities_and_preferred_direction(self):
        result = self.compare()
        self.assertEqual(result["evaluation_ids"], ["a", "b", "c"])
        self.assertEqual(result["excluded_identities"], [])
        rmse, r_squared = result["comparisons"]
        self.assertEqual((rmse["signed_difference"], rmse["relative_difference_percent"], rmse["preferred_variant"]),
                         (-1, -100, "naive"))
        self.assertEqual(r_squared["second_value"], -.5)
        self.assertIsNone(r_squared["relative_difference_percent"])
        self.assertEqual(r_squared["preferred_variant"], "naive")
        reversed_pair = self.compare(first={**self.first, "y_pred": [3, 4, 5]}, second={**self.second, "y_pred": [3, 1, 2]})
        self.assertIsNone(reversed_pair["comparisons"][0]["relative_difference_percent"])

    def test_mismatched_sample_target_units_cutoffs_and_parameters_are_rejected(self):
        cases = ({"evaluation_ids": ["d", "a", "b"]}, {"y_true": [0, 1, 2]},
                 {"prediction_target": "Different target"}, {"target_units": "currency"},
                 {"forecast_cutoffs": ["2020-01-01"] * 3}, {"metric_config": {"rmse": {"bogus": 0}}},
                 {"evaluation_ids": ["a", "a", "b"]})
        for update in cases:
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.compare({**self.second, **update})

    def test_forecast_cutoffs_must_match_by_identity(self):
        first = {**self.first, "forecast_cutoffs": ["2024-01-01", "2024-02-01", "2024-03-01"]}
        second = {**self.second, "forecast_cutoffs": ["2024-03-01", "2024-01-01", "2024-02-01"]}
        self.assertEqual(self.compare(second, first)["sample_size"], 3)
        with self.assertRaisesRegex(ValueError, "cutoffs do not match"):
            self.compare({**second, "forecast_cutoffs": first["forecast_cutoffs"]}, first)

    def test_caller_provenance_cannot_assign_risk_or_verified_controls(self):
        no_provenance = self.compare()
        alleged_controls = self.compare({**self.second, "provenance": {"risk_control_conditions": "R02 corrected."}})
        for result in (no_provenance, alleged_controls):
            self.assertEqual(result["comparison_kind"], "descriptive")
            self.assertEqual(result["applicable_risk_ids"], [])
            self.assertFalse(result["controlled_experiment_verified"])
        with self.assertRaises(ValueError):
            self.compare({**self.second, "provenance": {"applicable_risk_ids": "R02"}})

    def test_implicit_threshold_source_must_resolve_identically(self):
        first = {**self.first, "y_true": ["up", "down", "up"], "y_pred": None, "y_score": [.8, .1, .8]}
        second = {**self.second, "y_true": ["up", "up", "down"], "y_pred": None, "y_probability": [.9, .8, .1]}
        configuration = {"primary_metric": "accuracy", "metric_config": {"accuracy": {"positive_label": "up", "threshold": .5}}}
        with self.assertRaisesRegex(ValueError, "Effective metric parameters"):
            compare_prediction_outputs([first, second], BINARY, configuration)
