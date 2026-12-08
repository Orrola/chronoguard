# ChronoGuard frontend

This directory contains the local research workspace, including the HTTP integration and the Stage 4.3/4.4 product experience. See local startup and API contracts in ../evals/STAGE_4_2_API.md and the product notes in ../evals/STAGE_4_3_4_4_PRODUCT.md.

## Run locally

Use Node.js 22.13 or later in the 22.x line, or a compatible Node.js 24+ installation, and npm.

```sh
cd frontend
npm ci
npm run dev
```

Start the FastAPI service separately using the API notes. The development site is available at `http://127.0.0.1:5173/`. To serve the production build locally, use `npm run build` followed by `npm run preview` and open `http://127.0.0.1:4173/`. The combined same-origin preview is also available at `http://127.0.0.1:8000/` when FastAPI starts after the build.

## Routes and integration

- `/` presents the point-in-time workflow and both recorded evaluation cohorts.
- `/audit` hosts Model Risk Audit. Full audits have Data & Risk, Model & Evaluation, and Review & Run stages. Feature-only audits omit model execution; standalone evaluations omit feature and forecast configuration.
- `/data` searches FRED and browses the curated catalog, current and historical observation values, and recorded vintage coverage. Add to Audit transfers the selected series into the existing draft.
- `/models` redirects to `/audit?mode=evaluation` for compatibility.
- `/experiments` compares saved model metrics, target-quarter predictions and errors, candidate results, and source provenance.
- `/methodology` explains the historical information constraints and evaluation protocol.

The audit draft is held in the application for the current browser session while navigating stages and routes. A page reload resets it. Each feature keeps its own usage declaration, observation range, and vintage evidence. Local checks cover date syntax, native schedule compatibility, feature and cutoff limits, and the frozen default query budget. The backend validates compatibility and request limits when an investigation is submitted. Review & Run prepares one combined request and previews the relevant sections of the Model Risk Report.

The shared date field accepts typed ISO calendar dates and includes an English keyboard-operable calendar. Calendar arithmetic uses date-only UTC values; historical cutoff checks use the backend's America/New_York date. Report timestamps are displayed in UTC. Browser tests exercise English and Chinese browser locales in different time zones.

The workspace uses a persistent navy sidebar on desktop, a native keyboard-operable navigation dialog on narrow screens, a light workspace and report canvas, semantic status tokens, and bundled Inter and IBM Plex Mono. Model colors identify Model A/B/C/D. Text and icons communicate favorable and unfavorable observations alongside color.

`src/api/contracts.ts` and `src/api/client.ts` centralize the structured request, HTTP, report, and SSE boundary. The backend serves a curated indicator catalog, live search, series details, observation snapshots, vintage history, and model and metric settings. The workspace submits one structured request and observes the existing backend progress stream. Offline metadata is explicitly labeled. The frozen experiment charts use bundled artifact projections, and the provenance view checks the API protocol digest. Builds require no credentials and Vite environment-file loading is disabled.

## Artifact provenance

`tooling/artifacts.mjs` projects a small typed dataset from the protected artifacts through a Vite virtual module. The build reads the files below directly. No generated metrics file is checked in.

- `../data/demo/backtest_metrics.csv` and `backtest_predictions.csv` supply original A/B/C metrics and forecasts. The adapter derives MSE from saved RMSE where the original table has no MSE column.
- `../data/remediation/historical_results.json`, `historical_predictions.csv`, `out_of_time_results.json`, and `out_of_time_predictions.csv` supply D, both recorded cohorts and selection summaries.
- `../data/remediation/remediation_manifest.json` and `remediation_protocol.json` verify protected input and protocol digests. The adapter checks matched identities, actuals, and stored RMSE against projected predictions.
- `../data/diagnostics/series_metadata.csv` and `vintage_coverage.csv` supply the Data Explorer snapshot. These are series-level data. Live observation and vintage retrieval use the relative HTTP API.

Missing or inconsistent sources produce a scoped unavailable state. The 2026 target-quarter table keeps the incomplete quarter visible without scoring it. The build includes a minimal numerical projection. Full evidence files, execution records, and authenticated service details are not shipped in the browser bundle.

## Verification

```sh
npm run check:data
npm test
npm run typecheck
npm run lint
npm run build
npx playwright install chromium
npm run test:browser
```

Browser tests cover the five primary routes and the legacy redirect and 1440, 1280, 1024, 768, and 390 pixel viewports. They check chart and table behavior, local filtering, indicator transfer, per-feature draft state, mode-specific review, keyboard interactions, structured API boundaries, browser errors, and automated WCAG A/AA checks with axe. A system Chrome can be selected with `CHRONOGUARD_CHROME_PATH`. `CHRONOGUARD_PREVIEW_URL` selects an already running dev or production preview. Set `CHRONOGUARD_SCREENSHOTS` to a writable directory to save the desktop and mobile screenshots. Browser build and test output is ignored by Git. Use CHRONOGUARD_LIVE=1 to opt in to the separate live acceptance test after starting real services.
