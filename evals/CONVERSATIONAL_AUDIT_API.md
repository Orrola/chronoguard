# Conversational audit API

The browser defaults to the research conversation at \`/audit\`. Existing URLs with \`mode\`, \`stage\` or \`feature\` query parameters open manual configuration. The original structured \`POST /api/v1/audits\` and existing cookie, SSE and report contracts remain valid.

## Starting and continuing a conversation

After \`POST /api/v1/session\`, send \`POST /api/v1/audits/conversation\` with JSON and the same \`Idempotency-Key\` requirements as a structured run. The body takes:

| Field | Contract |
| --- | --- |
| \`message\` | Nonblank research objective or clarification answer, at most 2,400 characters. |
| \`previous_run_id\` | Optional 32-character hexadecimal ID from a terminal conversation turn in this session. A completed scope requires an explicit \`Correction:\` message. A new objective omits this field. |
| \`prediction_outputs\` | Optional array of up to three mapped prediction outputs. It uses the existing prediction schema and row limit. Send it only when the user chooses to attach mapped CSV data. Reattach it on continuation if needed. |

The endpoint returns the existing \`202 RunView\`. The client reads \`GET /api/v1/audits/{run_id}\`, reconnects through \`GET /api/v1/audits/{run_id}/events\` with event IDs, and fetches \`GET /api/v1/audits/{run_id}/report\`. The previous turn has one accepted continuation. An identical idempotent retry returns the previously issued run ID, while a competing continuation returns \`409\`. Missing, expired and other-session parents return \`404\`.

The report adds an optional \`conversation\` object. It contains \`configuration\` (structured audit fields or partial scope without raw prediction arrays), \`defaults\` (field names for applied defaults), \`turn\` (one-based), \`question\` (null or an object with \`field\` and \`text\`), \`can_continue\`, \`validation_message\` and \`series_options\` (public FRED metadata for disambiguation). A clarification report has status \`clarification_required\` and uses the same retrieval and terminal event as an audit report. It does not dispatch specialists. Complete requests automatically proceed to verified audit execution.

## Execution and privacy

The existing Lead runtime resolves a compact scope, then the existing structured schema and preflight verify dates, indicators, schedules, evaluation compatibility and evidence requirements. The existing orchestrator dispatches the accepted roles without a second Lead planning call. When both temporal risks are requested they run in parallel, and their observable review precedes model evaluation or remediation. The original manual application can still use the model-driven structured routing workflow. Event payloads contain allowlisted public execution fields. Private prediction arrays are passed only to established deterministic evaluation tools and omitted from reports, planner input and SSE. Unverified or missing results cannot become numerical customer performance claims.

Conversation state shares run retention, capacity and access controls. By default the process retains up to 24 runs and expires terminal runs after 900 seconds. A conversation has at most four turns, at most 7,200 characters of objective plus answers, and at most 16 KiB of structured scope. One planning session per turn uses at most five provider rounds and two FRED search calls, with a 32-second planning deadline. Specialist execution keeps the remaining audit deadline and existing tool budgets. Prediction uploads use the existing 4 MiB body and 10,000-row-per-output limits. A restart discards conversation state and the cookie signing key.

Existing evidence can be reviewed directly from the completion summary and structured report. Arbitrary prose follow-up explanations from saved evidence are outside this iteration. Use an explicit correction for changes to the validated scope, or begin a separate investigation for a different objective. CSV mapping and advanced model, schedule and vintage settings remain available in manual configuration.

## Explicit failure recovery

A user can deliberately submit \`retry: true\` with the failed \`previous_run_id\` and a nonempty \`message\` to the same conversational endpoint. The server uses the original research objective and answers rather than the replacement message. An already verified structured scope is reused and revalidated without another Lead planning call. An unresolved scope may need to be planned again. Attach mapped predictions again if the resolved evaluation required them. Retry creates a new run using the same admission, session isolation, idempotency, and request budgets. A competing retry for the same failed run is rejected. Provider retry limits are independent of this user action.

Terminal reports may include \`execution_issue\`: \`provider_timeout\` comes from recorded Vertex timeout diagnostics, \`data_retrieval\` identifies recorded FRED failures, \`insufficient_evidence\` identifies that terminal evidence outcome, and \`scope_validation\` identifies unresolved input validation. Missing issue codes do not establish a provider timeout. Structured scope validation is shown separately from historical evidence coverage.

The execution diagram reads the SSE allowlist. Scope validation and dispatch determine requested roles. Specialist starts, finishes and retry events drive agent activity. The parallel lane requires a recorded parallel dispatch for both temporal specialists. Lead review, terminal status and report availability are rendered from their own events. Historical checkpoints count observation checks processed, while report coverage uses the backend's assessed, unavailable, unresolved and unexamined counts. Replaying a stream does not create a new audit.

Explicit publication-only or revision-only instructions constrain the corresponding conversational roles when their meaning is clear. Known metric abbreviations and supported aliases are normalized to registered metric IDs before validation. Unknown names remain subject to the existing metric checks.
