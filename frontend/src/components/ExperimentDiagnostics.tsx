import { useState } from 'react'
import type { Cohort, ExperimentDiagnostics, Resource, SavedHyperparameters } from '../api/contracts'
import { formatDate } from '../lib/dates'
import { label, percent } from '../lib/reportData'
import { ModelMark, number } from './research'
import { DataTable, EmptyState, EvidenceReference, Field, Notice, Select } from './ui'

const names: Record<string, string> = {
  C_point_in_time_ols: 'C · Point-in-time OLS', D1_ablation_selected: 'D1 · Feature selection', D2_standard_ridge: 'D2 · Standard Ridge',
  D3_risk_aware_ridge: 'D3 · Risk-aware Ridge', D_selected: 'D · Selected strategy',
}
const dates = (values: (string | null)[]) => values.filter(Boolean).map(value => formatDate(value)).join(', ') || 'Unavailable'
const choices = (values: string[]) => [...new Set(values)]
const display = (value: string) => names[value] ?? label(value)

function FeatureTables({ data }: { data: ExperimentDiagnostics }) {
  const [period, setPeriod] = useState('historical')
  const exposures = data.exposure.filter(row => row.period === period)
  const [cutoff, setCutoff] = useState('')
  const current = exposures.some(row => row.cutoff === cutoff) ? cutoff : exposures.at(-1)?.cutoff ?? ''
  const [feature, setFeature] = useState('gdp_growth')
  const origins = choices(data.provenance.map(row => row.cutoff))
  const [provenanceCutoff, setProvenanceCutoff] = useState(origins.at(-1) ?? '')
  const [variant, setVariant] = useState('D3_risk_aware_ridge')
  const coefficients = data.coefficients.find(row => row.period === period && row.cutoff === current && row.variant === variant)
  return <div className="page-stack compact-stack">
    <section className="panel">
      <div className="panel-header"><div><h2>Feature revision exposure</h2><p>Matched transformed feature values at the fitting cutoff.</p></div></div>
      <div className="config-body">
        <div className="config-grid">
          <Field label="Diagnostics cohort"><Select value={period} onChange={event => setPeriod(event.target.value)}>
            <option value="historical">Historical</option><option value="out_of_time">2026 out-of-time</option>
          </Select></Field>
          <Field label="Fitting cutoff"><Select value={current} onChange={event => setCutoff(event.target.value)}>
            {choices(exposures.map(row => row.cutoff)).map(value => <option key={value}>{formatDate(value)}</option>)}
          </Select></Field>
        </div>
        <Notice>Revision exposure measures changes in matched transformed features. This diagnostic does not establish predictive importance.</Notice>
      </div>
      <DataTable label="Feature revision exposure at fitting cutoff"><thead><tr>
        {['Feature', 'Comparison vintage', 'Requested', 'Matched', 'Changed', 'Coverage', 'Exposure', 'Archive status'].map(value => <th key={value} scope="col">{value}</th>)}
      </tr></thead><tbody>{exposures.filter(row => row.cutoff === current).map(row => <tr key={row.feature}>
        <th scope="row">{label(row.feature)}</th><td>{formatDate(row.vintage)}</td><td>{row.requested}</td><td>{row.matched}</td>
        <td>{row.changed}</td><td>{percent(row.coverage)}</td><td>{percent(row.exposure)}</td><td>{label(row.status)}</td>
      </tr>)}</tbody></DataTable>
    </section>
    <section className="panel">
      <div className="panel-header"><div><h2>Observation and vintage lineage</h2><p>Inspect the original A/B/C feature inputs at a saved forecast cutoff.</p></div></div>
      <div className="config-body config-grid">
        <Field label="Lineage forecast cutoff"><Select value={provenanceCutoff} onChange={event => setProvenanceCutoff(event.target.value)}>
          {origins.map(value => <option key={value}>{formatDate(value)}</option>)}</Select></Field>
        <Field label="Lineage feature"><Select value={feature} onChange={event => setFeature(event.target.value)}>
          {choices(data.provenance.map(row => row.feature)).map(value => <option key={value} value={value}>{label(value)}</option>)}</Select></Field>
      </div>
      <DataTable label="Saved A/B/C observation and vintage lineage"><thead><tr>
        {['Model', 'Series', 'Selected quarter', 'Native observation dates', 'First recorded releases', 'Selection as of',
          'Value vintage', 'Returned intervals', 'Transformed value', 'Coverage'].map(value => <th key={value} scope="col">{value}</th>)}
      </tr></thead><tbody>{data.provenance.filter(row => row.cutoff === provenanceCutoff && row.feature === feature).map(row => <tr key={row.model}>
        <th scope="row"><ModelMark id={row.model} /></th><td><code>{row.series}</code></td>
        <td>{formatDate(row.observationStart)} to {formatDate(row.observationEnd)}</td>
        <td>{dates(row.observationDates)}</td><td>{dates(row.firstRecordedReleases)}</td><td>{formatDate(row.requestedVintage)}</td>
        <td>{row.valueVintage ? formatDate(row.valueVintage) : label(row.mode)}</td>
        <td>{row.vintageIntervals.map(interval => interval?.map(date => formatDate(date)).join(' to ')).filter(Boolean).join(', ') || 'Unavailable'}</td>
        <td>{number(row.value)}</td><td>{label(row.status)}</td>
      </tr>)}</tbody></DataTable>
    </section>
    <div className="two-columns">
      <section className="panel">
        <div className="panel-header"><div><h2>Fixed feature ablation</h2><p>Historical matched folds · descriptive sensitivity.</p></div></div>
        <DataTable label="Fixed feature ablation"><thead><tr><th scope="col">Fixed feature set</th><th scope="col">RMSE</th><th scope="col">MAE</th><th scope="col">n</th></tr></thead>
          <tbody>{data.ablation.map(row => <tr key={row.id}><th scope="row">{label(row.id.replace(/^ablation_/, ''))}</th>
            <td>{number(row.rmse)}</td><td>{number(row.mae)}</td><td>{row.sampleSize}</td></tr>)}</tbody></DataTable>
        <div className="config-body"><p className="field-note">Errors are in percentage points. The results do not identify causal contributions.</p></div>
      </section>
      <section className="panel">
        <div className="panel-header"><div><h2>Fold coefficient diagnostics</h2><p>{formatDate(current)} · fitted slopes and penalty weights.</p></div></div>
        <div className="config-body"><Field label="Coefficient model"><Select value={variant} onChange={event => setVariant(event.target.value)}>
          {choices(data.coefficients.map(row => row.variant)).map(name => <option value={name} key={name}>{display(name)}</option>)}
        </Select></Field></div>
        {coefficients ? <DataTable label="Saved coefficient diagnostics"><thead><tr><th scope="col">Feature</th><th scope="col">Standardized</th>
          <th scope="col">Original scale</th><th scope="col">Penalty weight</th></tr></thead>
          <tbody>{coefficients.features.map(row => <tr key={row.name}><th scope="row">{label(row.name)}</th><td>{number(row.standardized)}</td>
            <td>{number(row.original)}</td><td>{number(row.weight, 4)}</td></tr>)}</tbody></DataTable> :
          <EmptyState title="Coefficients unavailable">The saved fold has no coefficient record for this model.</EmptyState>}
      </section>
    </div>
    <div className="source-row"><EvidenceReference path="data/remediation/feature_risk_summary.csv" /><EvidenceReference path="data/demo/feature_provenance.csv" />
      <EvidenceReference path="data/remediation/coefficient_diagnostics.csv" /></div>
  </div>
}

