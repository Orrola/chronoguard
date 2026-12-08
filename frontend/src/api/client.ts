import artifacts from 'virtual:chronoguard-artifacts'
import type { AuditProgress, AuditRequest, AuditRun, CatalogResult, ConversationRequest, EvaluationConfiguration, ExperimentProvenance, Indicator, InvestigationReport, MetricDefinition, ModelCatalogEntry, ModelSpecification, ObservationsResult, PredictionTask, SeriesDetails, SeriesRecord, VintagesResult } from './contracts'

const base = '/api/v1'
type ErrorField = { field: string; message: string }

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public fields: ErrorField[] = []) {
    super(message)
  }
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

const shape = (...keys: string[]) => (value: unknown) => record(value) && keys.every(key => key in value)
const list = (key: string, ...fields: string[]) => (value: unknown) =>
  record(value) && Array.isArray(value[key]) && value[key].every(shape(...fields))

async function request<T>(path: string, validate: (value: unknown) => boolean, options?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(base + path, { ...options, credentials: 'same-origin', headers: { Accept: 'application/json', ...options?.headers } })
  } catch (error) {
    if (options?.signal?.aborted) throw error
    throw new ApiError(0, 'connection_failed', 'Could not reach the ChronoGuard API.')
  }
  const data: unknown = await response.json().catch(() => null)
  if (!response.ok) {
    const detail = record(data) && record(data.error) ? data.error : null
    const fields = Array.isArray(detail?.fields) ? detail.fields.filter((item): item is ErrorField =>
      record(item) && typeof item.field === 'string' && typeof item.message === 'string') : []
    throw new ApiError(response.status, typeof detail?.code === 'string' ? detail.code : 'request_failed',
      typeof detail?.message === 'string' ? detail.message : 'The workspace API could not complete the request.', fields)
  }
  if (!validate(data)) throw new ApiError(502, 'invalid_response', 'The workspace API returned an unexpected response.')
  return data as T
}

function query(path: string, values: Record<string, string | number | undefined>) {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(values)) if (value !== undefined && value !== '') params.set(key, String(value))
  return params.size ? path + '?' + params : path
}

function post(body: unknown, headers: Record<string, string> = {}): RequestInit {
  return { method: 'POST', headers: { 'Content-Type': 'application/json', ...headers }, body: JSON.stringify(body) }
}

const runShape = (value: unknown) => record(value) && typeof value.run_id === 'string' &&
  typeof value.report_available === 'boolean' && ['accepted', 'running', 'completed', 'partial', 'clarification_required', 'failed'].includes(String(value.status))
const seriesShape = list('indicators', 'series_id', 'title', 'frequency', 'units')
const metricShape = list('metrics', 'metric_id', 'display_name', 'required_inputs', 'implementation_status')

export function asIndicator(row: SeriesRecord, details?: SeriesDetails): Indicator {
  const archive = details?.vintage_coverage
  return { id: row.series_id, title: row.title, frequency: row.frequency, units: row.units,
    adjustment: row.seasonal_adjustment, start: row.observation_start, end: row.observation_end, role: row.category,
    archive: archive?.status === 'verified' && archive.first && archive.last && typeof archive.count === 'number'
      ? { start: archive.first, end: archive.last, count: archive.count } : null }
}

