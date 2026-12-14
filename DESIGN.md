## 1. User Story

As a quantitative data scientist, I want to check whether the economic features in my models were actually available at the historical forecast dates. I came up this idea from my financial modeling course that some models perform well in backtesting simply because they use data that was revised after the fact. I want to identify these risks and determine how to adjust the features and models accordingly.


## 2. Design

I chose a hierarchical multi-agent architecture, cause examining features like GDP release dates and analyzing the impact on XGBoost require entirely different tools and logics. Separating these tasks allows each specialized agent to work within a smaller context. Additionally, I opted for centralized coordination rather than peer-to-peer one. The lead agent is responsible for identifying user requests, clarifying missing information, and performing dynamic routing. The availability auditor investigates publication lag leakage, while the revision auditor checks for data revision one. These two auditors can run in parallel. When a user also requests a model analysis, the model impact analyst uses the auditors’ findings to formulate recommendations. However, simple feature investigations do not require the involvement of all three specialized agents.

Suppose a user is querying the real GDP growth rate for the first quarter of 2024, with a forecast cutoff date of March 31. The underlying function `get_as_of_observations()` retrieves a historical snapshot, while `get_initial_releases()` determines that April 25 is the date of the first release, with a corresponding value of 1.6%. The `find_earlier_periods()` function identifies the GDP growth rate for the fourth quarter of 2023 (3.4%) as an available alternative data point. This example illustrates that the unavailability of a specific observation may indicate a publication lag, but it may also reflect incomplete archival coverage. A large language model should not make a judgment between these two possibilities without examining the underlying records. Therefore, I have implemented deterministic functions to enforce constraints.

The Revision Auditor uses `get_revision_history()` and `compare_versions()` to examine the differences between different versions. When a user provides only the model type—without additional information such as performance metrics—the Model Impact Analyzer proposes an evaluation plan rather than claiming that a performance improvement has been measured.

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

Based on verifiable FRED/ALFRED data, I built an extended-window multivariate ordinary least squares (OLS) predictive regression model to forecast Treasury yields for the next quarter. I chose this model as an example because it is relatively simple and highly interpretable. I also constructed 14 fixed test cases to check the agent's ability.

Besides,  I focused on four dimensions to ensure that the user story requirements were met. These include the accuracy of identifying time-leakage patterns, the ability to assess the model’s potential impact, the ability to generate evidence-based and actionable recommendations, and task efficiency. We used a deterministic Python evaluator to examine 21 metrics related to these four dimensions (including 13 pass/fail checks and 8 efficiency metrics), such as task completion and scope accuracy. A case was considered producible only when all applicable criteria were met.

## 4. Token Cost

ChronoGuard primarily relies on running Gemini 3.5 Flash on Vertex AI, with a cost of $1.50 per million uncached input tokens and $9.00 per million output and thinking tokens. Currently in the testing phase, a CPI availability survey costs $0.013, while a standalone random forest evaluation costs $0.018. In the final example shown in the recording integrated GDP/CPI XGBoost survey, eight Vertex AI calls consumed a total of 11,702 tokens, costing approximately $0.042.

## 5. Metrics

After deployment, the adoption of recommendations and their reuse is prioritized in evaluating this product. I will collect feedback to determine whether users have actually used the recommendations to replace observational data that was previously unavailable, or whether they have tried the suggested model modifications. I will also monitor evidence accuracy, task completion rates, P95 latency, and the cost per successful investigation to identify reliability and operational issues. Besides, to check whether the output of ChornoGuard will work in the real life, the experts review also matters.

## 6. Risks

First is data availability. An economic indicator may have decades or even centuries of observational data, but it may not necessarily have a historical record spanning the same length of time. Furthermore, not all common economic characteristics have a record of revisions. If the model is later linked to a user’s database, data quality and historical indicators will need to be adjusted on a case-by-case basis.
Second, the model’s generalization ability needs further improvement. We adopted the relatively stable OLS as the baseline model. In our experiments, the raw RMSE for 19 predictions decreased by 9.60%, but for the three out-of-range predictions for 2026, the RMSE increased by only 0.41%. However, in real-world scenarios, machine learning models tend to be more sensitive to data.
Given the extremely strict privacy protections surroundinsg financial data, although I have designed interfaces and features that could connect to corporate databases in the future, I cannot confirm the extent of actual demand. Furthermore, markets are often difficult to predict, and ChronoGuard can only provide model optimization recommendations to a limited extent.
