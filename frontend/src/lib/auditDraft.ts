import type { AuditRequest, FeatureRequest, Indicator, MetricDefinition, ModelSpecification } from '../api/contracts'
import { exceedsBodyLimit, mappedPredictions } from './predictionCsv'
import type { CsvDataset } from './predictionCsv'
import { addDays, daysBetween, formatDate, historicalToday, isoDay, parseDay, utcDate } from './dates'

export const auditModes = [
  { id: 'full', label: 'Full Model Risk Audit', detail: 'Connect temporal risk, model evaluation, and remediation in one investigation.' },
  { id: 'feature', label: 'Feature Risk Audit', detail: 'Check publication timing, revisions, and historical eligibility for selected indicators.' },
  { id: 'evaluation', label: 'Standalone Model Evaluation', detail: 'Plan an evaluation or assess supplied predictions without a new feature audit.' },
] as const

export type AuditMode = typeof auditModes[number]['id']
export type AuditStage = 'data' | 'model' | 'review'
export type EvaluationPath = 'plan' | 'predictions' | 'compare'

export const auditStages: Record<AuditStage, string> = { data: 'Data & Risk', model: 'Model & Evaluation', review: 'Review & Run' }
export const riskLabels = { availability: 'Publication lag', revision: 'Data revision', model_impact: 'Model evaluation' } as const
export const evaluationLabels: Record<EvaluationPath, string> = {
  plan: 'Plan an evaluation', predictions: 'Evaluate existing predictions', compare: 'Compare model outputs',
}
export const featureLimit = 5

export const taskLabels = {
  regression: 'Regression', classification: 'Classification', time_series_forecasting: 'Time-series forecasting',
  ranking: 'Ranking', financial_strategy: 'Financial strategy', other: 'Other',
} satisfies Record<ModelSpecification['prediction_task'], string>

export const targetLabels = {
  continuous: 'Continuous', binary: 'Binary label', categorical: 'Categorical label', multilabel: 'Multiple labels',
  relevance: 'Relevance', returns: 'Returns', other: 'Other',
} as const

export const targetsByTask: Record<keyof typeof taskLabels, (keyof typeof targetLabels)[]> = {
  regression: ['continuous'], classification: ['binary', 'categorical', 'multilabel'],
  time_series_forecasting: ['continuous', 'binary', 'categorical', 'multilabel'],
  ranking: ['relevance'], financial_strategy: ['returns'], other: ['other'],
}

export interface FeatureDraft {
  indicator: Indicator
  observationStart: string
  observationEnd: string
  usage: FeatureRequest['usage']
  reportedDate: string
  reportedValue: string
  additionalReported: { date: string; value: string }[]
  reportedVintage: string
  comparisonVintage: string
}

type ScheduleDraft = { start: string; end: string; frequency: 'monthly' | 'quarterly'; offset: string }

export interface AuditDraft {
  features: FeatureDraft[]
  granularity: AuditRequest['granularity']
  risks: ('availability' | 'revision')[]
  cutoff: string
  schedule: ScheduleDraft
  depth: AuditRequest['depth']
  modelContext: boolean
  path: EvaluationPath
  model: ModelSpecification
  primary: string
  datasets: CsvDataset[]
  metrics: MetricDefinition[]
  metricDefaults: string[]
  positiveLabel: string
  threshold: string
  thresholdSource: '' | 'score' | 'probability'
  evaluationObjective: string
  metricParameters: string
  secondary: string
  custom: { name: string; definition: string; direction: 'minimize' | 'maximize' }
  remediation: boolean
  instructions: string
}

export const initialDraft: AuditDraft = {
  features: [], granularity: 'single_cutoff', risks: ['availability', 'revision'], cutoff: '',
  schedule: { start: '', end: '', frequency: 'quarterly', offset: '0' }, depth: 'quick_check',
  modelContext: false, path: 'plan', model: { prediction_task: 'regression', target_type: 'continuous' },
  primary: '', datasets: [], metrics: [], metricDefaults: [], positiveLabel: '', threshold: '', thresholdSource: '',
  evaluationObjective: '', metricParameters: '', secondary: '', custom: { name: '', definition: '', direction: 'minimize' }, remediation: false, instructions: '',
}