export function FeatureDiagnostics({ resource }: { resource: Resource<ExperimentDiagnostics> }) {
  return resource.status === 'available' ? <FeatureTables data={resource.data} /> :
    <section className="panel"><EmptyState title="Feature diagnostics unavailable" state="error">{resource.reason}</EmptyState></section>
}

const parameters = (config: SavedHyperparameters) => [display(config.strategy), label(config.features), config.lambda, config.alpha]

export function SelectionDiagnostics({ resource, cohort }: { resource: Resource<ExperimentDiagnostics>; cohort: Cohort }) {
  const [choice, setChoice] = useState('')
  if (resource.status === 'unavailable') return <EmptyState title="Selection diagnostics unavailable" state="error">{resource.reason}</EmptyState>
  const { protocol, selections } = resource.data
  const rows = selections.filter(row => row.period === (cohort.key === 'historical' ? 'historical' : 'out_of_time'))
  const selected = rows.find(row => row.cutoff === choice) ?? rows.at(-1)
  return <div className="page-stack compact-stack">
    <section className="panel">
      <div className="panel-header"><div><h2>Frozen Model D selections</h2><p>Winning strategy and hyperparameters by forecast origin.</p></div></div>
      <DataTable label="Selected Model D hyperparameters"><thead><tr>
        {['Forecast origin', 'Selected family', 'Feature set', 'Lambda', 'Risk alpha', 'Inner RMSE', 'Training rows', 'Inner folds'].map(value => <th key={value} scope="col">{value}</th>)}
      </tr></thead><tbody>{rows.map(row => <tr key={row.cutoff}><th scope="row">{formatDate(row.cutoff)}</th>
        {parameters(row.selected).map((value, index) => <td key={index}>{value}</td>)}
        <td>{number(row.innerRmse)}</td><td>{row.trainingRows}</td><td>{row.innerCount}</td></tr>)}</tbody></DataTable>
      {selected && <div className="config-body">
        <Field label="Inspect inner-validation origin"><Select value={selected.cutoff} onChange={event => setChoice(event.target.value)}>
          {rows.map(row => <option key={row.cutoff}>{formatDate(row.cutoff)}</option>)}</Select></Field>
        <DataTable label="Inner-validation winners by family"><thead><tr>
          {['Candidate family', 'Feature set', 'Lambda', 'Risk alpha', 'Inner RMSE'].map(value => <th key={value} scope="col">{value}</th>)}
        </tr></thead><tbody>{selected.winners.map(row => <tr key={row.strategy}>{parameters(row).map((value, index) =>
          index === 0 ? <th scope="row" key={index}>{value}</th> : <td key={index}>{value}</td>)}<td>{number(row.innerRmse)}</td></tr>)}</tbody></DataTable>
      </div>}
    </section>
    <section className="panel preview-panel"><h2>Risk-aware weighting and selection</h2>
      <p><code>{protocol.risk_weight.formula}</code></p>
      <p>At least {protocol.risk_weight.minimum_matches} matched observations and {percent(protocol.risk_weight.minimum_coverage)} coverage. {protocol.risk_weight.fallback}</p>
      <p>{protocol.ridge_objective}</p><p>{protocol.selection}</p>
      <p className="field-note">Inner scores guide selection. Outer results evaluate the selected procedure separately.</p>
      <div className="source-row"><EvidenceReference path="data/remediation/selected_configurations.csv" /><EvidenceReference path="data/remediation/remediation_protocol.json" /></div>
    </section>
  </div>
}
