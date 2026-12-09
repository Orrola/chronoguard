// Public fields from app/backend.py and RunContext.emit. No transport is configured in Stage 4.1.
export type Dimension = 'availability' | 'revision' | 'model_impact'
export type Usage = 'proposed' | 'reported' | 'unspecified'
export type AuditGranularity = 'single_cutoff' | 'historical_schedule'
export type AgentRole = 'lead' | Dimension

export interface FeatureRequest {
  name: string
  series_id?: string
  observation_start?: string
  observation_end?: string
  usage: Usage
  actual_values?: { observation_date: string; value: string | number }[]
  actual_vintage?: string
  comparison_vintage?: string
  demo_version?: string
  measurement?: string
}

export interface ConversationRequest {
  message: string
  retry?: boolean
  previous_run_id?: string
  prediction_outputs?: PredictionOutput[]
}

export interface ConversationScope extends Partial<Omit<AuditRequest, 'features' | 'schedule' | 'model_specification'>> {
  features?: Partial<FeatureRequest>[]
  schedule?: Partial<NonNullable<AuditRequest['schedule']>>
  model_specification?: Partial<ModelSpecification>
}

export interface ConversationResult {
  configuration: ConversationScope
  defaults: string[]
  model_inferences?: Record<string, string>
  turn: number
  question: { field: string; text: string } | null
  can_continue: boolean
  validation_message: string | null
  series_options: Pick<SeriesRecord, 'series_id' | 'title' | 'frequency' | 'units'>[]
}

export interface AuditRequest {
  mode: 'custom' | 'demo'
  granularity: AuditGranularity
  dimensions: Dimension[]
  depth: 'quick_check' | 'full_feature_audit'
  forecast_cutoff?: string
  schedule?: { start_period: string; end_period: string; frequency: 'monthly' | 'quarterly'; offset_days: number }
  features: FeatureRequest[]
  model_specification?: ModelSpecification
  evaluation_configuration?: EvaluationConfiguration
  evaluation_mode?: 'evaluation_plan' | 'provided_predictions' | 'predefined_experiment'
  prediction_outputs?: PredictionOutput[]
  remediation?: { include_remediation_recommendations: boolean; inspect_predefined_remediation: boolean; requested_remediation_topics?: string[] }
  instructions?: string
}

export interface ModelSpecification {
  prediction_task: 'regression' | 'classification' | 'time_series_forecasting' | 'ranking' | 'financial_strategy' | 'other'
  classification_subtype?: 'binary' | 'multiclass' | 'multilabel'
  target_type?: string
  model_type?: string
  custom_model_name?: string
  prediction_target?: string
  forecast_horizon?: string
  target_units?: string
  business_objective?: string
  additional_model_information?: string
}

export interface EvaluationConfiguration {
  primary_metric?: string
  secondary_metrics?: string[]
  business_metrics?: string[]
  metric_config?: Record<string, unknown>
  evaluation_objective?: string
  recommend_defaults?: boolean
  custom_metrics?: { name: string; definition: string; optimization_direction: 'minimize' | 'maximize'; required_inputs?: string[] }[]
}

export interface PredictionOutput {
  y_true?: unknown[]
  y_pred?: unknown[]
  y_score?: unknown[]
  y_probability?: unknown[]
  evaluation_ids?: (string | number)[]
  forecast_cutoffs?: string[]
  variant?: string
  prediction_target?: string
  target_units?: string
  source?: string
  metric_config?: Record<string, unknown>
  provenance?: Record<string, unknown>
}

export type ProgressEvent = { at: string } & (
  | { event: 'run_started'; run_id: string }
  | { event: 'scope_validated'; dimensions: Dimension[]; mode: AuditRequest['mode'] }
  | { event: 'specialists_dispatched'; roles: Dimension[]; parallel_requested: boolean; follow_up: boolean }
  | { event: 'specialist_started'; role: Dimension; invocation_id: string; started_at: string }
  | { event: 'specialist_finished'; role: Dimension; invocation_id: string; status: string; evidence_ids: string[] }
  | { event: 'lead_review'; roles: Dimension[]; evidence_ids: string[] }
  | { event: 'run_finished'; status: string }
  | { event: 'tool_started' | 'tool_completed'; role: AgentRole; tool: string; invocation_id?: string; status?: string }
)

export interface InvestigationReport {
  objective?: string[]
  execution_issue?: 'provider_timeout' | 'data_retrieval' | 'insufficient_evidence' | 'scope_validation' |
    'investigation_deadline' | 'max_tokens' | 'invalid_structured_output' | 'evidence_reference' |
    'validation_failure' | 'provider_error' | 'round_or_tool_budget' | 'tool_budget'
  execution_issue_role?: 'model_impact'
  run_id: string
  status: string
  configuration: { dimensions: Dimension[]; validation_status?: string; feature_inputs?: unknown[] }
  forecast_cutoff?: string | null
  limitations: string[]
  clarification: string[]
  resolved_indicators?: unknown[]
  schedule?: unknown[]
  unexamined?: unknown[]
  historical_results: unknown[]
  model_impact: unknown[]
  features: unknown[]
  evidence_ids: string[]
  evidence_registry: Record<string, unknown>
  execution: {
    agent_executions: { id: string; role: Dimension; status: string; duration_seconds: number }[]
    duration_seconds?: number | null
    fred_http_requests?: number
    model_calls_recorded?: number
    tool_calls_charged?: number
    routing?: unknown[]
    started_at?: string | null
    finished_at?: string | null
    token_usage_by_agent?: Record<string, Record<string, number>>
  }
  conversation?: ConversationResult
  model_evaluation?: unknown
  remediation?: unknown
  decision_context?: unknown
  task_contract?: { unresolved?: Record<string, string>; delivered?: Record<string, string>; specialist_coverage?: Record<string, string> }
  model_analysis?: unknown
}