export function addIndicator(draft: AuditDraft, indicator: Indicator): AuditDraft {
  if (draft.features.length >= featureLimit || draft.features.some(feature => feature.indicator.id === indicator.id)) return draft
  return { ...draft, features: [...draft.features, {
    indicator, observationStart: '', observationEnd: '', usage: 'unspecified',
    reportedDate: '', reportedValue: '', additionalReported: [], reportedVintage: '', comparisonVintage: '',
  }] }
}

export const getAuditMode = (value: string | null): AuditMode => auditModes.find(mode => mode.id === value)?.id ?? 'full'
export const getAuditStages = (mode: AuditMode): AuditStage[] =>
  mode === 'full' ? ['data', 'model', 'review'] : mode === 'feature' ? ['data', 'review'] : ['model', 'review']
export const includeModel = (mode: AuditMode, draft: AuditDraft) => mode !== 'feature' || draft.modelContext
export const metricIds = (value: string) => [...new Set(value.split(',').map(item => item.trim()).filter(Boolean))]
export const formatRange = (start: string, end: string) =>
  `${formatDate(start, 'Not set')}${end && end !== start ? ` to ${formatDate(end, 'Invalid date')}` : ''}`

function getScheduleDates(schedule: ScheduleDraft) {
  const start = parseDay(schedule.start)
  const end = parseDay(schedule.end)
  if (!start || !end || start > end) return []
  const width = schedule.frequency === 'quarterly' ? 3 : 1
  if ([start, end].some(date => date.getUTCDate() !== 1 || date.getUTCMonth() % width !== 0)) return []
  const months = (end.getUTCFullYear() - start.getUTCFullYear()) * 12 + end.getUTCMonth() - start.getUTCMonth()
  return Array.from({ length: Math.min(months / width + 1, 61) }, (_, index) =>
    utcDate(start.getUTCFullYear(), start.getUTCMonth() + index * width, 1))
}

export interface DraftIssue { stage: 'data' | 'model'; message: string }

