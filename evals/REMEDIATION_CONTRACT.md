# ChronoGuard Stage 3.6 remediation contract

The existing Lead and three specialists share the existing structured audit interface. Agent A and Agent B establish feature evidence. Agent C uses it to propose customer-model interventions or to read the saved Model D intervention. Feature-only requests continue to use the appropriate feature specialists. The saved intervention is separate from R01 and R02. There is no new risk category.

## Request examples

A feature-only R01 audit can return a verified earlier observation without invoking Agent C.

```json
{
  "mode": "custom",
  "dimensions": ["availability"],
  "forecast_cutoff": "2024-03-31",
  "depth": "full_feature_audit",
  "features": [{"name": "GDP growth", "series_id": "A191RL1Q225SBEA",
                "observation_start": "2024-01-01", "usage": "proposed"}],
  "remediation": {"include_remediation_recommendations": true}
}
```

A model-specific plan can use a revision audit and a model specification. The request defaults to the existing evaluation plan mode. When both dimensions are selected, Lead completes the feature investigation before delegating to Agent C.

```json
{
  "mode": "custom",
  "dimensions": ["revision", "model_impact"],
  "forecast_cutoff": "2024-05-01",
  "features": [{"name": "GDP growth", "series_id": "A191RL1Q225SBEA",
                "observation_start": "2024-01-01", "usage": "proposed"}],
  "model_specification": {"prediction_task": "regression", "model_type": "XGBoost Regressor"},
  "evaluation_configuration": {"primary_metric": "rmse"},
  "remediation": {"include_remediation_recommendations": true}
}
```

A predefined inspection uses the existing predefined experiment mode. This request returns the saved matched C/D investigation. The default is the overall experiment.

```json
{
  "mode": "demo",
  "dimensions": ["model_impact"],
  "evaluation_mode": "predefined_experiment",
  "remediation": {"inspect_predefined_remediation": true, "requested_remediation_topics": ["experiment"]}
}
```

To inspect the risk-aware objective, exposure coverage, and coefficient diagnostics, use `requested_remediation_topics: ["risk_weights", "regularization"]`. Use `["validation", "feature_selection"]` for source paths, selection and training provenance. Use `["out_of_time"]` for the 2026 panel. These topics add evidence views within the same experiment mode. The saved report retains the historical panel and out-of-time coverage even for a focused request. The natural-language request “Inspect the saved Model D remediation experiment” uses the same saved investigation.

A recommendation-only request with no feature audit can still identify evidence requirements and a task-appropriate validation design.

```json
{
  "mode": "custom",
  "dimensions": ["model_impact"],
  "model_specification": {"prediction_task": "classification", "classification_subtype": "binary",
                          "model_type": "Random Forest Classifier"},
  "evaluation_configuration": {"primary_metric": "roc_auc",
                               "metric_config": {"roc_auc": {"positive_label": "event"}}},
  "remediation": {"include_remediation_recommendations": true}
}
```

The response reports `remediation.scope: "recommendation_only"`, chronological evaluation evidence requirements and, when missing, feature-level historical evidence. `remediation.experiment` and individual `observed_experiment_result` values are null. Requests for performance guarantees return the same evidence boundaries. An unsupported customer execution flag is rejected. A saved experiment with missing or changed artifacts reports `unavailable` without metric estimates.

The optional response section includes scope, model specification, applicable risk IDs, recommendation records and evidence IDs, or the saved protocol, metrics, paired comparisons, selections, forecast and target coverage, and limitations. Each recommendation has its category, affected features, model/task applicability, evidence IDs, rationale, proposed action, required inputs, mechanism, tradeoffs, validation method, and status. The four statuses are `verified_data_correction`, `candidate_model_improvement`, `experiment_validated_action`, and `insufficient_evidence`. Data correction verifies availability and vintage evidence. The experiment action records the observed direction on its matched sample. No numeric gain is attached to unvalidated modeling candidates. The continuous yield experiment cannot establish customer classification, tree model, or proprietary model performance.

The direct interfaces in `app.backend` are `inspect_remediation_capabilities`, `get_remediation_recommendations` for an existing backend audit report, `inspect_saved_remediation_experiment`, `compare_remediation_results`, and `inspect_out_of_time_validation`. Saved investigation verifies manifest and artifact hashes and validates matching saved forecast identities. It does not fetch FRED or fit a model during an application audit.

