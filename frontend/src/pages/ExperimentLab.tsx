import diagnostics from 'virtual:chronoguard-diagnostics'
import { download, experimentCsv } from '../lib/exportData'
import { FeatureDiagnostics, SelectionDiagnostics } from '../components/ExperimentDiagnostics'
import { formatDate } from '../lib/dates'
import { ArrowRight, Beaker, BookOpen, CalendarRange, ChevronRight, FileCheck2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import type { Cohort, CohortKey, ExperimentProvenance, MetricKey, ModelId, Resource, SavedExperiment } from '../api/contracts'
import { workspaceClient } from '../api/client'
import { ForecastChart, PerformanceChart } from '../components/charts'
import { cohortTitles, MetricChange, metrics, MetricsTable, ModelMark, models, number, quarterLabel } from '../components/research'
import { Button, DataTable, EmptyState, EvidenceReference, Notice, PageHeader, SectionHeader, Status, Tabs, Tooltip } from '../components/ui'

const sections = [
  { id: 'overview', label: 'Overview' }, { id: 'performance', label: 'Forecast Performance' },
  { id: 'features', label: 'Feature Diagnostics' }, { id: 'remediation', label: 'Remediation Analysis' },
  { id: 'out-of-time', label: 'Out-of-time Validation' }, { id: 'provenance', label: 'Experiment Provenance' },
]

function CohortSwitcher({ cohort, select }: { cohort: CohortKey; select: (value: CohortKey) => void }) {
  return <div className="segment" role="group" aria-label="Evaluation cohort">
    {(['historical', 'outOfTime'] as const).map(key =>
      <button type="button" key={key} aria-pressed={key === cohort} onClick={() => select(key)}>{key === 'historical' ? 'Historical' : '2026 out-of-time'}</button>
    )}
  </div>
}

function PerformancePanel({ cohort, metric, setMetric }: { cohort: Cohort; metric: MetricKey; setMetric: (metric: MetricKey) => void }) {
  return <section className="panel comparison-panel" aria-labelledby="performance-comparison">
    <div className="panel-header"><div>
      <h2 id="performance-comparison">Model performance</h2>
      <p>{cohortTitles[cohort.key]} <span aria-hidden>·</span> {cohort.sampleSize} matched forecasts</p>
    </div><div className="segment" role="group" aria-label="Comparison metric">
      {(Object.keys(metrics) as MetricKey[]).map(key =>
        <button type="button" key={key} aria-pressed={key === metric} onClick={() => setMetric(key)}>{metrics[key].label}</button>
      )}
    </div></div>
    <div className="comparison-chart">
      <div className="chart-heading"><strong>{metrics[metric].label}</strong><span>{metrics[metric].direction}</span>
        <Tooltip label={metric === 'r_squared' ? 'Held-out R² can be negative when predictions perform worse than the held-out mean.' : 'Error metrics summarize matched forecasts in the displayed units.'} /></div>
      <PerformanceChart cohort={cohort} metric={metric} />
    </div>
    <MetricsTable cohort={cohort} current={metric} />
  </section>
}

function ComparisonSummary({ cohort }: { cohort: Cohort }) {
  const adverse = cohort.rmseChange > 0
  return <aside className="panel preview-panel comparison-summary">
    <div className="preview-heading"><ArrowRight size={17} aria-hidden /><h2>C → D comparison</h2></div>
    <p>Selected remediation versus the point-in-time baseline on the same forecast sample.</p>
    <div className="change-display"><MetricChange change={cohort.rmseChange} /></div>
    <dl className="detail-list">
      <div><dt>PIT baseline RMSE</dt><dd>{number(cohort.models.find(model => model.id === 'C')?.metrics.rmse ?? null)}</dd></div>
      <div><dt>Remediation RMSE</dt><dd>{number(cohort.models.find(model => model.id === 'D')?.metrics.rmse ?? null)}</dd></div>
    </dl>
    <Notice tone={adverse ? 'warning' : 'info'}>{cohort.key === 'historical' ?
      'Retrospective development evidence. These outcomes were inspected in earlier project stages.' :
      'The historical RMSE improvement was not reproduced. The small sample does not establish stable superiority.'}</Notice>
  </aside>
}

function ForecastTable({ cohort, errors = false }: { cohort: Cohort; errors?: boolean }) {
  return <DataTable label={errors ? 'Forecast errors by target quarter' : 'Forecasts and actuals by target quarter'}>
    <thead><tr><th scope="col">Target quarter</th><th scope="col">Forecast cutoff</th><th className="numeric" scope="col">Actual (%)</th>
      {cohort.models.map(({ id }) => <th className="numeric" scope="col" key={id}>Model {id}</th>)}
      {cohort.key === 'outOfTime' && <th scope="col">Coverage</th>}</tr></thead>
    <tbody>{cohort.quarters.map(row => <tr key={row.origin}>
      <th scope="row">{quarterLabel(row.targetStart)}</th><td className="font-mono">{formatDate(row.origin)}</td>
      <td className="numeric">{row.actual === null ? '—' : number(row.actual, 4)}</td>
      {cohort.models.map(({ id }) => {
        const prediction = row.predictions[id]
        return <td className="numeric" key={id}>{prediction === undefined || row.actual === null ? '—' :
          number(errors ? prediction - row.actual : prediction, 4)}</td>
      })}
      {cohort.key === 'outOfTime' && <td>{row.note ? <span className="small-text">{row.note}</span> : <Status value="computed" />}</td>}
    </tr>)}</tbody>
  </DataTable>
}

function Forecasts({ cohort }: { cohort: Cohort }) {
  const [errors, setErrors] = useState(false)
  return <section className="panel">
    <div className="panel-header"><div><h2>Forecasts by target quarter</h2><p>{errors ? 'Prediction minus realized yield · percentage points' : 'Actual and forecast U.S. 10-year Treasury yield · percent'}</p></div>
      <div className="segment" role="group" aria-label="Forecast view">
        <button type="button" aria-pressed={!errors} onClick={() => setErrors(false)}>Yield</button>
        <button type="button" aria-pressed={errors} onClick={() => setErrors(true)}>Errors</button>
      </div>
    </div>
    <div className="comparison-chart"><ForecastChart cohort={cohort} errors={errors} /></div><ForecastTable cohort={cohort} errors={errors} />
  </section>
}

function ModelProgression() {
  return <section aria-label="Model environments">
    <SectionHeader title="From temporal correction to remediation" />
    <div className="model-progression">
      {(Object.keys(models) as ModelId[]).map((id, index) =>
        <article key={id} className="panel progression-item">
          <ModelMark id={id} /><div><h3>{models[id].name}</h3><p>{models[id].information}</p></div>
          {index < 3 && <ChevronRight className="progression-arrow" size={17} aria-hidden />}
        </article>
      )}
    </div>
    <p className="field-note">A → B changes observation availability. B → C changes the vintage. C → D evaluates a time-ordered model-selection procedure on point-in-time data.</p>
  </section>
}

function RemediationAnalysis({ cohort }: { cohort: Cohort }) {
  return <div className="two-columns">
    <section className="panel"><div className="panel-header"><div><h2>Remediation candidates</h2><p>RMSE and MAE in percentage points. Lower is better.</p></div></div>
      <DataTable label="Saved remediation candidates">
        <thead><tr><th scope="col">Intervention</th><th className="numeric" scope="col">RMSE</th><th className="numeric" scope="col">MAE</th></tr></thead>
        <tbody>{[{ name: 'C · Point-in-time OLS', metrics: cohort.models.find(model => model.id === 'C')!.metrics },
          ...cohort.remediation.candidates, { name: 'D · Selected strategy', metrics: cohort.models.find(model => model.id === 'D')!.metrics }].map(({ name, metrics }) =>
          <tr key={name}><th scope="row">{name}</th><td className="numeric">{number(metrics.rmse)}</td><td className="numeric">{number(metrics.mae)}</td></tr>)}</tbody>
      </DataTable>
    </section>
    <section className="panel preview-panel"><div className="preview-heading"><Beaker size={16} aria-hidden /><h2>Inner-fold strategy selection</h2></div>
      <dl className="detail-list">{cohort.remediation.selection.map(item => <div key={item.name}><dt>{item.name}</dt><dd>{item.count} of {cohort.sampleSize}</dd></div>)}</dl>
      <Notice>Risk-aware Ridge is experimental. These comparisons do not establish a stable advantage over standard Ridge.</Notice>
    </section>
  </div>
}

function Provenance({ experiment }: { experiment: SavedExperiment }) {
  const [server, setServer] = useState<ExperimentProvenance>()
  const [error, setError] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    workspaceClient.experimentProvenance(controller.signal).then(setServer).catch(() => {
      if (!controller.signal.aborted) setError(true)
    })
    return () => controller.abort()
  }, [])
  const matching = server?.protocol_sha256 === experiment.protocolHash
  return <div className="two-columns">
    <section className="panel preview-panel"><div className="preview-heading"><BookOpen size={17} aria-hidden /><h2>Saved source artifacts</h2></div>
      <div className="source-list">{experiment.sources.map(path => <EvidenceReference key={path} path={path} />)}</div>
    </section>
    <section className="panel preview-panel"><div className="preview-heading"><FileCheck2 size={17} aria-hidden /><h2>Protocol and scope</h2></div>
      <dl className="detail-list"><div><dt>Protocol SHA-256</dt><dd><code className="hash">{experiment.protocolHash ?? 'Unavailable'}</code></dd></div>
        <div><dt>2026 scoring vintage</dt><dd className="font-mono">{formatDate(experiment.scoringVintage)}</dd></div></dl>
      {server && <Notice tone={matching ? 'info' : 'warning'}>{matching
        ? 'The API verified the same frozen protocol as the bundled experiment charts.'
        : 'The API protocol differs from the bundled chart evidence.'}</Notice>}
      {error && <Notice tone="warning">Server verification is unavailable. The charts use the verified build artifacts.</Notice>}
      <Notice>Historical forecasts are retrospective. The supplementary 2026 sample is small. Matched comparisons are descriptive and do not establish causal effects.</Notice>
    </section>
  </div>
}

