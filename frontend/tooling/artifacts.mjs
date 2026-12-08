/** Read and project only public presentation fields from the saved backend artifacts. */
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { parse } from 'csv-parse/sync'

export const sources = {
  baseline: 'data/demo/backtest_metrics.csv',
  baselinePredictions: 'data/demo/backtest_predictions.csv',
  manifest: 'data/remediation/remediation_manifest.json',
  protocol: 'data/remediation/remediation_protocol.json',
  historical: 'data/remediation/historical_results.json',
  historicalPredictions: 'data/remediation/historical_predictions.csv',
  outOfTime: 'data/remediation/out_of_time_results.json',
  outOfTimePredictions: 'data/remediation/out_of_time_predictions.csv',
  featureProvenance: 'data/demo/feature_provenance.csv',
  featureRisk: 'data/remediation/feature_risk_summary.csv',
  coefficients: 'data/remediation/coefficient_diagnostics.csv',
  selections: 'data/remediation/selected_configurations.csv',
  metadata: 'data/diagnostics/series_metadata.csv',
  vintages: 'data/diagnostics/vintage_coverage.csv',
}

const baselineModels = { naive: 'A', lag_adjusted: 'B', point_in_time: 'C' }
const candidateModels = { C_point_in_time_ols: 'C', D_selected: 'D' }
const candidateNames = {
  D1_ablation_selected: 'D1 · Feature ablation',
  D2_standard_ridge: 'D2 · Standard Ridge',
  D3_risk_aware_ridge: 'D3 · Risk-aware Ridge',
}
const auditNumber = value => {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim() && Number.isFinite(Number(value))) return Number(value)
  throw new Error('Invalid artifact number.')
}
const count = value => {
  const n = auditNumber(value)
  if (!Number.isSafeInteger(n) || n < 0) throw new Error('Invalid sample count.')
  return n
}
const date = value => {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value) || new Date(value).toISOString().slice(0, 10) !== value) {
    throw new Error('Invalid artifact date.')
  }
  return value
}
const approximately = (a, b) => Math.abs(a - b) <= 1e-9
const hash = content => createHash('sha256').update(content).digest('hex')
const csv = content => parse(content, { columns: true, bom: true, skip_empty_lines: true })
const metrics = row => {
  const rmse = auditNumber(row.rmse)
  return {
    rmse,
    mae: auditNumber(row.mae),
    mse: row.mse === undefined ? rmse ** 2 : auditNumber(row.mse),
    r_squared: row.r_squared === null || row.r_squared === '' ? null : auditNumber(row.r_squared),
  }
}
const quarterEnd = start => {
  const [year, month] = start.split('-').map(Number)
  return new Date(Date.UTC(year, month + 2, 0)).toISOString().slice(0, 10)
}

function projectPrediction(row, original) {
  const known = original ? baselineModels : candidateModels
  return {
    id: known[original ? row.dataset_version : row.variant],
    origin: date(original ? row.forecast_cutoff : row.origin),
    targetStart: date(original ? row.target_quarter_start : row.target_start),
    targetEnd: date(original ? row.target_quarter_end : row.target_end),
    actual: auditNumber(original ? row.actual_target : row.actual),
    value: auditNumber(original ? row.predicted_target : row.prediction),
  }
}

