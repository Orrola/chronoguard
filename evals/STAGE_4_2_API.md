# Stage 4.2 local API and execution

## Start the workspace

Use the existing Python 3.13 environment and Node.js 22.13+ in the 22.x line or Node.js 24+. Install dependencies from the repository root.

```sh
uv pip install --python .venv/bin/python -r requirements.txt
```

Keep `FRED_API_KEY` in the root `.env` or the server environment. Existing Google Cloud Application Default Credentials must be able to access Vertex AI. If ADC cannot infer its project, provide `GOOGLE_CLOUD_PROJECT`. The existing adapter also recognizes `GOOGLE_CLOUD_LOCATION` and `VERTEX_MODEL`. These are server-side settings. Keep access and application debug logging disabled for live customer data.

Terminal 1, repository root:

```sh
.venv/bin/python -m uvicorn app.http_api.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Terminal 2, repository root:

```sh
cd frontend
npm ci
npm run dev
```

Browse `http://127.0.0.1:5173/`. Vite proxies relative `/api` requests to port 8000 and preserves the browser host for the API origin check. Interactive API documentation is at `http://127.0.0.1:8000/docs`, and the OpenAPI contract is at `http://127.0.0.1:8000/openapi.json`. Stop each service with Control-C.

To verify a same-origin production build, run `npm run build` in `frontend/` and start the Python server after the build. Open `http://127.0.0.1:8000/`. The API serves `frontend/dist/index.html` for known SPA routes, `frontend/dist/assets/` for static assets, and the logo separately. Unknown API paths return structured errors independent of the SPA.

## Route and response contracts

All paths below are relative to `/api/v1`. Errors are JSON with `error.code`, `error.message`, and an array of `error.fields` containing `field` and `message`. Run states are `accepted`, `running`, `completed`, `partial`, `clarification_required`, or `failed`. Cancellation is unavailable.

| Method and path | Contract |
| --- | --- |
| GET /health | Process status. Makes no external calls. |
| GET /capabilities | Backend-supported modes, risk dimensions, task and metric counts, remediation capabilities, and limits. |
| GET /indicators/catalog | Verified metadata for the nine curated identifiers and status entries for unavailable items. |
| GET /indicators/search | Keyword or likely series ID, bounded `q`, `limit`, `offset`, optional exact ID resolution. |
| GET /indicators/{series_id} | Series metadata, observation coverage and recorded series vintage range. Per-observation historical availability remains unassessed. |
| GET /indicators/{series_id}/observations | Inclusive `start`, `end`, optional historical `as_of`, `limit`, `offset`. Native-frequency values are decimal strings or null. Returns realtime intervals and retrieval provenance. |
| GET /indicators/{series_id}/vintages | Recorded series vintage dates with `limit`, `offset`, and retrieval provenance. |
| GET /models/tasks | Supported tasks, targets, classification subtypes and computability. |
| GET /models/catalog | Backend model classifications, optional `prediction_task` filter. |
| GET /metrics/catalog | Backend metric definitions including direction, inputs, parameter requirements and status. |
| GET /metrics/applicable | Compatible metric definitions for a model specification expressed in query parameters. |
| POST /evaluation/validate | Typed model and evaluation objects. Returns detailed compatibility and input requirements without provider calls. |
| POST /session | Issues an HTTP-only signed browser session cookie. |
| POST /audits | Existing structured audit fields. Requires a session and an `Idempotency-Key` header. Returns HTTP 202 and a run view. |
| GET /audits/{run_id} | Owning-session run view including timing and report availability. |
| GET /audits/{run_id}/events | Owning-session SSE. Optional `after` or `Last-Event-ID`. |
| GET /audits/{run_id}/report | Owning-session structured backend report, with raw prediction arrays and private transport fields omitted. |
| GET /experiments/overview | A/B/C reference data and both frozen remediation cohorts. |
| GET /experiments/historical | Frozen 19-case historical remediation result. |
| GET /experiments/remediation | Frozen remediation protocol, evidence and validation results. |
| GET /experiments/out-of-time | Frozen supplementary 2026 results and coverage limitations. |
| GET /experiments/provenance | Verified protocol digest, source paths, generation timestamp and limitations. |

