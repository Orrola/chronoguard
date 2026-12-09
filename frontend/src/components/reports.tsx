import { useEffect, useState } from 'react'
import { Activity, ArrowDown, FileSearch } from 'lucide-react'
import type { AgentRole, AuditProgress, AuditRun, Dimension, InvestigationReport } from '../api/contracts'
import type { AuditMode } from '../lib/auditDraft'
import { formatTimestamp } from '../lib/dates'
import { agents, describeEvent, executionLabel, executionProgress } from '../lib/executionProgress'
import { EmptyState } from './ui'

const agentLabels = { lead: 'Lead Agent', availability: 'Availability Auditor', revision: 'Revision Auditor', model_impact: 'Model Impact Analyst' }
const label = (value: string) => value.replaceAll('_', ' ')
const roles = (roster: Dimension[]) => ['lead' as const, ...roster]

export function ExecutionPreview({ dimensions, events = [], run, connection, report }: {
  dimensions: Dimension[]; events?: AuditProgress[]; run?: AuditRun | null; connection?: string; report?: InvestigationReport | null
}) {
  const [clock, setClock] = useState(Date.now)
  const running = run?.status === 'running' || run?.status === 'accepted'
  useEffect(() => {
    if (!running) return
    const timer = setInterval(() => setClock(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [running])
  if (!run) return <section className="panel preview-panel" aria-label="Execution workspace">
    <div className="preview-heading"><Activity size={17} aria-hidden /><h2>Execution workspace</h2></div>
    <p>No investigation is running.</p><ul aria-label="Planned roles">{roles(dimensions).map(role => <li key={role}>{agentLabels[role]}</li>)}</ul>
  </section>
  const view = executionProgress(events, run, dimensions, connection === 'reconnecting')
  const started = run.started_at ? Date.parse(run.started_at) : NaN
  const last = run.finished_at ? Date.parse(run.finished_at) : Math.max(clock, started)
  const duration = Number.isFinite(last - started) ? Math.max(0, (last - started) / 1000) : null
  const historical = new Map(events.filter(event => event.event === 'historical_progress' && event.role && event.invocation_id)
    .map(event => [event.invocation_id, event]))
  const evidence = report ? Object.keys(report.evidence_registry).length : view.evidence.size
  const node = (role: AgentRole) => <div className={'execution-node execution-node--' + label(view.roster[role].state.toLowerCase()).replaceAll(' ', '-')}>
    <strong>{agents[role].title}</strong><span>{agents[role].specialty}</span><small>{view.roster[role].state}</small>
  </div>
  return <section className="panel execution-visual" aria-labelledby="execution-preview">
    <div className="preview-heading"><Activity size={17} aria-hidden /><h2 id="execution-preview">{running ? 'Investigation in progress' : 'Execution workspace'}</h2></div>
    {running && <p>ChronoGuard is investigating your research question using historical evidence and specialist analysis.</p>}
    <p role="status" className="execution-status">Investigation {executionLabel(run.status).toLowerCase()}{connection && connection !== 'closed' ? ' · Events ' + connection : ''}</p>
    <div className="execution-facts">
      {duration !== null && <span><strong>{duration.toFixed(2)} s</strong> elapsed</span>}
      {view.requested.size > 1 && <span><strong>{view.completed} of {view.requested.size - 1}</strong> specialist completions observed</span>}
      {(evidence > 0 || report) && <span><strong>{evidence}</strong> evidence records {report ? 'in report' : 'observed'}</span>}
    </div>
    <ol className="execution-phases" aria-label="Investigation phases">{view.phases.map(([name, status]) =>
      <li key={name} data-state={status}><span>{name}</span><strong>{status}</strong></li>)}</ol>
    <div className="execution-flow" role="group" aria-label="Observed agent routing">
      {node('lead')}
      <ArrowDown size={15} aria-hidden />
      {view.requested.has('availability') || view.requested.has('revision') ? <>
        {view.parallel && <strong className="execution-parallel">Parallel dispatch</strong>}
        <div className="execution-lanes">{(['availability', 'revision'] as const).filter(role => view.requested.has(role)).map(role => <div key={role}>{node(role)}</div>)}</div>
        <ArrowDown size={15} aria-hidden />
        <div className="execution-note">Lead Evidence Review · {view.review ? 'Observed' : 'Pending evidence'}</div>
        <ArrowDown size={15} aria-hidden />
      </> : null}
      {view.requested.has('model_impact') && <>{node('model_impact')}<ArrowDown size={15} aria-hidden /></>}
      <div className="execution-note">Final Report · {view.finalAvailable ? 'Available' : run.status === 'clarification_required'
        ? 'Not yet available' : run.status === 'failed' ? 'Unavailable' : 'Pending'}</div>
    </div>
    <div className="execution-cards" aria-label="Agent activity">{(Object.keys(agents) as AgentRole[]).map(role => {
      const agent = agents[role], observed = view.roster[role]
      return <article key={role}><h3>{agent.title} <span>— {agent.specialty}</span></h3>
        <p>{agent.description}</p><strong>{observed.state}</strong>
        {observed.latest && <p>{observed.latest}</p>}
        {(observed.calls > 0 || observed.evidence.size > 0 || observed.seconds !== undefined) && <small>{[
          observed.calls ? observed.calls + ' observed tool calls' : '',
          observed.evidence.size ? observed.evidence.size + ' evidence references' : '',
          observed.seconds !== undefined ? observed.seconds.toFixed(2) + ' s' : '',
        ].filter(Boolean).join(' · ')}</small>}
      </article>
    })}</div>
    {[...historical.values()].map(event => <p key={event.invocation_id}>Latest schedule checkpoint: {event.completed} of {event.requested} observation checks processed by {event.role ? agentLabels[event.role] : 'the backend'}.
      {' '}{typeof event.requested === 'number' && typeof event.completed === 'number' && <>{Math.max(0, event.requested - event.completed)} pending at this checkpoint.</>}</p>)}
    {events.length > 0 && <details className="execution-details"><summary>Execution Details</summary>
      <ol className="observed-events" aria-label="Observed backend events" tabIndex={0}>
        {[...events].reverse().map((event, index) => <li key={event.sequence ?? event.at + index}>
          <time dateTime={event.at}>{formatTimestamp(event.at)}</time> <strong>{label(event.event)}</strong>
          {event.role && <> · {agentLabels[event.role]}</>}
          {event.roles?.length ? <> · {event.roles.map(role => agentLabels[role]).join(', ')}</> : null}
          {event.parallel_requested && <> · Parallel dispatch</>}{event.follow_up && <> · Targeted follow-up</>}
          {event.tool && <> · <code>{event.tool}</code></>}{event.status && <> · {executionLabel(event.status)}</>}
          {!!event.evidence_ids?.length && <> · {event.evidence_ids.length} evidence references</>}
          <p>{describeEvent(event)}</p>
        </li>)}
      </ol>
    </details>}
  </section>
}

export function ReportSurface({ mode, dimensions, remediation }: {
  mode: AuditMode; dimensions: Dimension[]; remediation: boolean
}) {
  const sections = [
    { title: 'Executive Summary', visible: true, detail: 'Scope and findings.' },
    { title: 'Data Risk Diagnosis', visible: mode !== 'evaluation' && dimensions.length > 0, detail: 'Availability, eligibility, actual leakage, and revision exposure.' },
    { title: 'Model Evaluation & Impact', visible: mode !== 'feature', detail: 'Performance comparisons and controlled impact evidence.' },
    { title: 'Recommended Next Actions', visible: mode !== 'feature' && remediation, detail: 'Verified corrections, candidate improvements, and evaluated interventions.' },
    { title: 'Validation & Limitations', visible: true, detail: 'Evidence boundaries and validation status.' },
    { title: 'Supporting Evidence', visible: true, detail: 'Source records and evidence references.' },
    { title: 'Execution Trace', visible: true, detail: 'Observable execution events.' },
  ].filter(section => section.visible)

  return <section className="panel preview-panel" aria-labelledby="report-preview">
    <div className="preview-heading"><FileSearch size={17} aria-hidden /><h2 id="report-preview">Model Reliability Report</h2></div>
    <>
      <EmptyState title="No report yet">This outline previews the sections relevant to this investigation.</EmptyState>
      <ol className="report-outline">{sections.map(({ title, detail }) => <li key={title}><strong>{title}</strong><small>{detail}</small></li>)}</ol>
    </>
  </section>
}