function WithCohort({ resource, children }: { resource: Resource<Cohort>; children: (cohort: Cohort) => React.ReactNode }) {
  return resource.status === 'unavailable' ? <section className="panel"><EmptyState title="Saved evidence unavailable" state="error">{resource.reason}</EmptyState></section> : children(resource.data)
}

export function ExperimentLab() {
  const { experiment } = workspaceClient.readLocalArtifacts()
  const [tab, setTab] = useState('overview')
  const [period, setPeriod] = useState<CohortKey>('historical')
  const [metric, setMetric] = useState<MetricKey>('rmse')
  return <div className="page-stack">
    <PageHeader title="Experiment Lab" action={<span className="page-state"><i aria-hidden />Saved evidence</span>}>
      Compare time-aware model designs on the recorded next-quarter U.S. Treasury yield experiment.
    </PageHeader>
    <Tabs label="Experiment sections" options={sections} value={tab} onChange={setTab}>
      <div className="page-stack lab-content">
        {tab === 'overview' && <>
          <ModelProgression />
          <SectionHeader title="Evaluation cohort" action={<CohortSwitcher cohort={period} select={setPeriod} />} />
          <WithCohort resource={experiment[period]}>{data =>
            <div className="page-stack compact-stack"><div className="lab-grid"><PerformancePanel cohort={data} metric={metric} setMetric={setMetric} /><ComparisonSummary cohort={data} /></div>
              <div className="button-row"><Button variant="secondary" onClick={() => download('chronoguard-' + data.key + '-experiment.csv', experimentCsv(data), 'text/csv')}>Download cohort metrics CSV</Button></div></div>}
          </WithCohort>
        </>}
        {tab === 'performance' && <>
          <SectionHeader title="Forecast performance" action={<CohortSwitcher cohort={period} select={setPeriod} />} />
          <WithCohort resource={experiment[period]}>{data => <Forecasts cohort={data} />}</WithCohort>
        </>}
        {tab === 'features' && <FeatureDiagnostics resource={diagnostics} />}
        {tab === 'remediation' && <>
          <SectionHeader title="Remediation analysis" action={<CohortSwitcher cohort={period} select={setPeriod} />} />
          <WithCohort resource={experiment[period]}>{data => <>
            <RemediationAnalysis cohort={data} /><SelectionDiagnostics cohort={data} resource={diagnostics} />
          </>}</WithCohort>
        </>}
        {tab === 'out-of-time' && <WithCohort resource={experiment.outOfTime}>{data => <>
          <SectionHeader title={cohortTitles.outOfTime} description={`Scoring vintage ${formatDate(experiment.scoringVintage, 'unavailable')} · ${data.sampleSize} scored target quarters`}
            action={<CalendarRange size={19} aria-hidden />} />
          <Notice tone="warning">An incomplete target quarter is excluded from scoring. The small cohort cannot establish stable superiority.</Notice>
          <div className="lab-grid"><PerformancePanel cohort={data} metric={metric} setMetric={setMetric} /><ComparisonSummary cohort={data} /></div>
          <section className="panel"><div className="panel-header"><h2>Target-quarter coverage</h2></div><ForecastTable cohort={data} /></section>
        </>}</WithCohort>}
        {tab === 'provenance' && <Provenance experiment={experiment} />}
      </div>
    </Tabs>
  </div>
}