function projectCohort(key, report, originalRows, baselineRows, candidateRows) {
  const historical = key === 'historical'
  const sampleSize = count(report.sample_size)
  const models = historical
    ? originalRows.filter(row => baselineModels[row.dataset_version]).map(row => {
      if (count(row.predictions) !== sampleSize) throw new Error('Baseline sample mismatch.')
      return { id: baselineModels[row.dataset_version], metrics: metrics(row) }
    })
    : [{ id: 'C', metrics: metrics(report.metrics.C_point_in_time_ols) }]
  const c = models.find(model => model.id === 'C')
  const d = { id: 'D', metrics: metrics(report.metrics.D_selected) }
  const match = report.comparisons.find(row => row.baseline === 'C_point_in_time_ols' && row.candidate === 'D_selected' && row.metric === 'rmse')
  const stored = auditNumber(match.relative_improvement)
  if (!c || !sampleSize || !approximately(c.metrics.rmse, auditNumber(report.metrics.C_point_in_time_ols.rmse))
      || !approximately((c.metrics.rmse - d.metrics.rmse) / c.metrics.rmse, stored)) throw new Error('Comparison mismatch.')
  models.push(d)

  const origins = report.matched_origins.map(date)
  if (origins.length !== sampleSize || new Set(origins).size !== sampleSize) throw new Error('Forecast cohort mismatch.')
  const candidatePredictions = candidateRows.filter(row => candidateModels[row.variant]).map(row => projectPrediction(row, false))
  const predictions = [
    ...baselineRows.filter(row => baselineModels[row.dataset_version]).map(row => projectPrediction(row, true)),
    ...candidatePredictions.filter(row => !historical || row.id === 'D'),
  ]

  if (predictions.length !== sampleSize * models.length ||
      new Set(predictions.map(row => `${row.origin}/${row.id}`)).size !== predictions.length) throw new Error('Prediction cohort mismatch.')
  const quarters = origins.map(origin => {
    const rows = predictions.filter(row => row.origin === origin)
    const [first] = rows
    if (rows.length !== models.length || rows.some(row => row.targetStart !== first.targetStart ||
        row.targetEnd !== first.targetEnd || !approximately(row.actual, first.actual))) throw new Error('Prediction identity mismatch.')
    return { origin, targetStart: first.targetStart, targetEnd: first.targetEnd, actual: first.actual,
      predictions: Object.fromEntries(rows.map(row => [row.id, row.value])) }
  })
  for (const model of models) {
    const meanSquaredError = quarters.reduce((sum, row) => sum + (row.predictions[model.id] - row.actual) ** 2, 0) / sampleSize
    if (!approximately(model.metrics.rmse, Math.sqrt(meanSquaredError))) throw new Error('Stored RMSE mismatch.')
  }

  if (!historical) {
    for (const row of report.coverage.filter(row => row.actual === null)) {
      const targetStart = date(row.target_start)
      quarters.push({ origin: date(row.origin), targetStart, targetEnd: quarterEnd(targetStart), actual: null,
        predictions: {}, note: row.issue || row.forecast_issue || 'Saved outcome is unavailable.' })
    }
  }
  const candidates = Object.entries(candidateNames).map(([id, name]) => ({ name, metrics: metrics(report.metrics[id]) }))
  const selection = Object.entries(report.selected_strategy_frequency).map(([id, value]) => ({ name: candidateNames[id], count: count(value) }))
  if (selection.some(item => !item.name) || selection.reduce((sum, item) => sum + item.count, 0) !== sampleSize) {
    throw new Error('Invalid strategy selection cohort.')
  }
  return { key, sampleSize, models, rmseChange: -stored, quarters, remediation: { candidates, selection } }
}

