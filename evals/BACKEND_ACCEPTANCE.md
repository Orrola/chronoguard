# ChronoGuard Stage 3.4 backend contract

Use the structured entry points in `app.backend`. `run_structured_audit(payload, backend, **options)` accepts a JSON object and returns a JSON-compatible audit report. `request_from_json(payload)` constructs the typed request. Malformed JSON fields raise `ValueError`; a well-formed request that cannot be investigated returns a report with `status: "clarification_required"`. The existing `run_audit(text, backend, **options)` entry point returns the audit result and execution context.

## Structured input

This request investigates GDP publication timing at quarter end.

```json
{
  "mode": "custom",
  "granularity": "single_cutoff",
  "dimensions": ["availability"],
  "depth": "full_feature_audit",
  "forecast_cutoff": "2024-03-31",
  "features": [
    {
      "name": "Real GDP Growth",
      "series_id": "A191RL1Q225SBEA",
      "measurement": "real_gdp_growth",
      "observation_start": "2024-01-01",
      "usage": "proposed"
    }
  ]
}
```

Single-cutoff observations use exact FRED dates. Omit `observation_end` for a single date. A custom feature can declare `proposed`, `reported`, or `unspecified`. Reported usage can include `actual_vintage` and dated `actual_values` such as `[{"observation_date":"2024-01-01","value":"1.3"}]`. Revision comparisons default to latest data and accept an explicit `comparison_vintage`. Optional `instructions` can focus an investigation within the structured scope. Submit series, dates, requested dimensions, and reported usage as structured fields.

This request investigates a shared quarterly schedule.

```json
{
  "mode": "custom",
  "granularity": "historical_schedule",
  "dimensions": ["availability", "revision"],
  "depth": "quick_check",
  "schedule": {
    "start_period": "2023-10-01",
    "end_period": "2024-04-01",
    "frequency": "quarterly",
    "offset_days": 45
  },
  "features": [
    {
      "name": "Real GDP Growth",
      "series_id": "A191RL1Q225SBEA",
      "usage": "proposed"
    }
  ]
}
```

Schedule bounds are inclusive native period-start dates. Each row identifies a series, a feature index, an observation date, a calendar reference period and its cutoff. Monthly and quarterly custom indicators must match the schedule frequency. The scheduled mapping assumes standard FRED calendar period-start dates. Unusual observation-date conventions require independent validation. Existing quarterly demo transformations apply within `demo` mode. Use `model_impact` in that mode for the saved OLS experiment. A model-impact-only request may omit the features and cutoff.

## Report

The following abridged response uses values observed during live case A01. Use `evidence_registry` to inspect the records referenced in the original report.

```json
{
  "status": "completed",
  "forecast_cutoff": "2024-03-31",
  "features": [
    {
      "feature_index": 0,
      "historical_availability": "not_fully_available",
      "feature_eligibility": "not_eligible_for_examined_dates",
      "usage_status_by_dimension": {
        "availability": "POTENTIAL_RISK",
        "revision": "not_assessed"
      },
      "publication_lag": [
        {
          "observation_date": "2024-01-01",
          "reference_end": "2024-03-31",
          "first_recorded_release": "2024-04-25",
          "first_recorded_lag_days": 25
        }
      ]
    }
  ]
}
```

The complete response includes `run_id`, `configuration`, `resolved_indicators`, independent `features[].risks` records, `risk_registry`, `evidence_ids`, `evidence_registry`, `limitations`, `clarification`, and `execution`. Historical reports additionally contain the generated `schedule`, per-specialist `historical_results` with rows and per-feature statistics, and `unexamined` schedule identities by specialist. Single-cutoff alternatives and vintage recommendations appear under each feature. Historical alternatives and recommended versions appear on the corresponding schedule rows. Dates serialize as ISO strings. Economic decimals serialize as strings. Numeric statistics computed by the saved experiment retain native JSON numbers.

