import { ArrowDownRight, ArrowUpRight, CircleMinus } from 'lucide-react'
import type { Cohort, MetricKey, ModelId } from '../api/contracts'
import { DataTable } from './ui'

export const models = {
  A: { name: 'Naive', short: 'Naive', color: '#b35860', tint: '#f8ebed', information: 'Current observation · latest vintage' },
  B: { name: 'Lag-adjusted', short: 'Lag-adjusted', color: '#a86b25', tint: '#fbf2e3', information: 'Eligible observation · latest vintage' },
  C: { name: 'Point-in-time', short: 'Point-in-time', color: '#296e98', tint: '#e9f2f8', information: 'Eligible observation · historical vintage' },
  D: { name: 'Selected remediation', short: 'Remediation', color: '#247a70', tint: '#e8f4f1', information: 'Point-in-time data · inner-selected strategy' },
} satisfies Record<ModelId, { name: string; short: string; color: string; tint: string; information: string }>

export const metrics = {
  rmse: { label: 'RMSE', unit: 'percentage points', direction: 'Lower is better' },
  mse: { label: 'MSE', unit: 'squared percentage points', direction: 'Lower is better' },
  mae: { label: 'MAE', unit: 'percentage points', direction: 'Lower is better' },
  r_squared: { label: 'Held-out R²', unit: 'unitless', direction: 'Higher is better' },
} satisfies Record<MetricKey, { label: string; unit: string; direction: string }>

export const cohortTitles = {
  historical: 'Historical walk-forward evaluation',
  outOfTime: 'Supplementary 2026 out-of-time evaluation',
}

export const number = (value: number | null, decimals = 6) => value === null ? 'Unavailable' : value.toFixed(decimals)
export { quarterLabel } from '../lib/dates'

export function ModelMark({ id }: { id: ModelId }) {
  return <span className="model-mark" style={{ color: models[id].color, background: models[id].tint }}>{id}</span>
}

export function MetricChange({ change }: { change: number }) {
  const Icon = change < 0 ? ArrowDownRight : change > 0 ? ArrowUpRight : CircleMinus
  return <span className={`metric-change ${change < 0 ? 'change--favorable' : change > 0 ? 'change--adverse' : ''}`}>
    <Icon size={15} aria-hidden />{(Math.abs(change) * 100).toFixed(2)}% {change < 0 ? 'lower RMSE' : change > 0 ? 'higher RMSE' : 'change in RMSE'}
  </span>
}

export function MetricsTable({ cohort, current }: { cohort: Cohort; current: MetricKey }) {
  return <DataTable label={`${cohortTitles[cohort.key]} model metrics`}>
    <thead><tr><th scope="col">Model</th>{Object.entries(metrics).map(([key, meta]) =>
      <th scope="col" className={`numeric ${key === current ? 'active-column' : ''}`} key={key}>{meta.label}</th>)}</tr></thead>
    <tbody>{cohort.models.map(({ id, metrics: values }) =>
      <tr key={id}><th scope="row"><span className="model-cell"><ModelMark id={id} />{models[id].name}</span></th>
        {Object.keys(metrics).map(key =>
          <td key={key} className={`numeric ${key === current ? 'active-column' : ''}`}>{number(values[key as MetricKey])}</td>
        )}
      </tr>
    )}</tbody>
  </DataTable>
}
