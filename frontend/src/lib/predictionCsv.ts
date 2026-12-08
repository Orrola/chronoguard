import { parse } from 'csv-parse/browser/esm/sync'
import type { AuditRequest, MetricDefinition, PredictionOutput } from '../api/contracts'

export const rowLimit = 10_000
export const bodyLimit = 4 * 1024 * 1024
export const outputFields = ['evaluation_ids', 'y_true', 'y_pred', 'y_score', 'y_probability', 'forecast_cutoffs'] as const
export type OutputField = typeof outputFields[number]
export type Variant = 'naive' | 'lag_adjusted' | 'point_in_time'
export interface CsvDataset {
  name: string
  headers: string[]
  rows: string[][]
  columns: Partial<Record<OutputField, string>>
  variant: Variant
}

export function readPredictionCsv(text: string): Pick<CsvDataset, 'headers' | 'rows'> {
  if (new TextEncoder().encode(text).length > bodyLimit) throw new Error('CSV exceeds the 4 MiB input limit.')
  let rows: string[][]
  try {
    rows = parse(text, { bom: true, to: rowLimit + 2, max_record_size: 64 * 1024 })
  } catch (failure) {
    const line = failure && typeof failure === 'object' && 'lines' in failure && typeof failure.lines === 'number' ? failure.lines : null
    throw new Error(line ? `Invalid CSV at line ${line}. Check quoting and column count.` : 'Invalid CSV. Check quoting, record size, and column count.', { cause: failure })
  }
  const headers = rows.shift()?.map(value => value.trim())
  if (!headers || !rows.length) throw new Error('The CSV must contain a header and at least one data row.')
  if (headers.length > 100 || headers.some(header => !header || header.length > 256) || new Set(headers).size !== headers.length) {
    throw new Error('Use up to 100 uniquely named, nonempty columns.')
  }
  if (rows.length > rowLimit) throw new Error('A dataset may contain at most 10,000 rows.')
  return { headers, rows }
}

const aliases: Record<OutputField, string[]> = {
  evaluation_ids: ['evaluation_id', 'evaluation_ids', 'id', 'observation_id'],
  y_true: ['y_true', 'actual', 'actual_outcome', 'actual_label', 'label'],
  y_pred: ['y_pred', 'prediction', 'predicted', 'predicted_value', 'predicted_label'],
  y_score: ['y_score', 'score', 'prediction_score'],
  y_probability: ['y_probability', 'probability', 'prediction_probability'],
  forecast_cutoffs: ['forecast_cutoff', 'forecast_cutoffs', 'cutoff'],
}

export function suggestMapping(headers: string[]): CsvDataset['columns'] {
  return Object.fromEntries(Object.entries(aliases).flatMap(([field, names]) => {
    const column = headers.find(header => names.includes(header.toLowerCase().replace(/\s+/g, '_')))
    return column ? [[field, column]] : []
  }))
}

export const validDate = (value: string) => /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(value) && !value.startsWith('0000')
  && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value

function numberCell(value: string) {
  return /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(value) && Number.isFinite(Number(value)) ? Number(value) : null
}

export interface CsvEvaluation {
  comparison: boolean
  binary: boolean
  requiresCutoff: boolean
  target?: string
  units?: string
  metrics: MetricDefinition[]
  parameters: Record<string, Record<string, unknown>>
}

