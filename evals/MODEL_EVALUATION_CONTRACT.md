# ChronoGuard Stage 3.5 model evaluation contract

The Python entry points are available in `app.backend`. The stage supports model-aware configuration and model-agnostic evaluation on supplied results. The saved OLS experiment is the only completed financial modeling experiment. The catalog entries describe possible configurations. They do not install estimators or enable training.

## Interfaces

- `list_prediction_tasks()`, `list_model_catalog(prediction_task=None)`, and `list_metric_catalog()` return catalog entries.
- `validate_model_specification(model)`, `get_applicable_metrics(model)`, and `validate_evaluation_configuration(model, configuration)` inspect compatibility without a model or FRED call.
- `inspect_evaluation_readiness(model, configuration, output=None)` lists missing parameters and inputs.
- `evaluate_predictions(...)` evaluates one supplied output directly. `compare_prediction_outputs(outputs, model, configuration)` compares two or three temporal variants.
- `run_structured_audit(payload, backend, maximum_prediction_rows=10000)` runs the existing Lead and specialists. The natural-language `run_audit` interface and existing demo and feature audit modes remain available.

`model_specification` supports `prediction_task`, `target_type`, `classification_subtype`, `model_type`, `custom_model_name`, `prediction_target`, `forecast_horizon`, `target_units`, `business_objective`, and `additional_model_information`. Model identity is descriptive. The task and target determine metric eligibility. Classification requires an explicit binary, multiclass, or multilabel subtype. Forecasting requires a continuous or categorical target type, or an explicit classification subtype. Multiclass and multilabel are configuration-only. Ranking, financial strategy, and other tasks likewise accept configuration without generic calculation.

`evaluation_configuration` supports `primary_metric`, `secondary_metrics`, `business_metrics`, `custom_metrics`, `metric_config`, `evaluation_objective`, and `recommend_defaults`. Parameters are keyed by registry ID. Defaults are recommended by target type and used for computation only when no metric was selected. The primary metric remains unset unless the caller sets it or the saved experiment selects its documented default. Custom definitions are stored as data, including a direction, optional unit, required inputs, and business context. No expression from a custom definition is executed.

## Example 1. Feature audit without model context

```json
{
  "dimensions": ["availability"],
  "forecast_cutoff": "2024-05-01",
  "features": [{"name": "Real GDP growth", "series_id": "A191RL1Q225SBEA",
                "observation_start": "2024-01-01", "usage": "proposed"}]
}
```

The response has availability evidence and `model_evaluation: null`.

## Example 2. Feature audit with optional model context

The same feature request accepts this additional field. The report preserves it in `configuration.model_specification`. The availability route remains the same.

```json
{
  "model_specification": {
    "prediction_task": "regression",
    "custom_model_name": "Desk yield framework",
    "prediction_target": "Next-quarter yield"
  }
}
```

## Example 3. Binary classification evaluation plan

```json
{
  "dimensions": ["model_impact"],
  "evaluation_mode": "evaluation_plan",
  "model_specification": {"prediction_task": "classification", "classification_subtype": "binary",
                          "model_type": "Random Forest Classifier", "prediction_target": "Spread widens"},
  "evaluation_configuration": {"primary_metric": "roc_auc", "secondary_metrics": ["log_loss"],
                               "metric_config": {"roc_auc": {"positive_label": "widen"},
                                                 "log_loss": {"positive_label": "widen"}}}
}
```

The model evaluation contains `status: "evaluation_planned"` and no performance metrics. Its requirements identify actual labels, continuous scores for ROC-AUC, and positive-class probabilities for Log Loss.

## Example 4. Customer-defined metric

```json
{
  "dimensions": ["model_impact"],
  "evaluation_mode": "evaluation_plan",
  "model_specification": {"prediction_task": "other", "custom_model_name": "Treasury Desk Action Engine"},
  "evaluation_configuration": {
    "primary_metric": "Review cost avoided",
    "custom_metrics": [{
      "name": "Review cost avoided",
      "definition": "Manual review cost difference against an approved operating baseline.",
      "optimization_direction": "maximize",
      "unit": "USD",
      "required_inputs": ["review_cost", "baseline_review_cost"],
      "business_context": "Operations review"
    }]
  }
}
```

The declaration retains its name and definition. It has `implementation_status: "configuration_only"` and no numeric result.

## Example 5. Regression calculation from a test fixture

```python
from app.backend import evaluate_predictions

result = evaluate_predictions(
    [1, 2, 3],
    [1, 3, 2],
    "regression",
    ["mse", "rmse", "mae", "r_squared"],
    evaluation_ids=["r1", "r2", "r3"],
)
```

The sample size is 3. MSE and MAE are both 2/3, RMSE is approximately 0.81649658, and R-squared is 0. A regression target with all equal outcomes produces an undefined R-squared result with a null value. Extremely large finite values can exceed arithmetic precision and produce an explicit execution failure.

## Example 6. Binary calculation from a test fixture

```json
{
  "dimensions": ["model_impact"],
  "evaluation_mode": "provided_predictions",
  "model_specification": {"prediction_task": "classification", "classification_subtype": "binary"},
  "evaluation_configuration": {
    "primary_metric": "roc_auc", "secondary_metrics": ["average_precision", "brier_score"],
    "metric_config": {"roc_auc": {"positive_label": "up"}, "average_precision": {"positive_label": "up"},
                      "brier_score": {"positive_label": "up"}}
  },
  "prediction_outputs": [{
    "y_true": ["up", "down", "up", "down"], "y_score": [0.9, 0.3, 0.4, 0.6],
    "y_probability": [0.9, 0.3, 0.4, 0.6], "source": "deterministic_test_fixture"
  }]
}
```

