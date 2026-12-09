import { ArrowRight, FileUp, MessageSquareText, Settings2 } from 'lucide-react'
import { useRef, useState } from 'react'
import { Link } from 'react-router'
import { asIndicator, workspaceClient } from '../api/client'
import type { ConversationResult, ConversationScope, InvestigationReport, ModelSpecification } from '../api/contracts'
import { DateField } from '../components/DateField'
import { InvestigationAccess } from '../components/InvestigationAccess'
import { InvestigationFailure, ResearchReport } from '../components/ResearchReport'
import { ExecutionPreview } from '../components/reports'
import { Button, Notice, PageHeader } from '../components/ui'
import { addIndicator, buildAuditRequest, riskLabels, taskLabels } from '../lib/auditDraft'
import { revealReportTarget } from '../lib/reportData'
import { useAuditDraft } from '../lib/useAuditDraft'
import type { useAuditRun } from '../lib/useAuditRun'

import type { ConversationDraft } from '../lib/useInvestigations'

const examples = [
  ['Historical availability', 'Was U.S. real GDP growth (A191RL1Q225SBEA) for 2024 Q1 available at the forecast cutoff of 2024-03-31? I was planning to use it.'],
  ['Economic data revisions', 'Check data revisions for CPIAUCSL, observation date 2024-03-01, at forecast cutoff 2024-04-30.'],
  ['Integrated model risk', 'Check publication lag and data revisions for A191RL1Q225SBEA observation date 2024-01-01 and CPIAUCSL observation date 2024-03-01 at forecast cutoff 2024-03-31. Plan an XGBoost regression evaluation for next-quarter Treasury yield using RMSE and MAE and recommend improvements.'],
  ['Remediation and validation', 'Review the saved ChronoGuard experiment covering Model D remediation and its 2026 out-of-time validation.'],
]
const defaults: Record<string, string> = { mode: 'Custom scope', granularity: 'Single cutoff', depth: 'Quick Check' }

function ScopeSummary({ result }: { result: ConversationResult }) {
  const { configuration: scope } = result
  return <details className="panel disclosure conversation-scope">
    <summary><strong>Resolved configuration</strong></summary>
    <div className="disclosure-content">
      <dl className="audit-summary-list">
        {!!scope.dimensions?.length && <div><dt>Investigation</dt><dd>{scope.dimensions.map(role => role === 'model_impact' ? 'Model evaluation' : riskLabels[role]).join(', ')}</dd></div>}
        {scope.forecast_cutoff && <div><dt>Forecast cutoff</dt><dd>{scope.forecast_cutoff}</dd></div>}
        {scope.schedule && <div><dt>Schedule</dt><dd>{[scope.schedule.frequency, scope.schedule.start_period, scope.schedule.end_period].filter(Boolean).join(' · ')}</dd></div>}
        {!!scope.features?.length && <div><dt>Model inputs</dt><dd><ul>{scope.features.map((row, index) => <li key={index}>
          <code>{row.series_id || row.name || 'Indicator to resolve'}</code>
          <span>{[row.observation_start, row.observation_end].filter(Boolean).join(' to ')}</span>
        </li>)}</ul></dd></div>}
        {scope.model_specification && <div><dt>Model</dt><dd>{[scope.model_specification.model_type,
          scope.model_specification.prediction_task && taskLabels[scope.model_specification.prediction_task],
          scope.model_specification.prediction_target].filter(Boolean).join(' · ')}</dd></div>}
        {scope.model_specification?.forecast_horizon && <div><dt>Forecast horizon</dt><dd>{scope.model_specification.forecast_horizon}</dd></div>}
        {scope.evaluation_mode && <div><dt>Evaluation</dt><dd>{scope.evaluation_mode.replaceAll('_', ' ')}</dd></div>}
        {scope.evaluation_configuration?.primary_metric && <div><dt>Metrics</dt><dd>{[scope.evaluation_configuration.primary_metric,
          ...(scope.evaluation_configuration.secondary_metrics ?? [])].join(', ')}</dd></div>}
      </dl>
      {result.model_inferences?.prediction_task && <p className="field-note">Prediction task: {result.model_inferences.prediction_task}</p>}
      {result.model_inferences?.classification_subtype && <p className="field-note">Output type: {result.model_inferences.classification_subtype}</p>}
      {!!result.defaults.length && <p className="field-note">Defaults applied: {result.defaults.map(key => defaults[key] ?? key).join(', ')}.</p>}
      <p className="field-note">Check extracted details against the research request before reusing them.</p>
    </div>
  </details>
}

