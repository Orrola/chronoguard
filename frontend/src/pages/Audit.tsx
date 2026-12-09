import { ArrowLeft, ArrowRight, ChevronDown, ClipboardCheck, Layers3, ShieldCheck, SlidersHorizontal } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useLocation, useOutletContext, useSearchParams } from 'react-router'
import { workspaceClient } from '../api/client'
import { useAuditRun } from '../lib/useAuditRun'
import { InvestigationAccess } from '../components/InvestigationAccess'
import { AuditData } from '../components/AuditData'
import { observationLabel } from '../components/ObservationField'
import { InvestigationFailure, ResearchReport } from '../components/ResearchReport'
import { ExecutionPreview, ReportSurface } from '../components/reports'
import { Button, Field, Notice, PageHeader, Status } from '../components/ui'
import { auditModes, auditStages, buildAuditRequest, checkDraft, evaluationLabels, formatRange, getAuditMode, getAuditStages, includeModel, metricIds, oversizedAudit, riskLabels, taskLabels } from '../lib/auditDraft'
import type { AuditDraft, AuditMode, AuditStage } from '../lib/auditDraft'
import { formatDate } from '../lib/dates'
import { useAuditDraft } from '../lib/useAuditDraft'
import { Conversation } from './Conversation'
import { resumable } from '../lib/useInvestigations'
import type { useInvestigations } from '../lib/useInvestigations'
import { ModelEvaluation, ModelFields } from './ModelEvaluation'

const modeIcons = { full: ShieldCheck, feature: Layers3, evaluation: SlidersHorizontal }
const depthLabels = { quick_check: 'Quick Check', full_feature_audit: 'Full Feature Audit' }

function ConfigurationSummary({ draft, mode, next, go, lifecycle }: {
  draft: AuditDraft; mode: AuditMode; next: AuditStage; go: (stage: AuditStage) => void; lifecycle: ReturnType<typeof useAuditRun>
}) {
  const issues = checkDraft(mode, draft)
  const scheduled = draft.granularity === 'historical_schedule'
  const hasModelDetails = Boolean(draft.model.model_type || draft.model.custom_model_name || draft.model.prediction_target)
  return <aside className="audit-config-summary page-stack compact-stack" aria-label="Configuration summary">
    <section className="panel">
      <div className="panel-header"><h2>Configuration summary</h2><ClipboardCheck size={18} aria-hidden /></div>
      <div className="config-body">
        <dl className="audit-summary-list">
          <div><dt>Investigation mode</dt><dd>{auditModes.find(option => option.id === mode)?.label}</dd></div>
          {mode !== 'evaluation' && <>
            <div><dt>{scheduled ? 'Historical schedule' : 'Forecast cutoff'}</dt><dd>{scheduled
              ? <>{draft.schedule.frequency === 'monthly' ? 'Monthly' : 'Quarterly'} · {formatRange(draft.schedule.start, draft.schedule.end)} · {draft.schedule.offset || 'Unset'}-day offset</>
              : formatDate(draft.cutoff, 'Date needed')}</dd></div>
            <div><dt>Indicators</dt><dd>{draft.features.length ? <ul>{draft.features.map(({ indicator, observationStart }) =>
              <li key={indicator.id}><code>{indicator.id}</code>{!scheduled && observationStart && <span>{observationLabel(observationStart, indicator.frequency)}</span>}</li>)}</ul>
              : 'None selected'}</dd></div>
            <div><dt>Risk dimensions</dt><dd>{draft.risks.map(risk => riskLabels[risk]).join(', ') || 'None selected'}</dd></div>
          </>}
          <div><dt>Model configuration</dt><dd>{!includeModel(mode, draft) ? 'Outside this scope'
            : hasModelDetails ? [draft.model.custom_model_name || draft.model.model_type, taskLabels[draft.model.prediction_task]].filter(Boolean).join(' · ')
              : taskLabels[draft.model.prediction_task] + ' task defaults'}</dd></div>
        </dl>
        <div className="audit-summary-readiness">
          <strong>{issues.length ? 'Inputs to complete' : 'Ready for review'}</strong>
          {issues.length > 0 && <ul>{[...new Set(issues.map(({ message }) => message === 'Enter a valid historical forecast cutoff.'
            ? 'Forecast cutoff date' : message))].map(message => <li key={message}>{message}</li>)}</ul>}
        </div>
        <Button onClick={() => go(next)}>Continue to {auditStages[next]}<ArrowRight size={15} aria-hidden /></Button>
      </div>
    </section>
    {(lifecycle.busy || lifecycle.run) && <ExecutionPreview dimensions={[
      ...(mode !== 'evaluation' ? draft.risks : []), ...(mode !== 'feature' ? ['model_impact' as const] : []),
    ]} run={lifecycle.run} events={lifecycle.events} report={lifecycle.report} connection={lifecycle.connection} />}
  </aside>
}

