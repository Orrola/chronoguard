# Stage 4.3 and 4.4 product verification notes

## Browser workflows

The existing three Model Risk Audit modes, shared date controls, five navigation destinations, and same-origin API remain in place. A full audit posts one structured request. Feature-only work omits model execution. Standalone evaluation keeps economic series and forecast schedules out of the request.

The indicator picker searches FRED on explicit submission. Selected search results are verified with the existing series metadata endpoint before entry. The form retains its draft during Data Explorer inspection and applies independent date, reported-value, and vintage settings per series. Historical native frequency and default query-budget checks use the existing backend constraints.

The browser parses CSV files locally, provides an editable mapping and a three-record preview, and serializes mapped fields only. One supplied dataset or two to three distinct temporal variants can use the frozen engine. The 10,000-row and 4 MiB limits apply. Binary CSV class labels are sent as strings with explicit positive-class configuration. Forecast comparisons preserve cutoff dates and require aligned complete identity sets. Raw CSV data and model drafts are held in browser memory, and the authenticated server report is retained under the existing run policy. Only the run ID enters session storage. Use public or synthetic CSV inputs in the course deployment.

The report uses DOM sections for actual scope, availability, revision comparisons and schedule statistics, model readiness and metric results, remediation validation status, limitations, evidence, and execution usage. Evidence links expand the referenced row. Report JSON downloads the sanitized server response; separate CSV exports cover returned feature evidence, computed metrics, matched comparisons, and selected frozen experiment cohort metrics. CSV strings that may be interpreted as spreadsheet formulas are escaped. Feature exports describe audit evidence and coverage.

## Observable events

The only Python adapter change is the Stage 4.2 SSE allowlist in `app/http_api/runs.py`. It now forwards the existing `historical_progress`, `evidence_collected`, and `provider_retry` callbacks with explicit safe fields. The backend already emitted those callbacks. Stable event IDs, reconnect, session access, execution budgets, concurrency, and registry limits are preserved. No agent prompts, statistical code, evidence guards or frozen results were changed.

The browser shows current specialist states, actual progress checkpoints, tool activity, evidence references, elapsed time and terminal status. It resumes through the existing EventSource lifecycle and does not submit again on disconnect. No cancellation action is exposed. A deployment remains subject to the single-process and Cloud Run constraints in `evals/STAGE_4_2_API.md`.

## Frozen research diagnostics

The build adapter projects verified feature exposure, A/B/C feature lineage, fixed feature ablation metrics, coefficient diagnostics, and selected configuration rows from `data/demo/` and `data/remediation/`. The diagnostics are loaded with Experiment Lab instead of the initial route bundle. The interface exposes the saved Ridge objective, risk weighting rule, neutral fallback and inner selection procedure. All values and limits come from the protected files. No training or model selection runs at page load.

## Verification

Run the existing Python and frontend checks, plus the browser regressions. The opt-in `frontend/tests/live-stage44.spec.ts` verifies the six frozen live cases using the setup described in `evals/STAGE_4_2_API.md`. To run against the local combined build:

```sh
cd frontend
CHRONOGUARD_PREVIEW_URL=http://127.0.0.1:8000 CHRONOGUARD_STAGE44_LIVE=1 CHRONOGUARD_STAGE44_OUTPUT=../data/diagnostics/stage44_acceptance CHRONOGUARD_SCREENSHOTS=/tmp/chronoguard-stage44-live npm run test:browser -- tests/live-stage44.spec.ts --workers 1
```

Screenshots and temporary test output stay outside the protected evidence baseline. Acceptance uses deterministic test CSV inputs and public FRED data. Customer model training, full production authentication, cancellation, and PDF export are outside this stage.