/** @param {string} root @param {(path: string) => void} [watch] */
export function loadWorkspaceArtifacts(root, watch) {
  for (const path of Object.values(sources)) watch?.(resolve(root, path))
  const raw = path => readFileSync(resolve(root, path))
  const resource = (read, reason) => {
    try { return { status: 'available', data: read() } }
    catch { return { status: 'unavailable', reason } }
  }
  const manifest = resource(() => {
    const file = JSON.parse(raw(sources.manifest))
    if (file.protocol_sha256 !== hash(raw(sources.protocol))) throw new Error('Invalid frozen protocol.')
    return file
  }, 'The saved experiment manifest or frozen protocol could not be verified.')

  const verified = (path, field = 'artifact_sha256') => {
    if (manifest.status !== 'available') throw new Error('Experiment manifest unavailable.')
    const value = raw(path)
    if (manifest.data[field]?.[path.split('/').at(-1)] !== hash(value)) throw new Error('Artifact hash mismatch.')
    return value
  }
  let scoringVintage = null
  const historical = resource(() => projectCohort('historical', JSON.parse(verified(sources.historical)),
    csv(raw(sources.baseline)), csv(verified(sources.baselinePredictions, 'input_sha256')),
    csv(verified(sources.historicalPredictions))), 'The saved historical cohort could not be verified.')
  const outOfTime = resource(() => {
    const report = JSON.parse(verified(sources.outOfTime))
    const cohort = projectCohort('outOfTime', report, [], [], csv(verified(sources.outOfTimePredictions)))
    scoringVintage = date(report.scoring_vintage)
    return cohort
  }, 'The saved 2026 out-of-time cohort could not be verified.')

  const diagnostics = resource(() => {
    const optionalDate = value => value ? date(value) : null
    const provenance = csv(verified(sources.featureProvenance, 'input_sha256')).map(row => ({
      cutoff: date(row.forecast_cutoff), model: baselineModels[row.dataset_version], feature: row.feature_name, series: row.series_id,
      observationStart: optionalDate(row.selected_quarter_start), observationEnd: optionalDate(row.selected_quarter_end),
      observationDates: JSON.parse(row.component_observation_dates).map(optionalDate),
      requestedVintage: optionalDate(row.requested_as_of), valueVintage: optionalDate(row.value_requested_as_of),
      vintageIntervals: JSON.parse(row.returned_realtime_intervals).map(interval => interval?.map(optionalDate) ?? null),
      firstRecordedReleases: JSON.parse(row.first_recorded_release_dates).map(optionalDate),
      value: row.final_feature_value === '' ? null : auditNumber(row.final_feature_value), status: row.availability_status, mode: row.value_query_mode,
    }))
    const exposure = csv(verified(sources.featureRisk)).map(row => ({
      period: row.period, feature: row.feature, cutoff: date(row.fit_cutoff), vintage: date(row.comparison_vintage),
      matched: count(row.matched), changed: count(row.changed), requested: count(row.requested), coverage: auditNumber(row.coverage),
      exposure: row.exposure === '' ? null : auditNumber(row.exposure), status: row.status,
    }))
    const coefficients = csv(verified(sources.coefficients)).map(row => ({
      period: row.period, cutoff: date(row.origin), variant: row.variant,
      features: JSON.parse(row.features).map((name, index) => {
        const standardized = JSON.parse(row.standardized_coefficients)
        const original = JSON.parse(row.original_coefficients)
        const weights = JSON.parse(row.penalty_weights)
        return { name, standardized: auditNumber(standardized[index + 1]), original: auditNumber(original[index + 1]),
          weight: weights[index] === undefined ? null : auditNumber(weights[index]) }
      }),
    }))
    const configuration = ([strategy, features, lambda, alpha]) => ({
      strategy, features, alpha: auditNumber(alpha), lambda: auditNumber(lambda),
    })
    const selections = csv(verified(sources.selections)).map(row => ({
      period: row.period, cutoff: date(row.origin), trainingRows: count(row.training_size),
      innerCount: JSON.parse(row.inner_origins).map(date).length,
      selected: configuration(JSON.parse(row.selected)), innerRmse: auditNumber(row.selected_inner_rmse),
      winners: JSON.parse(row.winning_configurations).map(([settings, score]) => ({ ...configuration(settings), innerRmse: auditNumber(score) })),
    }))
    const historicalResult = JSON.parse(verified(sources.historical))
    const ablation = Object.entries(historicalResult.metrics).filter(([key]) => key.startsWith('ablation_')).map(([id, row]) => ({
      id, ...metrics(row), sampleSize: count(historicalResult.sample_size),
    }))
    const protocol = JSON.parse(raw(sources.protocol))
    return { provenance, exposure, coefficients, selections, ablation, protocol }
  }, 'Frozen feature and remediation diagnostics could not be verified.')

  const indicators = resource(() => {
    const archive = new Map(csv(raw(sources.vintages)).filter(row => row.status === 'OK').map(row =>
      [row.series_id, { start: date(row.earliest_vintage), end: date(row.latest_vintage), count: count(row.vintage_count) }]))
    const rows = csv(raw(sources.metadata)).filter(row => row.status === 'OK')
    if (!rows.length) throw new Error('No saved indicator metadata.')
    return rows.map(row => ({ id: row.series_id, title: row.title, frequency: row.frequency, units: row.units,
      adjustment: row.seasonal_adjustment, start: date(row.observation_start), end: date(row.observation_end), role: row.role,
      archive: archive.get(row.series_id) ?? null }))
  }, 'The saved FRED and ALFRED metadata snapshot is unavailable.')

  return { experiment: { historical, outOfTime, diagnostics, scoringVintage,
    protocolHash: manifest.status === 'available' ? manifest.data.protocol_sha256 : null,
    sources: Object.entries(sources).filter(([name]) => !['metadata', 'vintages'].includes(name)).map(([, path]) => path) }, indicators }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const workspace = loadWorkspaceArtifacts(fileURLToPath(new URL('../..', import.meta.url)))
  for (const key of ['historical', 'outOfTime']) {
    const cohort = workspace.experiment[key]
    console.log(key, cohort.status === 'available' ? {
      sample: cohort.data.sampleSize,
      rmse: Object.fromEntries(cohort.data.models.map(model => [model.id, model.metrics.rmse])),
      rmseChange: cohort.data.rmseChange,
    } : cohort.reason)
    if (cohort.status === 'unavailable') process.exitCode = 1
  }
}