export type MetricKey = 'rmse' | 'mae' | 'mse' | 'r_squared'
export type ModelId = 'A' | 'B' | 'C' | 'D'
export type CohortKey = 'historical' | 'outOfTime'
export type Resource<T> = { status: 'available'; data: T } | { status: 'unavailable'; reason: string }

export interface Cohort {
  key: CohortKey
  sampleSize: number
  models: { id: ModelId; metrics: Record<MetricKey, number | null> }[]
  rmseChange: number
  quarters: { origin: string; targetStart: string; targetEnd: string; actual: number | null; predictions: Partial<Record<ModelId, number>>; note?: string }[]
  remediation: { candidates: { name: string; metrics: Record<MetricKey, number | null> }[]; selection: { name: string; count: number }[] }
}

export interface SavedExperiment {
  historical: Resource<Cohort>
  outOfTime: Resource<Cohort>
  protocolHash: string | null
  scoringVintage: string | null
  sources: string[]
}

export interface Indicator {
  id: string
  title: string
  frequency: string
  units: string
  adjustment: string
  start: string
  end: string
  role: string
  archive: { start: string; end: string; count: number } | null
}

export interface WorkspaceArtifacts {
  experiment: SavedExperiment
  indicators: Resource<Indicator[]>
}

export type RunStatus = 'accepted' | 'running' | 'completed' | 'partial' | 'clarification_required' | 'failed'
export interface AuditRun {
  run_id: string
  status: RunStatus
  accepted_at: string
  started_at: string | null
  finished_at: string | null
  report_available: boolean
  error: string | null
}
export interface AuditProgress {
  event: string
  at: string
  sequence?: number
  completed?: number
  requested?: number
  schedule_identity?: string
  duration_seconds?: number
  dimensions?: Dimension[]
  role?: AgentRole
  roles?: Dimension[]
  invocation_id?: string
  tool?: string
  status?: string
  evidence_ids?: string[]
  parallel_requested?: boolean
  follow_up?: boolean
  report_available?: boolean
}
export interface SeriesRecord {
  series_id: string
  title: string
  frequency: string
  units: string
  seasonal_adjustment: string
  observation_start: string
  observation_end: string
  category: string
}
export interface VintageCoverage {
  status: string
  first?: string | null
  last?: string | null
  count?: number
  meaning?: string
}
export interface SeriesDetails {
  status: string
  indicator: SeriesRecord
  vintage_coverage: VintageCoverage
  historical_availability: string
}
export interface CatalogResult {
  status: string
  indicators: SeriesRecord[]
  issues?: { status: string; series_id?: string }[]
  total?: number | null
  next_offset?: number | null
}
export interface ObservationsResult {
  status: string
  series_id: string
  requested_as_of: string | null
  frequency?: string
  units?: string
  retrieval?: { source_endpoint: string; retrieved_at: string; query_mode: string }
  observations: { observation_date: string; value: string | null; realtime_start: string; realtime_end: string }[]
  total: number | null
  next_offset: number | null
}
export interface VintagesResult {
  status: string
  dates: string[]
  next_offset: number | null
  total?: number
}
export interface MetricDefinition {
  metric_id: string
  display_name: string
  supported_target_types: string[]
  applicable_prediction_tasks: string[]
  required_inputs: string[]
  required_parameters: string[]
  optional_parameters: string[]
  optimization_direction: string
  implementation_status: string
  limitations: string
}
export interface ModelCatalogEntry {
  prediction_task: ModelSpecification['prediction_task']
  model_type: string
  limitations: string
}
export interface PredictionTask {
  prediction_task: ModelSpecification['prediction_task']
  target_types: string[]
  classification_subtypes: string[]
  computable_target_types: string[]
}

export interface ExperimentProvenance {
  protocol_sha256: string
  source_artifacts: string[]
  generated_at: string
  limitations: string[]
}

export interface SavedHyperparameters { strategy: string; features: string; alpha: number; lambda: number }
export interface ExperimentDiagnostics {
  provenance: { cutoff: string; model: ModelId; feature: string; series: string; observationStart: string | null; observationEnd: string | null;
    observationDates: (string | null)[]; requestedVintage: string | null; valueVintage: string | null; vintageIntervals: ([string, string] | null)[];
    firstRecordedReleases: (string | null)[]; value: number | null; status: string; mode: string }[]
  exposure: { period: string; feature: string; cutoff: string; vintage: string; matched: number; changed: number; requested: number;
    coverage: number; exposure: number | null; status: string }[]
  coefficients: { period: string; cutoff: string; variant: string;
    features: { name: string; standardized: number; original: number; weight: number | null }[] }[]
  selections: { period: string; cutoff: string; trainingRows: number; innerCount: number; selected: SavedHyperparameters; innerRmse: number;
    winners: (SavedHyperparameters & { innerRmse: number })[] }[]
  ablation: ({ id: string; sampleSize: number } & Record<MetricKey, number | null>)[]
  protocol: { risk_weight: { formula: string; minimum_matches: number; minimum_coverage: number; fallback: string }; selection: string; ridge_objective: string }
}