export const workspaceClient = {
  readLocalArtifacts: () => artifacts,
  health: (signal?: AbortSignal) => request<{ status: string }>('/health', shape('status'), { signal }),
  catalog: (signal?: AbortSignal) => request<CatalogResult>('/indicators/catalog', seriesShape, { signal }),
  search: (q: string, offset: number, signal?: AbortSignal) =>
    request<CatalogResult>(query('/indicators/search', { q, offset }), seriesShape, { signal }),
  series: (id: string, signal?: AbortSignal) => request<SeriesDetails>('/indicators/' + encodeURIComponent(id), shape('indicator', 'vintage_coverage'), { signal }),
  observations: (id: string, start: string, end: string, asOf: string, offset = 0, signal?: AbortSignal) =>
    request<ObservationsResult>(query('/indicators/' + encodeURIComponent(id) + '/observations', { start, end, as_of: asOf, offset }),
      list('observations', 'observation_date', 'value', 'realtime_start', 'realtime_end'), { signal }),
  vintages: (id: string, offset = 0, signal?: AbortSignal) =>
    request<VintagesResult>(query('/indicators/' + encodeURIComponent(id) + '/vintages', { offset }), value => record(value) && Array.isArray(value.dates) && value.dates.every(item => typeof item === 'string'), { signal }),
  tasks: (signal?: AbortSignal) => request<{ tasks: PredictionTask[] }>('/models/tasks', list('tasks', 'prediction_task', 'target_types'), { signal }),
  models: (signal?: AbortSignal) => request<{ models: ModelCatalogEntry[] }>('/models/catalog', list('models', 'prediction_task', 'model_type'), { signal }),
  metrics: (signal?: AbortSignal) => request<{ metrics: MetricDefinition[] }>('/metrics/catalog', metricShape, { signal }),
  applicable: (model: ModelSpecification, signal?: AbortSignal) =>
    request<{ metrics: MetricDefinition[] }>(query('/metrics/applicable', {
      prediction_task: model.prediction_task, target_type: model.target_type, classification_subtype: model.classification_subtype,
    }), metricShape, { signal }),
  validate: (model: ModelSpecification, metrics: EvaluationConfiguration, signal?: AbortSignal) =>
    request<{ status: string; issues: string[]; recommended_metrics: string[]; metrics: { metric_id: string; status: string; required_inputs: string[]; missing_parameters: string[] }[] }>(
      '/evaluation/validate', shape('status', 'issues', 'metrics'), { ...post({ model_specification: model, evaluation_configuration: metrics }), signal }),
  session: () => request('/session', shape('status'), { method: 'POST' }),
  converse: (body: ConversationRequest, key: string) =>
    request<AuditRun>('/audits/conversation', runShape, post(body, { 'Idempotency-Key': key })),
  start: (body: AuditRequest, key: string) =>
    request<AuditRun>('/audits', runShape, post(body, { 'Idempotency-Key': key })),
  run: (id: string, signal?: AbortSignal) => request<AuditRun>('/audits/' + encodeURIComponent(id), runShape, { signal }),
  report: (id: string, signal?: AbortSignal) => request<InvestigationReport>('/audits/' + encodeURIComponent(id) + '/report',
    value => record(value) && typeof value.status === 'string' && record(value.execution) &&
      record(value.configuration) && Array.isArray(value.features) && Array.isArray(value.evidence_ids), { signal }),
  experimentProvenance: (signal?: AbortSignal) => request<ExperimentProvenance>('/experiments/provenance',
    value => record(value) && typeof value.protocol_sha256 === 'string' && Array.isArray(value.source_artifacts) &&
      Array.isArray(value.limitations), { signal }),
}

export function subscribeAudit(id: string, after: number, onEvent: (id: number, data: AuditProgress) => void,
  onConnection: (state: 'connected' | 'reconnecting') => void) {
  const stream = new EventSource(query(base + '/audits/' + encodeURIComponent(id) + '/events', { after }))
  stream.onopen = () => onConnection('connected')
  stream.onerror = () => onConnection('reconnecting')
  stream.onmessage = message => {
    try {
      const data: unknown = JSON.parse(message.data)
      const sequence = Number(message.lastEventId)
      if (Number.isInteger(sequence) && sequence > after && record(data) && typeof data.event === 'string' && typeof data.at === 'string') {
        onEvent(sequence, data as unknown as AuditProgress)
      }
    } catch {
      onConnection('reconnecting')
    }
  }
  return () => stream.close()
}
