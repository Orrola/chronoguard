# Stage 4.5 release readiness

The local production build passed all three frozen journeys after one recheck of each audit. It is ready for an authorized Stage 4.6 smoke deployment to a restricted course-project service. Full audit completion remains sensitive to provider behavior and specialist budgets. Cloud Run itself has not been verified.

## Acceptance results

| Journey and attempt | Browser outcome | Browser seconds | Vertex model calls | FRED HTTP requests | Reported tokens |
| --- | --- | ---: | ---: | ---: | ---: |
| J01 initial | Test instrumentation failed after the completed report arrived | 45.3 | 9 | 10 | 11,260 |
| J01 recheck | Passed, completed | 39.7 | 6 | 10 | 7,088 |
| J02 initial | Test instrumentation failed after a partial report arrived | 30.0 | 14 | 29 | 26,388 |
| J02 recheck | Passed, completed | 109.9 | 13 | 27 | 17,841 |
| J03 initial | Passed, frozen artifact display with no audit POST | 1.3 | 0 | 0 | 0 |

The browser test initially matched an SSE URL without its cursor query string. It was corrected to match the pathname. The first J02 also exhausted the Availability Auditor's tool budget and displayed candidate improvements without verified corrections. The one recheck used the frozen configuration and existing budgets, recorded three verified data corrections and six candidate model improvements, and kept all customer performance metrics empty. The review showed the two temporal specialists dispatching in parallel, Lead review, and then Model Impact dispatch.

J01 returned GDP Q1 2024 as ineligible at 2024-03-31 for proposed usage. ALFRED recorded the first release on 2024-04-25. At the same cutoff, the GDP observation dated 2023-10-01 had an archived value of 3.4 percent change from the preceding period. The matching evidence link expanded its row and both downloads retained the relevant evidence. J03 confirmed the 9.60% lower historical RMSE on 19 matched forecasts and the 0.41% higher 2026 RMSE on three matched forecasts. The fourth 2026 quarter has no score. The saved diagnostics include feature exposure, vintage lineage, ablation and coefficient diagnostics, and distinguish the selected procedure from fixed D1, D2 and D3 comparisons.

Sanitized attempt records are in `data/diagnostics/stage45_acceptance/`. Each includes the frozen acceptance protocol digest. Browser times are elapsed locally. Provider counts are the audit report's recorded counts and exclude ancillary metadata fetched while configuring the form. Tokens are reported usage totals, not a billing estimate.

## Regression, isolation and artifact integrity

The offline suites passed 216 Python tests, 13 Node tests and 19 deterministic Chromium tests. TypeScript, ESLint, production build, experiment projection and Python dependency compatibility checks passed. New coverage verifies binary classification metrics and response privacy, the 256-event replay bound and 900-second expiry, and Chromium EventSource reconnection against a local HTTP fixture. Chromium sent `Last-Event-ID: 2`, suppressed a duplicate event and submitted zero audit POST requests.

Existing checks cover request deduplication and conflicts, cross-session report isolation, request size and row limits, concurrency, sanitized errors, raw-array omission from SSE and public reports, CSV formula escaping, and recoverable form and report states. Source and product verification used the ordinary Uvicorn entry point with request access logging disabled. The application retains active runs and completed reports in process memory. The same-origin browser uses a signed, HttpOnly, SameSite Strict session cookie to isolate access. A public visitor can still obtain a session and consume shared audit starts, provider quota, or open stream capacity. Treat the first cloud deployment as an access-restricted demo, and keep input and response bodies out of infrastructure logs.

All 219 baseline files matched their recorded hashes, including the protected research artifacts, historical acceptance records and protected local documents. The frozen remediation protocol SHA-256 is `312cfcacb76a9aba3c2f7ba2ba2266a47797c4b046c7467fcb20692a509edca9`. The browser confirmed agreement between API provenance and the bundle. A targeted credential scan found no matches in source, production bundles, sanitized run records or the example environment file. The actual environment file, local credentials, local agent instructions, virtual environment and caches are ignored.

## Proposed Cloud Run settings

| Area | Initial configuration |
| --- | --- |
| Build | Use Python 3.13 and install from `requirements.txt`. Build the frontend with Node 22 using `npm ci` and `npm run build` from `frontend/`. Keep `frontend/dist/` at its repository-relative path in the image. |
| Runtime evidence | Include application code, `data/demo/`, `data/remediation/` and saved indicator diagnostics under `data/diagnostics/`, keeping their relative paths. Frontend bundling also verifies frozen sources. Historical acceptance records are release evidence and need no public static route. |
| Entrypoint | `uvicorn app.http_api.main:app --host 0.0.0.0 --port "$PORT" --workers 1 --no-access-log`. Cloud Run injects `PORT`. Set `CHRONOGUARD_SECURE_COOKIE=1`. |
| Capacity | One serving instance and one worker. Use service-level maximum instances of one, minimum instances of one during the controlled demo, a single serving revision, 1 vCPU, 1 GiB memory, container request concurrency of eight and 300 seconds of request timeout. |
| Background execution | Use instance-based billing to give audit threads CPU after the submission request returns, including when a browser disconnects. Verify hosted SSE delivery and resumption through the Cloud Run proxy. |
| Provider configuration | Supply `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION=global` and, if required, `VERTEX_MODEL=gemini-3.5-flash`. Enable Vertex AI and verify that the attached service account can invoke the model through ADC. Inject a pinned Secret Manager version as `FRED_API_KEY`, granting the service account access to that secret. |
| Application bounds | Retain audit concurrency of two, six audit starts per minute, 30 live indicator read requests per minute and a 900-second run TTL. The registry has a 24-run capacity, a 256-event ring per run and a 3 MiB report limit. Uploads are limited to 4 MiB and 10,000 prediction rows per output. |

The production API served static assets and all known SPA paths on direct navigation. Unknown browser paths returned the frontend 404 page, unknown API paths returned JSON 404, and the environment file path returned 404. Health checks leave provider services unprobed.

Recycling, scaling or a revision switch discards the in-memory session signing key, audit state, event cursor history and reports. Cloud Run can temporarily exceed configured maximum instances. Session affinity is best effort and cannot preserve a run across instance replacement. Open SSE connections use request concurrency, so two audits and their streaming clients still need capacity for status and report requests. Drain in-flight audits and retrieve reports before changing traffic. Verify an authenticated HTTPS session, direct SPA links, saved protocol parity, actual ADC and FRED calls, and reconnect behavior as part of Stage 4.6. Reserve a higher-concurrency or publicly writable release for a design with authentication, durable state and abuse controls.

- [Container runtime contract](https://docs.cloud.google.com/run/docs/container-contract)
- [Instance-based billing and background processing](https://docs.cloud.google.com/run/docs/configuring/billing-settings)
- [Maximum instances and temporary overages](https://docs.cloud.google.com/run/docs/configuring/max-instances)
- [Request timeouts](https://docs.cloud.google.com/run/docs/configuring/request-timeout)
- [Session affinity and routing](https://docs.cloud.google.com/run/docs/configuring/session-affinity)
- [Cloud Run service identity and ADC](https://docs.cloud.google.com/run/docs/securing/service-identity)
- [Secret Manager integration](https://docs.cloud.google.com/run/docs/configuring/services/secrets)
