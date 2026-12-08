# Stage 4.3 and 4.4 bounded product acceptance

Freeze before executing live cases. Use localhost and the existing FRED and Vertex ADC configuration. Run each case at most once initially. A single recheck is allowed for an observed integration defect or upstream interruption. Record the initial result, any recheck, the reason, actual events, recorded provider calls and tokens, FRED requests, and duration. Persist only sanitized acceptance summaries and public-data screenshots.

| Case | Pass condition |
| --- | --- |
| P01 | In Chrome, perform a real monthly historical feature audit on UNRATE from 2024-01-01 through 2024-03-01, using a 15-day offset, availability and revision, and the latest comparison vintage. Verify a completed schedule, native observation dates, evidence navigation, and actual JSON/feature CSV downloads. |
| P02 | In Chrome, submit one full audit request for proposed GDP use on 2024-04-01 at cutoff 2024-06-30, availability and revision, full feature depth, a continuous RMSE evaluation plan, and remediation recommendations. Verify observed A/B/C dispatch and one report with no computed customer performance. |
| P03 | Upload a regression fixture with actual values 1, 2, 3 and predictions 1, 3, 2. Map CSV columns and verify three observations, MSE 2/3, RMSE sqrt(2/3), and a metric CSV downloaded from the submitted investigation. The fixture is not a trained model. |
| P04 | Upload two regression fixtures with the same three identities and actuals in different row orders. Compare Naive (perfect predictions) and Point-in-time (one-unit errors), both under the same declared target and units. Verify signed RMSE difference -1, descriptive-only scope, no controlled risk attribution, and comparison CSV. |
| P05 | Inspect the frozen experiment browser views and compare their values with the protected artifacts. Verify feature revision/ablation/coefficient diagnostics, saved D selection and hyperparameters, the historical 19-row improvement, and the three-row adverse 2026 result with Q4 unscored. |
| P06 | Introduce an invalid/duplicate CSV identity and correct it, and verify an incompatible metric fails without an accepted run. Preserve configuration through recovery. |