The unified frontend selects the structured dimensions, granularity, feature settings, model, metric and remediation fields. Full investigations send one request. Feature-only requests never imply model impact. Standalone evaluation requests omit FRED features and forecast schedules. The structured form accepts the existing prediction-output JSON arrays; CSV upload is reserved for Stage 4.3. Additional instructions remain subject to the frozen backend's authoritative structured-field checks. The natural-language Python entry point `app.agents.lead_agent.run_audit` remains available to trusted Python callers; there is no public natural-language HTTP submission route.

## Run lifecycle and privacy

The process accepts at most two concurrent audits by default and rejects overload instead of waiting in an unbounded queue. One session plus one idempotency key identifies a submission during retention. Reusing the key for changed input returns HTTP 409. HTTP request bodies are limited to 4 MiB and ten seconds of ingress. The backend retains its 10,000-row per-output limit, three-output limit, five-feature limit, 60-cutoff limit, and existing audit/FRED/Vertex budgets. The report size limit is 3 MiB. Process-wide FRED catalog/observation reads use four slots, a 22-second shared upstream window, at most 24 attempts per read, and a 128-entry, 60-second cache.

Configure `CHRONOGUARD_AUDIT_CONCURRENCY` (default 2), `CHRONOGUARD_AUDITS_PER_MINUTE` (6), `CHRONOGUARD_FRED_READS_PER_MINUTE` (30), and `CHRONOGUARD_RUN_TTL` (900 seconds). Up to 24 audits and 32 SSE connections fit in the local registry. Expired terminal entries are removed on requests and by a periodic sweep every ten seconds. The service stores the report, event ring, metadata, and idempotency digest in process memory. Raw submission arrays are held for execution, are not written to disk, and are not returned in reports. Reports can contain user-supplied model context and aggregate statistics until expiration. The browser keeps the latest run ID in session storage and the current configuration in memory. Cross-session status, reports and streams return HTTP 404.

A single synchronized event ring assigns stable ascending IDs to observable backend callbacks, including concurrent specialist activity. An allowlist removes prompts, tool arguments, and hidden provider payloads. The stream sends heartbeat comments every ten seconds while idle and closes after report publication or a terminal failure. Reconnecting replays retained events without creating another audit. The ring holds up to 256 records; older records can be lost when this bound is exceeded. The browser de-duplicates by event ID and checks status independently of SSE. Report measurements distinguish recorded provider calls and token counts from customer billing totals.

## Deployment boundary

The registry and signed browser sessions are process-local. Restart, replacement, or routing to another instance loses access. A future controlled Cloud Run deployment would need one worker, a single routable instance, CPU available while the audit continues after the submit response, and request timeouts that exceed the audit and SSE window. Set `CHRONOGUARD_SECURE_COOKIE=1` behind HTTPS and verify the trusted proxy preserves the original Host. A replicated deployment needs shared queue/state and authenticated session ownership. Local session isolation and global rate limits do not provide production authentication, per-tenant quotas, or abuse protection for a public endpoint.

Build the frontend before image startup. Preserve the repository-relative `data/demo/`, `data/remediation/`, `data/diagnostics/`, and `frontend/dist/` paths, and inject FRED credentials server-side. Use a workload identity with Vertex permissions. Load-test memory with up to 24 retained reports, audit concurrency, concurrent SSE clients, and NumPy/model-tool working sets. CPU, memory, upstream quota, ingress behavior, session affinity, and lifetime assumptions still require measurement on Cloud Run. No deployment is part of this stage.

## Verification

Run `.venv/bin/python -m unittest discover -s tests`. In `frontend/`, run `npm test`, `npm run typecheck`, `npm run lint`, `npm run check:data`, and `npm run build`. The Playwright workspace tests use deterministic network fixtures. The opt-in live Chrome test and the HTTP acceptance script use real services. The frozen live acceptance protocol is `evals/STAGE_4_2_ACCEPTANCE.md`, and the sanitized records are in `data/diagnostics/stage42_acceptance/`.