export function checkDraft(mode: AuditMode, draft: AuditDraft, today = historicalToday()): DraftIssue[] {
  const issues: DraftIssue[] = []
  const dataIssue = (message: string) => issues.push({ stage: 'data', message })
  const modelIssue = (message: string) => issues.push({ stage: 'model', message })
  const scheduled = draft.granularity === 'historical_schedule'
  const scheduleDates = mode !== 'evaluation' && scheduled ? getScheduleDates(draft.schedule) : []
  if (mode !== 'evaluation') {
    if (!draft.risks.length) dataIssue('Select at least one temporal risk dimension.')
    if (!draft.features.length) dataIssue('Add at least one economic indicator.')
    if (!scheduled && (!parseDay(draft.cutoff) || draft.cutoff > today)) dataIssue('Enter a valid historical forecast cutoff.')
    if (scheduled) {
      const { offset, frequency } = draft.schedule
      if (!scheduleDates.length) dataIssue('Enter ordered schedule bounds on the first day of each native period.')
      if (scheduleDates.length > 60) dataIssue('Shorten the schedule to at most 60 cutoffs.')
      if (!/^\d+$/.test(offset) || Number(offset) > 60) dataIssue('Set a whole-day cutoff offset from 0 to 60.')
      if (draft.features.some(({ indicator }) => indicator.frequency.toLowerCase() !== frequency)) {
        dataIssue('The schedule frequency must match every selected indicator’s native frequency.')
      }
      if (scheduleDates.length && scheduleDates.length <= 60 && /^\d+$/.test(offset) && Number(offset) <= 60) {
        const width = frequency === 'quarterly' ? 3 : 1
        const cutoffs = scheduleDates.map(date => isoDay(addDays(
          utcDate(date.getUTCFullYear(), date.getUTCMonth() + width, 0), Number(offset))))
        if (cutoffs.at(-1)! > today) dataIssue('All scheduled forecast cutoffs must be historical.')
        const pairs = draft.features.length * cutoffs.length
        const vintages = draft.features.filter(feature => feature.comparisonVintage || (feature.usage === 'reported' && feature.reportedVintage))
        const postCutoffPairs = draft.risks.includes('revision') ? vintages.reduce((count, feature) =>
          count + (feature.usage === 'reported' && feature.reportedVintage ? cutoffs.filter(cutoff => cutoff < feature.reportedVintage).length : 0), 0) : 0
        const reserve = draft.depth === 'full_feature_audit' && draft.risks.includes('availability') ? 3 * pairs : 0
        if (draft.features.length + 3 * pairs + 3 * draft.features.length * draft.risks.length + reserve + 3 * vintages.length + 2 * postCutoffPairs > 120) {
          dataIssue('Reduce indicators or shorten the historical period to fit the default query budget.')
        }
      }
    }
    for (const feature of draft.features) {
      const { id } = feature.indicator
      const start = parseDay(feature.observationStart)
      const end = parseDay(feature.observationEnd || feature.observationStart)
      if (!scheduled && (!start || !end || start > end || daysBetween(start, end) >= 366)) {
        dataIssue(`${id}: enter an observation date or an ordered range of at most 366 days.`)
      }
      if (feature.comparisonVintage && !parseDay(feature.comparisonVintage)) dataIssue(`${id}: enter a valid comparison vintage.`)
      if (feature.usage !== 'reported') continue
      if (feature.reportedVintage && !parseDay(feature.reportedVintage)) dataIssue(`${id}: enter a valid reported vintage.`)
      const dates = new Set<string>()
      for (const reported of [{ date: feature.reportedDate, value: feature.reportedValue }, ...feature.additionalReported]) {
        if (!reported.date && !reported.value) continue
        const validValue = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(reported.value.trim()) && Number.isFinite(Number(reported.value))
        const validDay = parseDay(reported.date) && (scheduled
          ? scheduleDates.some(date => isoDay(date) === reported.date)
          : start && end && feature.observationStart <= reported.date && reported.date <= (feature.observationEnd || feature.observationStart))
        if (!validValue || !validDay) dataIssue(`${id}: pair the reported value with a valid observation date in scope.`)
        if (dates.has(reported.date)) dataIssue(`${id}: reported observation dates must be unique.`)
        dates.add(reported.date)
      }
    }
  }
  if (mode !== 'feature') {
    if (draft.path !== 'plan' && !['continuous', 'binary'].includes(draft.model.target_type ?? '')) {
      modelIssue('Select a continuous or binary target to compute prediction metrics.')
    }
    if (draft.path !== 'plan') {
      for (const message of predictionPreparation(draft).issues) modelIssue(message)
    }
    if (draft.metrics.length && (draft.primary || draft.secondary)) {
      const chosen = [draft.primary, ...metricIds(draft.secondary)].filter(Boolean)
      for (const metric of chosen) {
        const definition = draft.metrics.find(item => item.metric_id === metric)
        if (!definition && metric !== draft.custom.name.trim()) modelIssue(`Metric ${metric} is incompatible or unavailable for the selected task and target.`)
        if (draft.path !== 'plan' && definition && definition.implementation_status !== 'computable') {
          modelIssue(`Metric ${metric} is configuration only.`)
        }
      }
    }
    if (draft.metricParameters.trim() && !parseMetricParameters(draft.metricParameters)) {
      modelIssue('Enter metric parameters as a JSON object keyed by metric ID.')
    }
    if (metricIds(draft.secondary).length > 20) modelIssue('Use at most 20 secondary metrics.')
    if (Boolean(draft.custom.name.trim()) !== Boolean(draft.custom.definition.trim())) {
      modelIssue('Provide both a custom metric name and its definition.')
    }
  }
  return issues
}

