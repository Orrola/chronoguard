import type { InvestigationReport } from '../api/contracts'

export type Row = Record<string, unknown>
export const object = (value: unknown): Row => value && typeof value === 'object' && !Array.isArray(value) ? value as Row : {}
export const list = (value: unknown): unknown[] => Array.isArray(value) ? value : []
export const records = (value: unknown): Row[] => list(value).map(object)
export const strings = (value: unknown): string[] => list(value).filter((item): item is string => typeof item === 'string')
export const text = (value: unknown, fallback = 'Unavailable'): string =>
  typeof value === 'string' && value !== '' ? value : typeof value === 'number' || typeof value === 'boolean' ? String(value) : fallback
export const label = (value: unknown) => text(value).replaceAll('_', ' ')
export const shown = (value: unknown) => value !== null && value !== undefined && value !== ''
export const percent = (value: unknown) => shown(value) && Number.isFinite(Number(value)) ? `${(Number(value) * 100).toFixed(1)}%` : 'Unavailable'
export function precise(value: unknown) {
  if (typeof value === 'string' && value.length > 14 && /^[+-]?[0-9]+\.[0-9]+$/.test(value) && Number.isFinite(Number(value))) {
    return String(Number(Number(value).toPrecision(9)))
  }
  return typeof value === 'number' ? String(Number(value.toPrecision(9))) : text(value)
}

export function featureInfo(report: InvestigationReport, index: number) {
  const raw = records(report.configuration.feature_inputs)[index]
  const resolved = records(report.resolved_indicators).find(item => item.feature_index === index)
  return { ...raw, ...resolved }
}

export function historicalRows(report: InvestigationReport): Row[] {
  return records(report.historical_results).flatMap(batch => records(batch.rows).map(row => ({
    ...row, ...object(row.schedule), dimension: text(batch.role), risk_status: object(row.risk).status,
  })))
}

export function revisionRows(report: InvestigationReport, index: number): Row[] {
  return Object.values(report.evidence_registry).map(object).filter(item =>
    item.feature_index === index && item.query_mode === 'as_of_latest_comparison').flatMap(evidence =>
    records(object(evidence.details).comparisons).map(row => ({
      ...row, comparison_vintage: object(evidence.details).comparison_vintage, evidence_ids: [evidence.evidence_id, row.as_of_evidence_id, row.comparison_evidence_id],
    })))
}

export function reportMetrics(evaluation: Row): Row[] {
  const metrics = records(evaluation.metrics)
  const byVariant: Row[] = Object.entries(object(evaluation.variant_results)).flatMap(([variant, result]) =>
    records(object(result).metrics).map(row => ({ ...row, variant })))
  return [...metrics, ...byVariant]
}

export function revealReportTarget(id: string) {
  let element = document.getElementById(id)
  while (element) {
    if (element instanceof HTMLDetailsElement) element.open = true
    element = element.parentElement?.closest('details') ?? null
  }
}
