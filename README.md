# ChronoGuard

ChronoGuard is an agentic AI research assistant for improving the reliability of financial time-series models. It helps quantitative data scientists and financial researchers reconstruct what was knowable at a forecast cutoff, identify temporal data leakage, and decide which data corrections or model changes to test.

**[Open the deployed application](https://chronoguard-git-rzllpy2gea-ew.a.run.app)**

Sign in with a Columbia Google account that has been granted access through Google Cloud Identity-Aware Proxy (IAP).

## Why historical timing matters

An observation period tells you what a number describes. Its publication date tells you when a forecaster could first have used it. For example, a March inflation observation can appear in today's historical dataset even though it was published in April and was unavailable to a model forecasting on March 31. A later revision can also change a value that was already published. A data vintage records the values available as of a particular date.

Using a release or revision that arrived after a forecast cutoff can give a backtest information that would have been unavailable in practice. This makes it hard to tell whether a favorable error metric reflects genuine predictive performance or an unrealistic information advantage. ChronoGuard uses archived vintages to identify historically eligible inputs, then helps researchers design a fair comparison on matched forecast dates and outcomes. [ALFRED and FRED real-time periods](https://fred.stlouisfed.org/docs/api/fred/realtime_period.html), [Croushore and Stark (2001)](https://www.sciencedirect.com/science/article/pii/S0304407601000720).

## What you can do

- Check whether an economic observation was available by a forecast cutoff. When the archive supports it, verify an earlier observation as a replacement and see what timeliness you would give up.
- Compare historical vintages and check whether a reported feature value or vintage could have been used at the stated cutoff.
- Relate verified temporal risks to the specified model and prediction objective. Review separately labeled data corrections, candidate model changes, and the tests needed to evaluate those changes.
- Design a chronological model evaluation. When you supply suitable prediction outputs and observed outcomes, compute supported metrics or compare matched prediction sets. Model training stays in your own workflow.
- Trace findings back to dates, values, and source evidence. Download the report as JSON and applicable feature, metric, or comparison tables as CSV.

## Product workspace

| Page | What to do there |
| --- | --- |
| **Overview** | Learn what a model risk investigation can establish and open the audit workspace. |
| **Model Risk Audit** | Start with a research question or select **Configure Manually** to enter structured inputs. Follow live execution, answer clarifying questions, and review the report preview. Use **Expand report** to open the full report and its evidence and exports. **Recent Investigations** provides temporary history within the current browser session. |
| **Data Explorer** | Search economic series and inspect metadata, observations, and vintage dates. |
| **Experiment Lab** | Compare saved research results under different historical information constraints. |
| **Methodology** | Review how ChronoGuard interprets temporal risk, uses evidence, and distinguishes verified results from proposals. |

## Example investigations

For each example, open **Model Risk Audit → New Investigation**, paste the prompt into **Research question**, and select **Start an Investigation**. Wait for the report preview, then open the supporting evidence or expand the report. These examples list the key findings recorded in acceptance testing. Wording and execution time can vary.

### 1. Feature availability

**Objective.** Determine whether March CPI could be used at a March 31 cutoff and find an eligible alternative.

> Was the March 2024 CPI observation (CPIAUCSL) available on March 31, 2024? If not, identify a historically available alternative.

**Expected result.** March CPI was unavailable at the cutoff. Its first recorded release was April 10. The March 31 vintage contains an eligible February CPI observation of **311.054** (1982–1984 = 100). The alternative gives up one month of observation timeliness. This demonstrates a feature-only audit with an evidence-backed replacement.

### 2. Data revision

**Objective.** Check whether a GDP vintage reported as used could have been known when the forecast was made.

> I used the June 1, 2024 vintage of Q1 2024 real GDP growth, with a value of 1.3%, in a forecast made on May 1, 2024. Was this valid?

**Expected result.** The May 1 snapshot had **1.6%** for Q1 GDP growth. The reported June 1 vintage contained **1.3%** and came after the forecast cutoff. Given the reported use, the report should identify temporal leakage and show both vintage values. This demonstrates how a later revision can introduce leakage even when the original observation was already available.

### 3. Integrated model reliability

**Objective.** Assess GDP and CPI timing risks for an XGBoost regression and design a follow-up evaluation.

> Check publication lag and data revisions for A191RL1Q225SBEA observation date 2024-01-01 and CPIAUCSL observation date 2024-03-01 at forecast cutoff 2024-03-31. Plan an XGBoost regression evaluation for next-quarter Treasury yield using RMSE and MAE and recommend improvements.

**Expected result.** Both requested observations were unavailable on March 31. The report should verify eligible earlier observations for Q4 2023 GDP growth and February 2024 CPI. It should explain that a revision difference cannot be quantified for an observation without a cutoff value. Look for an XGBoost-specific explanation of the risk, distinct data corrections and candidate model changes, and a chronological comparison plan using **RMSE and MAE**. This demonstrates how the historical findings inform modeling decisions. Measured model errors require supplied prediction outputs.

## Experiment Lab

The lab compares predefined Treasury-yield forecasting experiments using latest-vintage data, publication-lag adjustments, and point-in-time data. It also shows a risk-aware remediation variant and a separate out-of-time check. These saved experiments illustrate how results can change with the information environment and model specification. The results describe the predefined forecasts and sample, and their usefulness for another model must be tested separately. The application's **Methodology** page and the [Technical Design Document](./DESIGN.md) describe the experiment and its limitations.

## Technical design and course concepts

See the [Technical Design Document](./DESIGN.md) for the architecture, evaluation, token costs, product metrics, and risks. The [frozen evaluation protocol](./evals/PROTOCOL.md) defines the development benchmark.

| Course concept | Implementation |
| --- | --- |
| Agent architecture and dynamic routing | [Lead agent](./app/agents/lead_agent.py), [conversational scope resolution](./app/http_api/conversations.py) |
| Agent as Tool and parallel fan-out | [Lead tool dispatch](./app/agents/lead_agent.py), [specialist orchestration](./app/agents/orchestrator.py) |
| Structured outputs and deterministic verification | [Tool runtime](./app/agents/runtime.py), [model analysis submission and validation](./app/agents/model_impact_agent.py) |
| RunContext and session state | [RunContext](./app/agents/context.py), [run registry](./app/http_api/runs.py) |
| Task Contract, evidence, and guardrails | [Task Contract](./app/audit/task_contract.py), [evidence store](./app/audit/evidence.py), [report validation](./app/agents/report.py) |
| Evaluation-driven optimization | [Frozen cases](./evals/cases.json), [evaluator](./evals/evaluator.py), [evaluation runner](./evals/runner.py) |

## Limitations and references

Historical coverage varies by series and date. Missing archival evidence can leave availability or revision exposure unresolved. Verified eligibility establishes what a forecaster could have used. Predictive usefulness requires a separate evaluation. Session history and reports can expire, so export findings you need to retain. See the [Technical Design Document](./DESIGN.md) for details.

- Croushore, D., and Stark, T. (2001). “A real-time data set for macroeconomists.” *Journal of Econometrics*, 105(1), 111–130. [Publisher record](https://www.sciencedirect.com/science/article/pii/S0304407601000720).
- Federal Reserve Bank of St. Louis. [FRED](https://fred.stlouisfed.org/), [ALFRED](https://alfred.stlouisfed.org/), and [FRED API real-time periods](https://fred.stlouisfed.org/docs/api/fred/realtime_period.html).