export function buildAuditRequest(mode: AuditMode, draft: AuditDraft, issues = checkDraft(mode, draft)): AuditRequest | null {
  if (issues.length) return null
  const data = mode !== 'evaluation'
  const evaluate = mode !== 'feature'
  const scheduled = data && draft.granularity === 'historical_schedule'
  const model = Object.fromEntries(Object.entries(draft.model).flatMap(([key, value]) =>
    typeof value === 'string' && value.trim() ? [[key, value.trim()]] : [])) as unknown as ModelSpecification
  const request: AuditRequest = {
    mode: 'custom', granularity: scheduled ? 'historical_schedule' : 'single_cutoff', depth: data ? draft.depth : 'quick_check',
    dimensions: [...(data ? draft.risks : []), ...(evaluate ? ['model_impact' as const] : [])],
    forecast_cutoff: data && !scheduled ? draft.cutoff : undefined,
    schedule: scheduled ? { start_period: draft.schedule.start, end_period: draft.schedule.end,
      frequency: draft.schedule.frequency, offset_days: Number(draft.schedule.offset) } : undefined,
    features: data ? draft.features.map(feature => ({
      name: feature.indicator.title, series_id: feature.indicator.id, usage: feature.usage,
      observation_start: scheduled ? undefined : feature.observationStart,
      observation_end: !scheduled && feature.observationEnd ? feature.observationEnd : undefined,
      actual_vintage: feature.usage === 'reported' ? feature.reportedVintage || undefined : undefined,
      actual_values: feature.usage === 'reported' ? [{ date: feature.reportedDate, value: feature.reportedValue }, ...feature.additionalReported]
        .filter(row => row.value.trim()).map(row => ({ observation_date: row.date, value: row.value.trim() })) : undefined,
      comparison_vintage: feature.comparisonVintage || undefined,
    })) : [],
    model_specification: includeModel(mode, draft) ? model : undefined,
    evaluation_mode: evaluate ? draft.path === 'plan' ? 'evaluation_plan' : 'provided_predictions' : undefined,
    evaluation_configuration: evaluate ? {
      primary_metric: draft.primary || undefined, metric_config: evaluationParameters(draft), secondary_metrics: metricIds(draft.secondary),
      evaluation_objective: draft.evaluationObjective.trim() || undefined,
      custom_metrics: draft.custom.name.trim() ? [{
        name: draft.custom.name.trim(), definition: draft.custom.definition.trim(), optimization_direction: draft.custom.direction,
      }] : undefined,
    } : undefined,
    prediction_outputs: evaluate && draft.path !== 'plan' ? predictionPreparation(draft).outputs : undefined,
    remediation: evaluate && draft.remediation ? { include_remediation_recommendations: true, inspect_predefined_remediation: false } : undefined,
    instructions: draft.instructions.trim() || undefined,
  }
  return request
}

export function selectedMetricDefinitions(draft: AuditDraft) {
  const explicit = [draft.primary, ...metricIds(draft.secondary)].filter(Boolean)
  const chosen = explicit.length ? explicit : draft.custom.name.trim() ? [] : draft.metricDefaults
  return draft.metrics.filter(metric => chosen.includes(metric.metric_id))
}

export function evaluationParameters(draft: AuditDraft) {
  const result: Record<string, Record<string, unknown>> = { ...parseMetricParameters(draft.metricParameters) }
  if (draft.model.target_type === 'binary') {
    for (const metric of selectedMetricDefinitions(draft)) {
      const config = { ...result[metric.metric_id] }
      if (draft.positiveLabel.trim() && metric.required_parameters.includes('positive_label')) config.positive_label = draft.positiveLabel
      if (draft.threshold.trim() && metric.optional_parameters.includes('threshold')) {
        config.threshold = Number(draft.threshold)
        if (draft.thresholdSource) config.threshold_source = draft.thresholdSource
      }
      if (Object.keys(config).length) result[metric.metric_id] = config
    }
  }
  return result
}

export function predictionPreparation(draft: AuditDraft) {
  const comparison = draft.path === 'compare'
  return mappedPredictions(comparison ? draft.datasets : draft.datasets.slice(0, 1), {
    comparison, binary: draft.model.target_type === 'binary', requiresCutoff: draft.model.prediction_task === 'time_series_forecasting' || !!draft.model.forecast_horizon,
    target: draft.model.prediction_target, units: draft.model.target_units, metrics: selectedMetricDefinitions(draft),
    parameters: evaluationParameters(draft),
  })
}

export const oversizedAudit = exceedsBodyLimit

export function parseMetricParameters(value: string): Record<string, Record<string, unknown>> | null {
  if (!value.trim()) return null
  try {
    const params: unknown = JSON.parse(value)
    return params && typeof params === 'object' && !Array.isArray(params) &&
      Object.values(params).every(item => item && typeof item === 'object' && !Array.isArray(item) &&
        Object.values(item).every(value => typeof value === 'string' || typeof value === 'boolean' || (typeof value === 'number' && Number.isFinite(value))))
      ? params as Record<string, Record<string, unknown>> : null
  } catch {
    return null
  }
}
