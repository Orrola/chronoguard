## 1. User Story

As a quantitative data scientist, I aim to quickly identify relevant economic features and assess the impact of time-series data leaks on the performance of predictive models, in order to produce more reliable results.


## 2. Design

### 2.1 Background

ChronoGuard is a time-series data leakage audit tool for financial modeling, primarily designed to address two risks: R01 (publication delay), where observed values are unavailable at the forecast cutoff date; and R02 (data revisions), where a specific version of the data is unavailable at that cutoff date.  
The current version supports auditing publicly available economic indicators, recommends historically valid observations and years, and analyzes predefined forecasting experiments. In the future, by integrating client data, feature generation processes, historical source information, and model configurations, the tool will support customized leakage audits and controlled experiments tailored to specific clients.

### 2.2 Input & Output

The system primarily accepts structured input to define the audit scope and forecast conditions, while also supporting optional natural language commands, and the agent outputs a structured and evidence-grounded audit report.

**Input**

| Field | Requirement | Description |
|---|---|---|
| Audit Mode | Required | Custom audit or predefined experiment |
| Economic Indicators | Required for feature audits | Selected from a verified catalog or dynamic FRED search |
| Audit Granularity | Required for feature audits | Single cutoff or historical schedule |
| Observation Period | Conditional | Requested observation date or historical period range |
| Forecast Cutoff | Conditional | Historical prediction date for single-cutoff audits |
| Forecast Schedule | Conditional | Monthly or quarterly frequency and period-end offset |
| Audit Dimensions | Required | Availability, revision, or predefined model impact |
| Investigation Depth | Optional | Quick check or full feature audit |
| Feature Usage | Optional | Proposed, reported, or unspecified |
| Reported Value and Vintage | Optional | Evidence supporting actual feature usage |
| Comparison Vintage | Optional | Alternative version for revision comparison |
| Additional Instructions | Optional | Natural-language investigation requirements |

**Output**

| Component | Description |
|---|---|
| Feature Availability | Historical availability and publication lag |
| Feature Eligibility | Eligibility under the specified forecast conditions |
| Risk Assessment | Independent R01 and R02 findings |
| Historical Statistics | Availability rates, lag distributions, and vintage differences |
| Model Impact | Performance and model diagnostics from the predefined experiment |
| Recommendations | Eligible observation periods and historical vintages |
| Supporting Evidence | Data sources, provenance, coverage, and limitations |

When the data version actually used by the user is unavailable, the system reports only potential risks and does not directly conclude that a data leak has occurred in the model.


### 2.3 Agent Architecture

ChronoGuard is a multi-agent architecture with one Lead and three Specialists, powered by Gemini through Vertex AI. The agents determine what to investigate, while deterministic Python tools retrieve data, calculate statistics, and validate findings.

```
Structured Input / Natural Language
                 |
                 v
            Lead Agent
     (Understanding & Routing)
                 |
        +--------+--------+
        |                 |
     Agent A           Agent B
  Availability        Revision
        |                 |
        +--------+--------+
                 |
           Lead Review <----+
                 |          |
        Evidence sufficient?
           /           \    |
         Yes            No--+
           |        Targeted Follow-up
           v
    Model impact requested?
         /       \
       Yes        No
        |          |
     Agent C       |
   Model Impact    |
        |          |
        +----+-----+
             |
     Evidence Validation
             |
      Final Audit Report

Shared across agents:
RunContext / Evidence Store / Risk Registry

Alternative route:
Model-impact-only request -> Lead -> Agent C
```

#### Lead Agent

Identify structured content in user input, verify the scope, resolve metrics as needed, select experts, review the adequacy of evidence, and request targeted follow-up actions. Ensure the authority of structured fields.

#### Agent A — Availability Auditor

Query historical data and the release status of initial records to determine whether they qualify as observations; calculate the lag time from the end of the period to the release date, and recommend earlier observations that meet the criteria. Historical scheduling information provides availability rates, evidence coverage, and lag distributions.

#### Agent B — Revision Auditor

Responsible for retrieving and comparing different historical versions of the same economic indicator, analyzing the frequency of data revisions, the magnitude of revisions, and potential future risks of information leakage.

Main Tools:

- Historical Vintage Retrieval
- Revision Frequency Calculation
- Revision Magnitude Calculation

#### Agent C — Model Impact Analyst

Based on the findings from the first two agents, and given sufficient data and model configurations, construct different historical data environments, invoke model training and evaluation tools, and quantify the potential impact of data leakage on model performance.

Main Tools：

- Dataset Reconstruction
- OLS Model Training
- Model Performance Comparison
- Feature Contribution Analysis（可选）


### 2.4 Data Environment (READ / WRITE)

The current system uses FRED and ALFRED as its open data environments.

FRED is used to obtain the latest versions of economic data, while ALFRED is used to reconstruct the versions of data available at historical forecast points.

READ:

- User's model specification
- FRED series metadata
- Latest economic observations
- ALFRED historical vintages
- Historical release records
- Previous audit findings
- Model evaluation results

WRITE:

- Structured model specification
- Audit plan
- Feature eligibility report
- Reconstructed datasets
- Experiment results
- Shared state and evidence store
- Final audit report

The system does not modify external databases or users' original models. All write operations occur within the application's internal experimental environment and runtime.


## 3. Evaluation

## 4. Token Cost

Phase 3.3: Optimization Runs recorded a total of 14 tasks, using 155,716 tokens in total. Based on AI pricing assumptions ($1.50 per million input tokens and $9 per million output tokens, including inference), the total cost of the LLM was $0.448, or $0.032 per task. Actual costs and task complexity may vary; infrastructure costs are not included. Structured input, query reuse, and limited follow-up questions can reduce unnecessary workload.

## 5. Metrics

## 5. Metrics

| Metric | Description |
|---|---|
| Task Success Rate | Proportion of audits satisfying predefined acceptance criteria. |
| Risk Precision and Recall | Accuracy and completeness of leakage detection on labeled cases. |
| Evidence Grounding Rate | Proportion of findings supported by valid evidence. |
| Audit Coverage | Proportion of requested observations successfully assessed. |
| Routing Efficiency | Frequency of unnecessary specialist invocations. |
| Execution Latency | Median and P95 end-to-end response times. |
| Failure Rate | Frequency of API failures, timeouts, and incomplete audits. |
| Cost per Audit | Token consumption and estimated execution cost per completed task. |

## 6. Risks

1. ALFRED records may be incomplete, and the date of initial recording may differ from the original publication date.
2. Duplicate data values may obscure actual source information. The system can distinguish between unknown evidence, API failures, and partial coverage, and imposes limits on requests and time budgets.
3. Historical results do not guarantee future availability.
4. Small-scale OLS experiments in the demo cannot quantify the impact on any customer’s model. Data import delays, preprocessing leaks, private pipeline audits, and customer-specific retraining are still outside the current scope.