function Review({ mode, draft, go, lifecycle, online }: {
  mode: AuditMode; draft: AuditDraft; go: (stage: AuditStage) => void; lifecycle: ReturnType<typeof useAuditRun>; online: boolean
}) {
  const issues = checkDraft(mode, draft)
  const request = buildAuditRequest(mode, draft, issues)
  const oversized = request && oversizedAudit(request)
  const data = mode !== 'evaluation'
  const evaluate = mode !== 'feature'
  const model = includeModel(mode, draft)
  const scheduled = draft.granularity === 'historical_schedule'
  const remediation = evaluate && draft.remediation
  const primary = draft.primary || 'Task defaults'
  const secondary = metricIds(draft.secondary).join(', ')
  const limitations = evaluate && draft.path === 'plan'
    ? 'Evaluation planning can specify tests and recommendations. Numerical performance requires predictions and actual outcomes.'
    : evaluate ? 'Supplied predictions support descriptive comparisons. Temporal attribution requires controlled evidence.'
      : 'Feature-only audits assess availability, eligibility, or revisions within the selected scope. Model evaluation is outside this request.'
  const apiIssues = lifecycle.error?.fields ?? []
  const issueStage = (field: string): AuditStage => field.includes('feature') || field.includes('forecast') || field.includes('schedule')
    ? 'data' : mode === 'feature' ? 'data' : 'model'
  const retry = lifecycle.run?.status === 'failed' && request && !oversized && online && !lifecycle.busy
    ? () => { void lifecycle.submit(request) } : undefined
  return <div className="audit-review">
    <div className="page-stack compact-stack">
      <section className="panel">
        <div className="panel-header"><div><h2>Integrated request summary</h2><p>Review the configuration that will be submitted as one investigation.</p></div><ClipboardCheck size={19} aria-hidden /></div>
        <div className="config-body">
          <dl className="detail-list review-details">
            <div><dt>Investigation mode</dt><dd>{auditModes.find(option => option.id === mode)?.label}</dd></div>
            {data && <>
              <div><dt>Indicators</dt><dd>{draft.features.length ? draft.features.map(feature => <code key={feature.indicator.id}>{feature.indicator.id}</code>) : 'None selected'}</dd></div>
              <div><dt>Risk dimensions</dt><dd>{draft.risks.map(risk => riskLabels[risk]).join(', ') || 'None selected'}</dd></div>
              <div><dt>Forecast configuration</dt><dd>{scheduled
                ? <>{draft.schedule.frequency === 'monthly' ? 'Monthly' : 'Quarterly'} · {formatRange(draft.schedule.start, draft.schedule.end)} · {draft.schedule.offset || 'Unset'}-day offset</>
                : <>Single cutoff · <code>{formatDate(draft.cutoff, 'Not set')}</code></>}</dd></div>
              <div><dt>Audit depth</dt><dd>{depthLabels[draft.depth]}</dd></div>
            </>}
            {model && <>
              <div><dt>Model configuration</dt><dd>{[taskLabels[draft.model.prediction_task], draft.model.target_type,
                draft.model.custom_model_name || draft.model.model_type, draft.model.prediction_target].filter(Boolean).join(' · ')}</dd></div>
              {(draft.model.forecast_horizon || draft.model.target_units) && <div><dt>Horizon and units</dt><dd>{[draft.model.forecast_horizon, draft.model.target_units].filter(Boolean).join(' · ')}</dd></div>}
            </>}
            {evaluate && <>
              <div><dt>Evaluation mode</dt><dd>{evaluationLabels[draft.path]}</dd></div>
              <div><dt>Evaluation metrics</dt><dd>{primary}{secondary ? `; ${secondary}` : ''}{draft.custom.name.trim() ? `; ${draft.custom.name.trim()} (custom)` : ''}</dd></div>
              <div><dt>Remediation recommendations</dt><dd>{remediation ? 'Requested' : 'Not requested'}</dd></div>
            </>}
            {draft.instructions.trim() && <div><dt>Additional instructions</dt><dd>Provided</dd></div>}
          </dl>
          <Notice>{limitations}</Notice>
          {oversized && <Notice tone="warning">The mapped request exceeds 4 MiB. Shorten the CSV inputs or remove unused mapped columns.</Notice>}
          <p className="field-note">Saved A/B/C/D results are available in Experiment Lab. They describe the predefined public-data experiment.</p>
        </div>
      </section>
      <section className="panel preview-panel">
        <h2>Readiness and execution</h2>
        {issues.length ? <ul className="review-issues" aria-label="Missing or invalid inputs">{issues.map(({ stage, message }) =>
          <li key={message}><span>{message}</span><Button variant="secondary" onClick={() => go(stage)}>Edit {auditStages[stage]}</Button></li>)}</ul> :
          <p>{request ? 'Draft passes local checks. The backend validates scope and evidence before execution.' : 'The draft requires further configuration.'}</p>}
        {lifecycle.error && <Notice tone="warning">{lifecycle.error.message}</Notice>}
        {!!apiIssues.length && <ul className="review-issues" aria-label="API validation errors">{apiIssues.map(({ field, message }) =>
          <li key={field}><span>{message}</span><Button variant="secondary" onClick={() => go(issueStage(field))}>Edit {auditStages[issueStage(field)]}</Button></li>)}</ul>}
        <div className="run-row"><Button disabled={!request || !!oversized || lifecycle.busy || !online} aria-describedby="run-help"
          onClick={() => { if (request) void lifecycle.submit(request) }}>{lifecycle.busy ? 'Investigation in progress…' : 'Run Investigation'}</Button>
          <p id="run-help" className="field-note">{online
            ? 'Submits one structured request. Execution can continue if the event stream briefly disconnects.'
            : 'The workspace API is unavailable. Verify that the backend is running.'}</p></div>
      </section>
    </div>
    <aside className="page-stack compact-stack" aria-label="Investigation previews">
      <ExecutionPreview dimensions={[...(data ? draft.risks : []), ...(evaluate ? ['model_impact' as const] : [])]}
        run={lifecycle.run} events={lifecycle.events} report={lifecycle.report} connection={lifecycle.connection} />
      {!lifecycle.report && <ReportSurface mode={mode} dimensions={draft.risks} remediation={remediation} />}
    </aside>
    {lifecycle.report ? <ResearchReport report={lifecycle.report} retry={retry} />
      : lifecycle.run?.status === 'failed' && <InvestigationFailure retry={retry} />}
  </div>
}

