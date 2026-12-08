import type { Cohort, InvestigationReport } from '../api/contracts'
import { featureInfo, historicalRows, list, object, records, reportMetrics, revisionRows, text } from './reportData.ts'

export function spreadsheetCell(value: unknown) {
  if (value === undefined || value === null) return ''
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : ''
  const raw = Array.isArray(value) ? value.join(' | ') : typeof value === 'object' ? JSON.stringify(value) : String(value)
  const numeric = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(raw)
  let prefix = 0
  while (prefix < raw.length && (raw.charCodeAt(prefix) < 32 || /\s/u.test(raw[prefix]))) prefix += 1
  const safe = (!numeric && /^[=+\-@＝＋－＠]/u.test(raw.slice(prefix))) || /^[\t\r\n]/u.test(raw) ? "'" + raw : raw
  return '"' + safe.replaceAll('"', '""') + '"'
}

export const csv = (header: readonly string[], rows: readonly unknown[][]) =>
  [header, ...rows].map(row => row.map(spreadsheetCell).join(',')).join('\r\n') + '\r\n'

export function featureCsv(report: InvestigationReport) {
  const rows = historicalRows(report).map(item => [
    item.series_id, item.dimension, item.observation_date, item.reference_start, item.reference_end, item.forecast_cutoff,
    item.first_recorded_release, item.publication_lag_days, item.point_in_time_value, item.comparison_vintage,
    item.comparison_value, item.signed_difference, item.absolute_difference, item.units, item.availability, item.eligibility,
    item.risk_status, item.reported_revision_provenance, item.evidence_ids,
  ])
  const scheduled = list(report.schedule).length > 0
  if (!scheduled) records(report.features).forEach((feature, index) => {
    const info = featureInfo(report, index)
    const revisions = revisionRows(report, index)
    const lags = records(feature.publication_lag)
    const alternatives = records(feature.recommended_eligible_alternatives)
    for (const item of lags) rows.push([info.series_id, 'availability', item.observation_date, item.observation_date,
      item.reference_end, report.forecast_cutoff, item.first_recorded_release, item.first_recorded_lag_days, null, null,
      null, null, null, info.units, feature.historical_availability, feature.feature_eligibility,
      object(feature.usage_status_by_dimension).availability, info.usage, item.evidence_id])
    for (const item of alternatives) rows.push([info.series_id, 'eligible_alternative', item.recommended_observation_date,
      null, null, item.cutoff, null, null, item.point_in_time_value, null, null, null, null, item.units,
      null, 'verified_alternative', null, info.usage, item.evidence_id])
    for (const item of revisions) rows.push([info.series_id, 'revision', item.observation_date, null, null,
      item.forecast_cutoff, null, null, item.point_in_time_value, item.comparison_vintage, item.comparison_value,
      item.signed_difference, item.absolute_difference, item.units, null, null, object(feature.usage_status_by_dimension).revision,
      info.usage, item.evidence_ids])
    if (!revisions.length || !lags.length) for (const dimension of report.configuration.dimensions) {
      if (dimension === 'model_impact' || dimension === 'revision' && revisions.length || dimension === 'availability' && lags.length) continue
      const findings = records(feature[dimension === 'availability' ? 'availability_findings' : 'revision_findings'])
      rows.push([info.series_id, dimension, null, info.observation_start, info.observation_end, report.forecast_cutoff,
        null, null, null, info.comparison_vintage, null, null, null, info.units, feature.historical_availability, feature.feature_eligibility,
        object(feature.usage_status_by_dimension)[dimension], info.usage, findings.flatMap(item => list(item.evidence_ids))])
    }
  })
  return csv(['series_id', 'dimension', 'observation_date', 'observation_start', 'observation_end', 'forecast_cutoff',
    'first_recorded_release', 'publication_lag_days', 'point_in_time_value', 'comparison_vintage', 'comparison_value',
    'signed_difference', 'absolute_difference', 'units', 'availability', 'eligibility', 'risk_status', 'usage_or_provenance', 'evidence_ids'], rows)
}

export function metricCsv(report: InvestigationReport) {
  const evaluation = object(report.model_evaluation)
  return csv(['variant', 'metric_id', 'value', 'units', 'optimization_direction', 'sample_size', 'status', 'reason', 'evidence_ids'],
    reportMetrics(evaluation).map(item => [item.variant, item.metric_id, item.value, item.units, item.optimization_direction,
      item.sample_size, item.status, item.reason, evaluation.evidence_ids]))
}

export function comparisonCsv(report: InvestigationReport) {
  const evaluation = object(report.model_evaluation)
  return csv(['first_variant', 'second_variant', 'metric_id', 'first_value', 'second_value', 'signed_difference', 'absolute_difference',
    'relative_difference_percent', 'status', 'sample_size', 'target', 'units', 'comparison_kind', 'evidence_ids'],
    records(evaluation.comparisons).map(item => [item.first_variant, item.second_variant, item.metric_id, item.first_value,
      item.second_value, item.signed_difference, item.absolute_difference, item.relative_difference_percent, item.comparison_status,
      evaluation.sample_size, evaluation.prediction_target, evaluation.target_units, evaluation.comparison_kind, evaluation.evidence_ids]))
}

export function experimentCsv(cohort: Cohort) {
  return csv(['cohort', 'model', 'rmse_percentage_points', 'mse_squared_percentage_points', 'mae_percentage_points', 'r_squared', 'sample_size'],
    cohort.models.map(model => [cohort.key, model.id, model.metrics.rmse, model.metrics.mse, model.metrics.mae, model.metrics.r_squared, cohort.sampleSize]))
}

export function download(filename: string, data: string, media: 'text/csv' | 'application/json') {
  const url = URL.createObjectURL(new Blob([data], { type: media + ';charset=utf-8' }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export const reportFilename = (report: InvestigationReport) => 'chronoguard-audit-' + text(report.run_id, 'report').replace(/[^a-zA-Z0-9_-]/g, '').slice(0, 40)
