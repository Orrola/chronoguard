## 1. User Story

As a quantitative data scientist, I want to quickly identify temporal leakage risks in economic features and assess their potential impact on the performance of predictive models and obtain evidence-based recommendations, so that I could make more reliable modeling decisions.


## 2. Design

To ensure tasks proceed efficiently and do not interfere with one another, we designed ChronoGuard using a hierarchical multi-agent architecture. It consists of a lead agent and three specialized agents: The lead agent is primarily responsible for interpreting user needs, identifying missing information (if the input is incomplete, the lead agent will ask follow-up questions), verifying the scope of the investigation using deterministic tools, and assigning tasks to the appropriate experts. The process then moves to the temporal pattern identification phase, which is primarily handled by the usability auditor and the revision auditor. The former focuses on identifying *Publication Lag Leakage*, while the latter checks for *Data Revision Leakage*. If the lead identifies model-related issues, a model impact analyst is called upon to investigate the potential impact of time lags on model performance.  Through a multi-agent collaboration mechanism, each expert investigates different risk dimensions and feeds back the results to the lead agent; the lead agent then synthesizes the relevant evidence and limitations and proposes actionable recommendations.

To separate the agent’s reasoning process from deterministic execution and ensure the coherence of the workflow, we employ tool calling. The agent is responsible for determining what needs to be investigated, while the tools are responsible for retrieving historical observation data, comparing versions at different points in time, and evaluating model results.

Read: User requests, FRED/ALFRED observational data, historical versions, and experimental results.

Read/Write: Use RunContext and Evidence Store to maintain shared task state, intermediate findings, and traceable evidence.

Write: Execution events and final audit reports are transmitted to the user interface.

For external economic data provided by users, ChronoGuard remains in read-only mode and does not modify the user’s production model.

The whole structure is as follows:

```mermaid
flowchart TD
    U["User Request"] --> L["Lead Agent"]
    L --> V["Scope Validation"]
    V -->|Missing information| U

    V -->|Conditional routing| A["Availability Auditor"]
    V -->|Conditional routing| R["Revision Auditor"]

    A -->|Findings| LR["Lead Evidence Review"]
    R -->|Findings| LR

    LR -->|If requested| M["Model Impact Analyst"]
    V -->|Standalone evaluation| M

    A <--> T["Deterministic Tools"]
    R <--> T
    M <--> T

    T -->|READ| F["FRED / ALFRED"]
    T -->|READ| D["Experiment Artifacts"]

    T <-->|READ/WRITE| E["RunContext & Evidence Store"]
    L <-->|READ/WRITE| E

    LR -->|Feature-only audit| S["Lead Synthesis"]
    M -->|Findings| S

    S --> G["Report Validation"]
    G --> O["Model Reliability Report"]
    O -->|WRITE| U

    classDef agent fill:#e0f2f1,stroke:#0d9488,color:#134e4a
    classDef data fill:#f1f5f9,stroke:#94a3b8,color:#334155
    classDef state fill:#fffbeb,stroke:#d97706,color:#92400e

    class L,A,R,M,LR,S agent
    class T,F,D data
    class E state
```



## 3. Evaluation

For the data source, we constructed a frozen evaluation dataset based on verifiable historical versions of FRED/ALFRED, which included 14 cases. On this basis, we built the classic financial model “Multivariate Predictive Regression with Expanding-Window Estimation.” OLS was selected as an interpretable baseline to facilitate controlled comparisons across different temporal data constructions.

Besides, we focused on four dimensions to ensure that the user story requirements were met. These include the accuracy of identifying time-leakage patterns, the ability to assess the model’s potential impact, the ability to generate evidence-based and actionable recommendations, and task efficiency. We used a deterministic Python evaluator to examine 21 metrics related to these four dimensions (including 13 pass/fail checks and 8 efficiency metrics), such as task completion and scope accuracy. A case was considered producible only when all applicable criteria were met.

## 4. Token Cost

ChronoGuard uses Gemini 3.5 Flash on Vertex AI, which is priced at $1.50 per million uncached input tokens and $9.00 per million output and thinking tokens. During development and acceptance testing, the estimated costs for a feature usability survey and an independent model evaluation are approximately $0.013 and $0.018, respectively. If all three experts are engaged, the cost of a single integration survey is $0.042. These estimates are based on uncached inputs and exclude infrastructure costs, unreported token usage, and billing adjustments.

## 5. Metrics

After deployment, I hope to evaluate Chronoguard’s real-world value by monitoring four dimensions:

- **Adoption and Retention**: First-time audit conversion rate, the number of audits per active user, and repeat usage.  
- **User Value**: User-reported improvements in modeling decisions, particularly regarding the practicality and adoption rate of recommendations.  
- **Audit Quality**: Precision and recall of time risks, as well as evidence accuracy.  
- **Operational Efficiency**: Task completion rate, P95 latency, API failure rate, and cost per successful audit. 

## 6. Risks

First is data availability. An economic indicator may have decades or even centuries of observational data, but it may not necessarily have a historical record spanning the same length of time. Furthermore, not all common economic characteristics have a record of revisions. If the model is later linked to a user’s database, data quality and historical indicators will need to be adjusted on a case-by-case basis.
Second, the model’s generalization ability needs further improvement. We adopted the relatively stable OLS as the baseline model. In our experiments, the raw RMSE for 19 predictions decreased by 9.60%, but for the three out-of-range predictions for 2026, the RMSE increased by only 0.41%. However, in real-world scenarios, machine learning models tend to be more sensitive to data.
Given the extremely strict privacy protections surrounding financial data, although I have designed interfaces and features that could connect to corporate databases in the future, I cannot confirm the extent of actual demand. Furthermore, markets are often difficult to predict, and ChronoGuard can only provide model optimization recommendations to a limited extent.