export function mappedPredictions(datasets: CsvDataset[], configuration: CsvEvaluation): {
  outputs: PredictionOutput[]; issues: string[]
} {
  const { binary, comparison, metrics, parameters, target, units } = configuration
  const issues: string[] = []
  const outputs: PredictionOutput[] = []
  if (comparison ? datasets.length < 2 || datasets.length > 3 : datasets.length !== 1) {
    issues.push(comparison ? 'Upload two or three matched CSV datasets.' : 'Upload one prediction CSV dataset.')
  }
  if (comparison && (!target?.trim() || !units?.trim())) issues.push('Enter a shared prediction target and target units for comparison.')
  if (comparison && new Set(datasets.map(dataset => dataset.variant)).size !== datasets.length) {
    issues.push('Select a distinct temporal variant for each dataset.')
  }
  const needsCutoffs = comparison && (configuration.requiresCutoff || datasets.some(dataset => dataset.columns.forecast_cutoffs))
  for (const [index, dataset] of datasets.entries()) {
    const prefix = `Dataset ${index + 1}`
    const firstIssue = issues.length
    const mapping = dataset.columns
    const demanded = new Set<OutputField>(['y_true'])
    if (!binary) demanded.add('y_pred')
    if (comparison) demanded.add('evaluation_ids')
    if (needsCutoffs) demanded.add('forecast_cutoffs')
    for (const metric of metrics) {
      const params = parameters[metric.metric_id] ?? {}
      for (const name of metric.required_parameters) {
        if (params[name] === undefined || params[name] === '') issues.push(`${prefix}: configure ${name} for ${metric.display_name}.`)
      }
      for (const field of metric.required_inputs) {
        if (field === 'y_pred or explicit threshold and scores or probabilities') {
          if (params.threshold !== undefined && (typeof params.threshold !== 'number' || !Number.isFinite(params.threshold))) {
            issues.push(`${prefix}: set a finite decision threshold for ${metric.display_name}.`)
          }
          if (params.threshold === undefined) demanded.add('y_pred')
          else {
            const source = params.threshold_source === 'score' || (!mapping.y_probability && params.threshold_source !== 'probability') ? 'y_score' : 'y_probability'
            demanded.add(source)
            if (source === 'y_probability' && typeof params.threshold === 'number' && (params.threshold < 0 || params.threshold > 1)) {
              issues.push(`${prefix}: use a probability threshold from 0 to 1.`)
            }
          }
        } else if (field === 'y_score or y_probability') demanded.add(mapping.y_score ? 'y_score' : 'y_probability')
        else if (outputFields.includes(field as OutputField)) demanded.add(field as OutputField)
      }
    }
    for (const field of demanded) if (!mapping[field]) issues.push(`${prefix}: map ${fieldLabel(field, binary).toLowerCase()}.`)
    if (!dataset.name.trim() || dataset.name.trim().length > 120) issues.push(`${prefix}: enter a dataset name of at most 120 characters.`)
    const selected = Object.values(mapping).filter(Boolean)
    if (new Set(selected).size !== selected.length) issues.push(`${prefix}: map each prediction field to a distinct CSV column.`)
    if (issues.length > firstIssue) continue
    const mapped: Partial<Record<OutputField, (string | number)[]>> = {}
    for (const field of outputFields) {
      const column = dataset.headers.indexOf(mapping[field] ?? '')
      if (column < 0) continue
      const values: (number | string)[] = []
      const identities = new Set<string>()
      for (const [rowIndex, cells] of dataset.rows.entries()) {
        const raw = cells[column]
        const value = field === 'evaluation_ids' || (binary && (field === 'y_true' || field === 'y_pred')) ? raw : raw.trim()
        let error = ''
        let parsed: string | number = value
        if (!value.trim()) error = 'is empty'
        else if (field === 'evaluation_ids') {
          if (value.length > 256) error = 'exceeds 256 characters'
          else if (identities.has(value)) error = 'duplicates an earlier evaluation identity'
          identities.add(value)
        } else if (field === 'forecast_cutoffs') {
          if (!validDate(value)) error = 'must be a valid YYYY-MM-DD date'
        } else if (binary && (field === 'y_true' || field === 'y_pred')) {
          if (value.length > 256) error = 'exceeds 256 characters'
        } else {
          const numeric = numberCell(value)
          if (numeric === null) error = 'must be a finite number'
          else if (field === 'y_probability' && (numeric < 0 || numeric > 1)) error = 'must be between 0 and 1'
          else parsed = numeric
        }
        if (error) {
          issues.push(`${prefix}, record ${rowIndex + 2}, ${mapping[field]}: value ${error}.`)
          break
        }
        values.push(parsed)
      }
      mapped[field] = values
    }
    if (binary) {
      const observed = new Set([...(mapped.y_true ?? []), ...(mapped.y_pred ?? [])])
      if (observed.size > 2) issues.push(`${prefix}: binary outcome and prediction columns contain more than two labels.`)
      const positives = metrics.map(metric => parameters[metric.metric_id]?.positive_label).filter(label => label !== undefined)
      if (positives.some(label => typeof label !== 'string' || new Set([...observed, label]).size > 2)) {
        issues.push(`${prefix}: enter a positive label matching the CSV label encoding.`)
      }
    }
    if (issues.length === firstIssue) outputs.push({
      ...mapped, forecast_cutoffs: mapped.forecast_cutoffs as string[] | undefined, source: dataset.name.trim(),
      variant: comparison ? dataset.variant : undefined, prediction_target: target?.trim() || undefined, target_units: units?.trim() || undefined,
    })
  }

  if (comparison && !issues.length) {
    const indexRows = (output: PredictionOutput) => new Map(output.evaluation_ids?.map((id, index) => [
      id, [output.y_true?.[index], output.forecast_cutoffs?.[index]],
    ]))
    const reference = indexRows(outputs[0])
    for (const [index, output] of outputs.slice(1).entries()) {
      const candidate = indexRows(output)
      if (candidate.size !== reference.size || [...reference.keys()].some(id => !candidate.has(id))) {
        issues.push(`Dataset ${index + 2}: evaluation identities differ from Dataset 1.`)
      } else if ([...reference].some(([id, [actual, cutoff]]) =>
        actual !== candidate.get(id)?.[0] || cutoff !== candidate.get(id)?.[1])) {
        issues.push(`Dataset ${index + 2}: actual outcomes or forecast cutoffs differ for matching identities.`)
      }
    }
  }
  return { outputs, issues }
}

export function fieldLabel(field: OutputField, binary: boolean) {
  const labels = { evaluation_ids: 'Evaluation identity', y_true: binary ? 'Actual label' : 'Actual outcome',
    y_pred: binary ? 'Predicted label' : 'Predicted value', y_score: 'Prediction score',
    y_probability: 'Predicted probability', forecast_cutoffs: 'Forecast cutoff column' }
  return labels[field]
}

export const exceedsBodyLimit = (request: AuditRequest) => new TextEncoder().encode(JSON.stringify(request)).length > bodyLimit