## Frozen experiment

The original Stage 3.5 baseline remains under `data/demo/`. All Stage 3.6 files are under `data/remediation/`. The protocol was recorded before the first Stage 3.6 FRED request. Its pinned SHA-256 is `312cfcacb76a9aba3c2f7ba2ba2266a47797c4b046c7467fcb20692a509edca9`. Use the adjacent protocol and checksum files to inspect the frozen configuration.

Model C is the original PIT OLS. D1 selects from all features and four leave-one-feature-out fits. D2 uses Ridge with lambdas 0.1, 1, and 10. D3 uses the same grid and alphas 0, 1, and 3. The standardized Ridge objective is SSE plus lambda times the sum of squared slope coefficients weighted by `1 + alpha * exposure`. The intercept is unpenalized and fold-constant features receive zero slopes. A centered augmented least-squares solve avoids inversion of normal equations. Alpha zero uses the same fit as D2.

Each fit estimates exposure from its eligible training rows only. It compares the transformation of the original component dates at the source origin with the same components in the fitting-cutoff snapshot. A match requires cutoff-valid component intervals. Exposure divides changed matched features by matched features. Fewer than 12 matches or less than 75 percent coverage gives null exposure and a documented neutral weight of one. Risk pair evidence includes both vintage dates, values, component intervals, retrieval timestamps, match and change counts, and evidence gaps.

Each outer origin uses at least 20 eligible training observations and three prior inner validation origins. An inner fit requires at least 16 labels available by its own fitting date and has independent scaling and exposure. Inner validation labels come from the outer fitting-date snapshot because those outcomes are then known. The best inner RMSE chooses a configuration per family and then the final D family. A tie within 1e-12 resolves by the protocol order. Archived retrospective outer forecasts do not select configurations.

Historical origins run from 2021-03-31 to 2025-09-30 and use the original saved realized outcome definitions. Those 19 outcomes were already inspected in earlier stages. The 2026 panel uses the 2026-12-06 GS10 scoring vintage only after forecasts are sealed. All tuning targets end by 2025-12-31. Released earlier 2026 labels may enter later outer training fits under the expanding procedure. This is supplementary out-of-time evidence, not evidence of significance or stable superiority. The quarter starting in October was incomplete on the scoring date and has no evaluated outcome.

The numerical comparison uses candidate minus baseline for signed differences and absolute magnitude for absolute differences. For RMSE and MAE the relative improvement fraction is baseline minus candidate divided by baseline. Undefined metrics, zero denominators and comparisons with fewer than two outcomes are explicitly handled. The equality tolerance is 1e-12. The output is descriptive.

## Reproduction and artifacts

- `fitting_inputs.json.gz` contains pinned cutoff snapshots, the release calendar, request counts, and failures and recovery records.
- `pre_scoring_forecasts.json.gz` seals 2026 forecasts and selected configurations before accessing the scoring vintage.
- `historical_results.json`, `out_of_time_results.json`, and their prediction CSVs contain the matched outcomes, all candidate metrics, observed differences, and coverage.
- `training_provenance.csv`, `inner_validation.csv`, `selected_configurations.csv`, `feature_risk_summary.csv`, `feature_risk_pairs.csv.gz`, and `coefficient_diagnostics.csv` contain fold, label, vintage, weighting, and coefficient evidence.
- `out_of_time_feature_provenance.json.gz` and `out_of_time_scoring_source.json` contain the new PIT feature inputs and dated scoring-vintage evidence.
- `remediation_manifest.json` records protected input hashes, output hashes, protocol, and validation limitations.

```sh
.venv/bin/python -m unittest discover -s tests
.venv/bin/python -m scripts.run_remediation_experiment replay
.venv/bin/python -m scripts.run_remediation_acceptance --phase new_phase
shasum -a 256 -c data/diagnostics/remediation/stage35_protected.sha256
```

The replay is offline and leaves the saved files intact. The acquisition script and the separate fit and score commands are used to generate a fresh development capture. The live acceptance runner preserves attempts under separate phase names and does not alter the Stage 3.3, 3.4, or 3.5 protocols or results.