function reportSummary(report: InvestigationReport) {
  const eligibility = report.features.filter(row => (row as { feature_eligibility?: string }).feature_eligibility === 'not_eligible_for_examined_dates').length
  const evaluation = (report.model_evaluation as { status?: string } | undefined)?.status
  return [
    report.status === 'completed' ? 'The investigation is complete.' : 'The report describes the evidence available for this investigation.',
    eligibility ? eligibility + (eligibility === 1 ? ' feature was' : ' features were') + ' ineligible for the examined dates.' : '',
    evaluation === 'evaluation_planned' ? 'The model evaluation plan is available in the report.' : '',
  ].filter(Boolean).join(' ')
}

export function Conversation({ draft, change, lifecycle, newInvestigation, create }: {
  draft: ConversationDraft; change: (value: ConversationDraft, id?: string) => void; lifecycle: ReturnType<typeof useAuditRun>
  newInvestigation: () => void; create: (message: string) => void
}) {
  const [manualDraft, setManualDraft] = useAuditDraft()
  const date = draft.answerDate ?? ''
  const [wide, setWide] = useState(false)
  const [attach, setAttach] = useState(false)
  const [transfer, setTransfer] = useState('')
  const [transferring, setTransferring] = useState(false)
  const prompt = useRef<HTMLTextAreaElement>(null)
  const result = lifecycle.report?.conversation
  const question = result?.question
  const finished = question ? null : lifecycle.report
  const correctionReady = !finished || /^correction:/i.test(draft.message.trim())
  const hasWorkspace = Boolean(lifecycle.run || lifecycle.busy || draft.entries.length)
  const unavailable = lifecycle.inaccessible || (lifecycle.reportUnavailable ? 'unavailable' : null)
  const publicQuestion = examples.find(([, message]) => message === draft.entries[0]?.text)?.[1]
  const mapped = manualDraft.datasets.length ? buildAuditRequest('evaluation', manualDraft)?.prediction_outputs : undefined
  const changeMessage = (message: string) => change({ ...draft, message })

  async function send(message: string) {
    if (!message.trim() || lifecycle.busy || lifecycle.run?.status === 'failed' || finished && !/^correction:/i.test(message.trim())) return
    const previous = lifecycle.run?.run_id
    const accepted = await lifecycle.submit({ message: message.trim(),
      ...((question || finished && /^correction:/i.test(message)) && previous ? { previous_run_id: previous } : {}),
      ...(attach && mapped ? { prediction_outputs: mapped } : {}) })
    if (!accepted) return
    const isContinuation = Boolean(question || finished && /^correction:/i.test(message))
    const entries: ConversationDraft['entries'] = isContinuation
      ? [...draft.entries, ...(question ? [{ role: 'chronoguard' as const, text: question.text }] : [])] : []
    change({ message: '', entries: [...entries, { role: 'researcher', text: message.trim() }] }, accepted.investigationId)
  }

  const failed = lifecycle.run?.status === 'failed'
  const canRetry = failed && lifecycle.run && (result?.configuration.evaluation_mode !== 'provided_predictions' || mapped?.length)
  function retry() {
    if (!canRetry || lifecycle.busy || !lifecycle.run) return
    void lifecycle.submit({ message: 'Retry investigation.', previous_run_id: lifecycle.run.run_id, retry: true,
      ...(result?.configuration.evaluation_mode === 'provided_predictions' && mapped ? { prediction_outputs: mapped } : {}) })
  }

  async function importScope(scope: ConversationScope) {
    setTransfer('')
    setTransferring(true)
    try {
      const source = workspaceClient.readLocalArtifacts().indicators
      const local = source.status === 'available' ? source.data : []
      const features = await Promise.all((scope.features ?? []).flatMap(row => row.series_id ? [async () => {
        const id = row.series_id!
        const known = local.find(item => item.id === id)
        const details = known ? null : await workspaceClient.series(id)
        return { row, indicator: known ?? asIndicator(details!.indicator, details!) }
      }] : []).map(load => load()))
      setManualDraft(current => {
        let next = current
        for (const { row, indicator } of features) {
          next = addIndicator(next, indicator)
          next = { ...next, features: next.features.map(feature => feature.indicator.id !== indicator.id ? feature : {
            ...feature, observationStart: feature.observationStart || row.observation_start || '',
            observationEnd: feature.observationEnd || row.observation_end || '',
            usage: feature.usage === 'unspecified' ? row.usage ?? 'unspecified' : feature.usage,
            comparisonVintage: feature.comparisonVintage || row.comparison_vintage || '',
            reportedVintage: feature.reportedVintage || row.actual_vintage || '',
            reportedDate: feature.reportedDate || row.actual_values?.[0]?.observation_date || '',
            reportedValue: feature.reportedValue || (row.actual_values?.length ? String(row.actual_values[0].value) : ''),
          }) }
        }
        const fresh = !current.features.length && !current.cutoff && !current.schedule.start
        return { ...next, cutoff: current.cutoff || scope.forecast_cutoff || '',
          granularity: fresh ? scope.granularity ?? current.granularity : current.granularity,
          risks: fresh && scope.dimensions?.some(role => role !== 'model_impact')
            ? scope.dimensions.filter(role => role !== 'model_impact') : current.risks,
          depth: fresh ? scope.depth ?? current.depth : current.depth,
          schedule: { ...current.schedule, start: current.schedule.start || scope.schedule?.start_period || '',
            end: current.schedule.end || scope.schedule?.end_period || '',
            frequency: fresh ? scope.schedule?.frequency ?? current.schedule.frequency : current.schedule.frequency,
            offset: fresh && scope.schedule?.offset_days != null ? String(scope.schedule.offset_days) : current.schedule.offset },
          model: { ...scope.model_specification, ...Object.fromEntries(Object.entries(current.model).filter(([key, value]) =>
            value && (key !== 'prediction_task' && key !== 'target_type' || current.model.model_type || current.model.prediction_target ||
              current.model.prediction_task !== 'regression'))),
            prediction_task: (current.model.model_type || current.model.prediction_target || current.model.prediction_task !== 'regression'
              ? current.model.prediction_task : scope.model_specification?.prediction_task ?? current.model.prediction_task) } as ModelSpecification,
          primary: current.primary || scope.evaluation_configuration?.primary_metric || '',
          secondary: current.secondary || scope.evaluation_configuration?.secondary_metrics?.join(', ') || '',
          remediation: current.remediation || Boolean(scope.remediation?.include_remediation_recommendations),
          path: fresh && !current.datasets.length && scope.evaluation_mode === 'provided_predictions' ? 'predictions' : current.path,
        }
      })
      setTransfer('Resolved fields copied to manual configuration. Existing inputs were kept.')
    } catch {
      setTransfer('Some indicator metadata could not be loaded. Select the series in manual configuration.')
    } finally {
      setTransferring(false)
    }
  }

  return <div className="page-stack conversational-audit">
    <PageHeader title="Model Risk Audit" action={<Link className="button button--secondary" to="/audit?mode=full"><Settings2 size={16} aria-hidden />Configure Manually</Link>}>
      Investigate financial modeling risks with the ChronoGuard research assistant.
    </PageHeader>
    {unavailable ? <InvestigationAccess state={unavailable} startNew={newInvestigation}
      reuse={publicQuestion ? () => create(publicQuestion) : undefined} /> : <div className={'conversation-layout' + (hasWorkspace ? ' conversation-layout--active' : '') + (wide ? ' conversation-layout--wide' : '')}>
      <div className="page-stack compact-stack">
        {!hasWorkspace && <section className="panel conversation-intro">
          <span className="icon-tile"><MessageSquareText size={21} aria-hidden /></span>
          <h2>What would you like to investigate?</h2>
          <p>Describe your model, economic indicators, or research question. ChronoGuard will identify the appropriate investigation.</p>
        </section>}
        {draft.entries.length > 0 && <section className="panel conversation-history" aria-label="Research conversation">
          {draft.entries.map((entry, index) => <div className="conversation-message" key={index}>
            <strong>{entry.role === 'researcher' ? 'You' : 'ChronoGuard'}</strong><p>{entry.text}</p>
          </div>)}
        </section>}
        {question && <section className="panel conversation-turn">
          <h2>One detail to continue</h2>
          <p>{question.text}</p>
          {result.validation_message && <p className="field-note">{result.validation_message}</p>}
          {result.can_continue && ['forecast_cutoff', 'observation_period'].includes(question.field) && <div className="conversation-short-answer">
            <DateField label={question.field === 'forecast_cutoff' ? 'Forecast cutoff' : 'Observation date'} value={date} onChange={answerDate => change({ ...draft, answerDate })} required />
            <Button variant="secondary" disabled={lifecycle.busy || !/^\d{4}-\d\d-\d\d$/.test(date)} onClick={() => { void send((question.field === 'forecast_cutoff' ? 'The forecast cutoff is ' : 'The observation date is ') + date + '.') }}>
              {question.field === 'forecast_cutoff' ? 'Use cutoff' : 'Use observation date'}
            </Button>
          </div>}
          {result.can_continue && question.field === 'series_id' && result.series_options.length > 0 && <ul className="indicator-options">
            {result.series_options.map(option => <li key={option.series_id}><button type="button" disabled={lifecycle.busy}
              onClick={() => { void send('Use FRED series ' + option.series_id + '.') }}>
              <strong>{option.title} <code>{option.series_id}</code></strong><small>{option.frequency} · {option.units}</small>
            </button></li>)}
          </ul>}
          {result.can_continue && question.field === 'predictions' && <Button variant="secondary" disabled={lifecycle.busy}
            onClick={() => { void send('Correction: plan the evaluation without computing metrics from supplied predictions.') }}>Plan the evaluation instead</Button>}
          {!result.can_continue && <Notice tone="warning">The conversation reached its turn limit. Complete the scope in manual configuration.</Notice>}
        </section>}
        {finished && !failed && <section className="panel conversation-turn"><h2>Investigation summary</h2><p>{reportSummary(finished)}</p>
          {finished.evidence_ids.length > 0 && <a className="text-link" href="#report-evidence" onClick={() => revealReportTarget('report-evidence')}>Review supporting evidence</a>}
          <p className="field-note">Use Correction: to update this scope before starting another run.</p>
        </section>}
        {result && <><ScopeSummary result={result} /><div className="button-row"><Button variant="secondary" disabled={transferring}
          onClick={() => { void importScope(result.configuration) }}>Copy resolved fields to manual configuration</Button>
          {transfer && <p className="field-note" role="status">{transfer}</p>}</div></>}
        {failed ? <div className="button-row"><Button variant="secondary" onClick={newInvestigation}>New conversation</Button>
          {result?.configuration.evaluation_mode === 'provided_predictions' && !mapped?.length && <Link className="text-link" to="/audit?mode=evaluation">Reattach prediction CSV</Link>}
        </div> : <form className="panel conversation-composer" onSubmit={event => { event.preventDefault(); void send(draft.message) }}>
          <label htmlFor="research-message">{question ? 'Your answer' : finished ? 'Correction to this investigation' : 'Research question'}</label>
          <textarea id="research-message" ref={prompt} className="input" rows={hasWorkspace ? 3 : 5} maxLength={2400}
            placeholder={question ? 'Add the requested detail…'
              : finished ? 'Example: Correction: the forecast cutoff was YYYY-MM-DD.'
                : 'Ask what was known at a forecast cutoff, or describe the model you want to evaluate.'}
            value={draft.message} onChange={event => changeMessage(event.target.value)} />
          {lifecycle.error && <Notice tone="warning">{lifecycle.error.message}</Notice>}
          <div className="conversation-actions">
            <Button type="submit" disabled={!draft.message.trim() || !correctionReady || lifecycle.busy || failed || Boolean(question && !result?.can_continue)}>
              {lifecycle.busy ? 'Investigation in progress…' : question ? 'Continue investigation' : finished ? 'Validate correction and investigate' : 'Start an Investigation'}<ArrowRight size={15} aria-hidden />
            </Button>
            {mapped?.length ? <label className="choice"><input type="checkbox" checked={attach} onChange={event => setAttach(event.target.checked)} />Include mapped predictions</label>
              : <Link className="text-link" to="/audit?mode=evaluation"><FileUp size={15} aria-hidden />Configure prediction CSV</Link>}
            {hasWorkspace && <Button variant="secondary" disabled={lifecycle.busy} onClick={newInvestigation}>New conversation</Button>}
          </div>
        </form>}
        {!hasWorkspace && <section className="conversation-examples" aria-label="Example research prompts">
          <h2>Example investigations</h2><div>{examples.map(([label, text]) => <button type="button" key={label} className="panel example-prompt"
            onClick={() => { changeMessage(text); prompt.current?.focus() }}><strong>{label}</strong><span>{text}</span></button>)}</div>
        </section>}
      </div>
      {failed && !finished && <InvestigationFailure retry={canRetry ? retry : undefined} />}
      {hasWorkspace && <div className="page-stack compact-stack conversation-results">
        {finished && !wide && <div className="button-row"><Button variant="secondary" onClick={() => setWide(true)}>Expand report</Button></div>}
        {finished && !wide ? <>
          <ResearchReport report={finished} retry={canRetry ? retry : undefined} />
          <details className="panel disclosure"><summary><strong>Observed execution</strong></summary>
            <ExecutionPreview dimensions={result?.configuration.dimensions ?? []} run={lifecycle.run}
              events={lifecycle.events} report={lifecycle.report} connection={lifecycle.connection} />
          </details>
        </> : <ExecutionPreview dimensions={result?.configuration.dimensions ?? []}
          run={lifecycle.run} events={lifecycle.events} report={lifecycle.report} connection={lifecycle.connection} />}
      </div>}
      {finished && wide && <div className="conversation-expanded page-stack compact-stack"><div className="button-row">
        <Button variant="secondary" onClick={() => setWide(false)}>Return to split view</Button>
      </div><ResearchReport report={finished} retry={canRetry ? retry : undefined} /></div>}
    </div>}
  </div>
}