This fixture produces ROC-AUC 0.75, Average Precision 5/6, and Brier Score 0.205. The engine accepts bounded strings, integers, or boolean class labels, with one consistent encoding and an explicit positive label. Tied scores receive half credit for ROC-AUC and enter Average Precision at one threshold. Average Precision is step-weighted precision, with no trapezoidal PR-area interpolation. ROC-AUC needs both actual classes. Average Precision needs at least one actual positive. Precision, Recall, and F1 return null for zero denominators. Log Loss uses natural logs and clips exact boundary probabilities at 1e-15 and 1 minus 1e-15.

Accuracy, Precision, Recall, and F1 use hard labels unless an explicit threshold is configured. A threshold uses probabilities when available and scores otherwise; set `threshold_source` to choose explicitly. Values at the threshold are positive. ROC-AUC and Average Precision use `y_score` first, falling back to `y_probability`. Log Loss and Brier Score always require valid positive-class probabilities. Hard labels are never converted to probabilities.

## Example 7. Matched prediction outputs

```python
from app.backend import compare_prediction_outputs

result = compare_prediction_outputs(
    [
        {"variant": "naive", "evaluation_ids": ["a", "b"], "y_true": [2, 4], "y_pred": [2, 4]},
        {"variant": "point_in_time", "evaluation_ids": ["b", "a"], "y_true": [4, 2], "y_pred": [5, 3]},
    ],
    {"prediction_task": "regression", "prediction_target": "Fixture target", "target_units": "fixture units"},
    {"primary_metric": "rmse"},
)
```

The fixture comparison has two matched observations, no exclusions, a signed RMSE difference of -1, and a relative difference of -100% against the second variant. `comparison_kind` is `descriptive`, `controlled_experiment_verified` is false, and `applicable_risk_ids` is empty.

Comparisons require distinct Naive, Lag-adjusted, or Point-in-time variants, the same complete identity set, the same actual outcomes, and matching target definitions and units. Forecast tasks and outputs with supplied dates require cutoff alignment by identity. Row order may differ. All variants use one metric definition and configuration; declared parameters and effective threshold sources must agree. The engine rejects mismatched samples and performs no automatic intersection. A caller may optionally provide training procedure, training sample IDs, historical label handling, feature reconstruction, risk controls, and prediction source. Such claims are shown as caller-declared provenance. Risk attribution requires independently verified controls.

Signed differences use first minus second. The performance direction comes from the registry. Relative differences are computed for MSE, RMSE, and MAE only when the second variant has a positive finite baseline. Bounded scores and signed metrics such as R-squared use absolute differences. Preferred variants describe observed performance on the matched sample.

## Example 8. Saved OLS experiment

```json
{
  "mode": "demo",
  "dimensions": ["model_impact"],
  "evaluation_mode": "predefined_experiment",
  "evaluation_configuration": {"primary_metric": "mse", "secondary_metrics": ["rmse", "mae", "r_squared"]}
}
```

This reads 57 stored predictions over 19 common cutoffs and verifies the saved feature and training-label provenance. Reported yield values are in percent. RMSE and MAE use percentage points, and MSE uses squared percentage points. The generic metrics must agree with the legacy reference at relative tolerance 1e-11 or absolute tolerance 1e-12. The existing comparison evidence and coefficient and training diagnostics remain available through their original fields. Legacy comparison fields retain their historical relative-difference conventions. The `model_evaluation` section applies the new metric-specific conventions. R01 maps Naive to Lag-adjusted and R02 maps Lag-adjusted to Point-in-time only for the verified experiment conditions.

## Example 9. Unsupported or incompatible metric

Replace the primary metric in a continuous regression plan with `roc_auc`. The response has `status: "clarification_required"`, an `incompatible` metric under `model_evaluation.compatibility`, and zero agent calls. A compatible metric such as MASE with the required seasonal configuration is `configuration_only`. An unknown metric ID is `unsupported`. These results have no numeric values. Model diagnostics such as coefficients, feature importance, or SHAP require supported artifacts; supplied model names alone return an explicit unsupported diagnostic.

## Example 10. Insufficient evidence

```json
{
  "dimensions": ["model_impact"],
  "evaluation_mode": "provided_predictions",
  "model_specification": {"prediction_task": "regression", "model_type": "Random Forest Regressor"},
  "evaluation_configuration": {"primary_metric": "mae"}
}
```

Agent C records a readiness assessment with `status: "insufficient_evaluation_evidence"`, `y_true` and `y_pred` requirements, and no computed metrics. A supplied output can be incomplete; each compatible metric names missing inputs or configuration. Malformed arrays, duplicate identities, unsupported parameters, or invalid probabilities are explicit errors. No invalid rows are silently removed.

## Report and execution boundaries

The optional `model_evaluation` section contains the authoritative configuration, mode, compatibility and readiness, metric results or per-variant results, provenance, and matching evidence IDs. Model execution status and evaluation readiness are separate. Metric results include a definition, direction, units, sample size, parameters, input requirements, and an undefined or failure reason when applicable. The evaluation layer keeps supplied arrays separate from agent prompts. Returned numerical results carry input digests; matching against the original inputs allows replay. The default bound is 10,000 rows per output, configurable through Python up to 100,000, and at most three outputs per audit. No training, private-system connections, or customer-specific reconstruction is enabled.

Live cases in `model_evaluation_cases.json` use the independent `model_evaluation_evaluator.py`. Run with `.venv/bin/python -m scripts.run_model_evaluation_acceptance --phase <new_phase>` using the existing Vertex AI ADC and FRED configuration. Results are stored under `data/diagnostics/model_evaluation_acceptance/` without rewriting an earlier case in that phase.
