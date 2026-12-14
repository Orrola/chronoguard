## 1. User Story

As a quantitative data scientist, I want to check whether the economic features used in models were actually available at the historical periods. I want to identify these kinds of data leakage risks and determine how to adjust the features and models accordingly.


## 2. Design

I came up with this idea from my financial modeling course. We know that some models perform well in backtesting simply because they use data that was revised after the real date. So I decide to design an agent to help reduce the impact of this kind of leakage. According to the modeling sequences, an analytical process should be introduced. First, confirm the existence of the problem and assess its impact; then, adjust the model. Therefore, I adopted a hierarchical multi-agent architecture. I also categorized leakage types into publication lag leakage and data revision one and assigned these two tasks separately to the Availability Auditor and the Revision Auditor. After they confirming the existence of the problem, the lead passes the task to the Model Impact Analyst. It is responsible for investigating the potential impact of the identified leakage patterns on model performance and making recommendations for adjustments. These three agents all report to the lead, whose works is interpreting user requirements, determining which investigations are necessary, coordinating the execution of tasks by specialized agents, and integrating their findings into a final response.

ChronoGuard’s primary data sources are FRED (Federal Reserve Economic Data) and ALFRED (Archived Federal Reserve Economic Data). FRED provides publicly available macroeconomic data and ALFRED offers the corresponding historical versions.
The system manages data access and information flow in the following ways:

- **READ:** User requests, FRED/ALFRED observations, historical version data, and experimental results.
- **Read/Write:** RunContext and EvidenceStore are responsible for maintaining task status, intermediate findings, and evidence references.
- **Write:** Execution events and final audit reports are pushed to the user interface.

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

Based on the verifiable FRED/ALFRED data embedded in the current system, I built an extended-window multivariate ordinary least squares (OLS) predictive regression model to forecast Treasury yields. The reason that I chose this model is that it is relatively simple and highly interpretable. 14 fixed test cases are also contructed to check the agent's ability.

Besides,  I focused on four dimensions to ensure that the user story requirements were met. These include the accuracy of identifying time-leakage patterns, the ability to assess the model’s potential impact, the ability to generate evidence-based and actionable recommendations, and task efficiency. We used a deterministic Python evaluator to examine 21 metrics related to these four dimensions (including 13 pass/fail checks and 8 efficiency metrics), such as task completion and scope accuracy. A case was considered producible only when all applicable criteria were met.

## 4. Token Cost

ChronoGuard primarily relies on running Gemini 3.5 Flash.The official cost of it is $1.50 per million uncached input tokens and $9.00 per million output and thinking ones. According to the billing records in the backend, a CPI availability survey costs $0.013, while a standalone random forest evaluation costs $0.018. In the final example shown in the recording integrated GDP/CPI XGBoost survey, eight Vertex AI calls consumed a total of 11,702 tokens, costing approximately $0.042.

## 5. Metrics

After deployment, the adoption of recommendations and their reuse is prioritized in evaluating this product. I will collect feedback to determine whether users have actually used the recommendations to replace observational data that was previously unavailable, or whether they have tried the suggested model modifications. I will also monitor task completion rates, P95 latency, and the cost per successful investigation to maintain the operational stability. Besides, to check whether the output of ChornoGuard will work in the real life, the experts review also matters.

## 6. Risks

First is data availability. An economic indicator may have decades or even centuries of observational data, but it may not necessarily have a historical record spanning the same length of time. Furthermore, not all common economic characteristics have a record of revisions. If the model is later linked to a user’s database, data quality and historical indicators will need to be adjusted on a case-by-case basis.
Second, the model’s generalization ability needs further improvement. We adopted the relatively stable OLS as the baseline model. In our experiments, the raw RMSE for 19 predictions decreased by 9.60%, but for the three out-of-range predictions for 2026, the RMSE increased by only 0.41%. However, in real-world scenarios, machine learning models tend to be more sensitive to data.
Given the extremely strict privacy protections surroundinsg financial data, although I have designed interfaces and features that could connect to corporate databases in the future, I cannot confirm the extent of actual demand. Furthermore, markets are often difficult to predict, and ChronoGuard can only provide model optimization recommendations to a limited extent.