R01 is publication lag. R02 is data revision. The registry fixes both definitions and their model-pair mappings. The status `not_assessed` identifies an unexamined dimension. Execution status is independent from risk status, feature eligibility, and revision exposure.

Availability rate divides valid cutoff values by rows with ascertainable availability, including explicit missing values in that denominator. Evidence coverage divides ascertainable rows by requested rows. First-recorded lag is measured from calendar period end. P95 uses nearest rank. Revision and directional rates divide by matched pairs. Endpoint comparisons cannot enumerate intermediate revision events. Earlier-observation recommendations use a bounded lookback of approximately one year. Archive bounds and first recorded releases describe what can be verified from ALFRED.

Revision statistics use requested rows as the denominator for three distinct rates. `archive_query_coverage_rate` counts successful cutoff snapshot lookups, including an empty response. `archive_coverage_rate` counts ascertainable historical observations, including explicit missing values. `comparison_coverage_rate` counts matched numerical vintage pairs. An empty denominator produces null. Unknown availability and unexamined rows are reported separately.

Historical risk records distinguish whole-request `status` from `examined_status` and list unexamined, unresolved, and verified-safe schedule identities. Incomplete work preserves supported confirmed and potential risk findings. A whole-request safe status requires completed work and sufficient evidence for all requested pairs and applicable dimensions.

A reported snapshot dated after the cutoff requires corroborating recorded version intervals for a confirmed R02 finding. An interval already valid by the cutoff can support safe use. A value that reappears after the cutoff remains ambiguous when the reported snapshot cannot distinguish it from an earlier occurrence of the same value. A comparison vintage dated by the cutoff can show a numerical difference without showing exposure to a future revision.

## Catalog and execution limits

With the existing `FredClient`, use `list_indicator_catalog`, `search_indicators`, `resolve_indicator`, `get_indicator_coverage`, and `list_observation_periods`. Search by series ID or text. Search pages allow 25 results, or five with vintage lookup. Date choices return exact observed dates in a window of at most 366 days and paginate up to 100 rows per result. The coverage response separates current observation bounds from series-level archives. Cutoff-specific availability requires an audit. Use `validate_audit_request`, `generate_forecast_schedule`, and `estimate_investigation_size` to prepare an investigation.

The default historical profile allows at most five features, 60 cutoffs, an offset of zero to 60 calendar days, 120 aggregate FRED HTTP requests, and a 125-second run. Preflight estimates cost, including possible observation-level revision history for reported later vintages, and can reject a request within the structural limits. Resolution, paging, retries, and specialist calls count toward the shared historical HTTP limit. The historical tool reserves eight seconds of its specialist deadline for reporting, and the specialist deadline leaves one second for the Lead to collect its result. HTTP retry delays respect the reserved deadline. A/B use the same schedule and may execute concurrently in independent HTTP sessions. Identical verified reads are shared across sessions within one run. Both specialists use a bounded batch tool and each invocation uses one model session. Default execution limits are 15 Lead rounds, seven rounds and six investigation tools per specialist, 55 charged tools per run, five specialist invocations, and two targeted follow-ups.

Agent C recomputes metrics and diagnostics from the saved General Edition experiment, including its 19 common forecast cutoffs and 57 stored predictions. Quantitative model assessment applies to that experiment. Customer-specific data pipelines, feature transformations, model fitting, and broader leakage categories are outside this backend contract.

## Verification commands

```sh
.venv/bin/python -m unittest discover -s tests
.venv/bin/python -m scripts.run_backend_acceptance --phase new_phase --catalog --jobs 1
shasum -a 256 -c data/diagnostics/backend_acceptance/protected_before.sha256
```

Live acceptance requires the existing FRED key and Vertex AI ADC. Use a new phase name for independent repeat runs. Each phase preserves completed cases when resumed. See `acceptance_cases.json` and `acceptance_evaluator.py` for the Stage 3.4 criteria and `data/diagnostics/backend_acceptance/` for observed results.