type InvestigationContext = {
  investigations: ReturnType<typeof useInvestigations>
  newInvestigation: () => void
  create: (message: string) => void
}

export function Audit() {
  const [params] = useSearchParams()
  const location = useLocation()
  const context = useOutletContext<InvestigationContext>()
  const { selected, current } = context.investigations
  const manual = params.has('mode') || params.has('stage') || params.has('feature') ||
    (current?.kind === 'manual' && resumable(current) && !location.state?.conversationView)
  return manual ? <ManualAudit key={selected} {...context} /> : <ConversationalAudit key={selected} {...context} />
}

function ConversationalAudit({ investigations, newInvestigation, create }: InvestigationContext) {
  const lifecycle = useAuditRun(investigations, 'conversation')
  return <Conversation draft={investigations.conversation}
    change={(draft, id = investigations.selected) => investigations.rememberConversation(id, draft)}
    lifecycle={lifecycle} newInvestigation={newInvestigation} create={create} />
}

function ManualAudit({ investigations, newInvestigation }: InvestigationContext) {
  const [draft, setDraft] = useAuditDraft()
  const [params, setParams] = useSearchParams()
  const mode = params.has('mode') ? getAuditMode(params.get('mode')) : investigations.current?.mode ?? 'full'
  const lifecycle = useAuditRun(investigations, 'manual', mode)
  const unavailable = lifecycle.inaccessible || (lifecycle.reportUnavailable ? 'unavailable' : null)
  const [online, setOnline] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    workspaceClient.health(controller.signal).then(result => setOnline(result.status === 'operational')).catch(() => {})
    return () => controller.abort()
  }, [])
  const heading = useRef<HTMLHeadingElement>(null)
  const stages = getAuditStages(mode)
  const requested = params.get('stage') ?? (investigations.current?.kind === 'manual' && investigations.current.runId ? 'review' : null)
  const stage = stages.find(item => item === requested) ?? stages[0]
  const position = stages.indexOf(stage)
  const update = useCallback((value: Partial<AuditDraft> | ((current: AuditDraft) => Partial<AuditDraft>)) =>
    setDraft(current => ({ ...current, ...(typeof value === 'function' ? value(current) : value) })), [setDraft])
  const go = (next: AuditStage, nextMode = mode) => {
    setParams({ mode: nextMode, stage: next })
    requestAnimationFrame(() => heading.current?.focus())
  }

  return <div className="page-stack unified-audit">
    <PageHeader title="Model Risk Audit" action={<Status value={online ? "api_connected" : "unavailable"} />}>
      Investigate model risks arising from temporal data leakage or evaluate supplied predictions on a defined sample.
    </PageHeader>
    <div className="button-row"><Link to="/audit" state={{ conversationView: true }} className="text-link"><ArrowLeft size={15} aria-hidden />Back to conversation</Link></div>
    {unavailable ? <InvestigationAccess state={unavailable} startNew={newInvestigation} /> : <>
    <section aria-labelledby="mode-heading">
      <h2 id="mode-heading" className="config-heading">Investigation mode</h2>
      <div className="model-entry-grid">{auditModes.map(option => {
        const Icon = modeIcons[option.id]
        return <button className={`panel path-card ${mode === option.id ? 'path-card--active' : ''}`} type="button" key={option.id}
          aria-pressed={mode === option.id} onClick={() => go(getAuditStages(option.id)[0], option.id)}>
          <span className="icon-tile"><Icon size={20} aria-hidden /></span><strong>{option.label}</strong><span>{option.detail}</span>
        </button>
      })}</div>
    </section>
    <nav className="panel audit-steps" aria-label="Configuration stages">
      <ol>{stages.map((step, index) => <li key={step}><button type="button" aria-current={step === stage ? 'step' : undefined} onClick={() => go(step)}>
        <span aria-hidden>{index + 1}</span>{auditStages[step]}
      </button></li>)}</ol>
    </nav>
    <section className="audit-stage page-stack compact-stack" aria-labelledby="stage-title">
      <h2 id="stage-title" ref={heading} tabIndex={-1}>{auditStages[stage]}</h2>
      {stage !== 'review' && <div className="audit-config-layout">
        <div className="page-stack compact-stack">
          {stage === 'data' && <>
            <AuditData draft={draft} update={update} />
            {mode === 'feature' && <details className="panel disclosure advanced-options">
              <summary><strong>Advanced options</strong><ChevronDown className="disclosure-arrow" size={16} aria-hidden /></summary>
              <div className="disclosure-content">
                <label className="choice"><input type="checkbox" checked={draft.modelContext}
                  onChange={event => update({ modelContext: event.target.checked })} />Add model information as context</label>
                {draft.modelContext && <div className="config-grid"><ModelFields draft={draft} update={update} /></div>}
                <Field label="Additional instructions"><textarea className="input" rows={2} maxLength={2400} value={draft.instructions}
                  onChange={event => update({ instructions: event.target.value })} /></Field>
              </div>
            </details>}
          </>}
          {stage === 'model' && <ModelEvaluation draft={draft} update={update} standalone={mode === 'evaluation'} />}
        </div>
        <ConfigurationSummary draft={draft} mode={mode} next={stages[position + 1]} go={go} lifecycle={lifecycle} />
      </div>}
      {stage === 'review' && <Review mode={mode} draft={draft} go={go} lifecycle={lifecycle} online={online} />}
      <div className="stage-actions">
        {position > 0 && <Button variant="secondary" onClick={() => go(stages[position - 1])}><ArrowLeft size={15} aria-hidden />{auditStages[stages[position - 1]]}</Button>}
      </div>
    </section>
    </>}
  </div>
}
