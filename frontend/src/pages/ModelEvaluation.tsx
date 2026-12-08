import { ChevronDown, FileSpreadsheet, GitCompare, ListChecks } from 'lucide-react'
import { useEffect, useEffectEvent, useId, useState } from 'react'
import { workspaceClient } from '../api/client'
import type { MetricDefinition, ModelCatalogEntry, ModelSpecification, PredictionTask } from '../api/contracts'
import { PredictionInput } from '../components/PredictionInput'
import { Button, Field, Notice, Select, Status, TextInput } from '../components/ui'
import { evaluationLabels, evaluationParameters, metricIds, targetLabels, targetsByTask, taskLabels } from '../lib/auditDraft'
import type { AuditDraft, EvaluationPath } from '../lib/auditDraft'

const paths = [
  { id: 'plan', detail: 'Choose task-specific metrics and evidence requirements.', icon: ListChecks },
  { id: 'predictions', detail: 'Map labels and model outputs to computable metrics.', icon: FileSpreadsheet },
  { id: 'compare', detail: 'Align two or three datasets by evaluation identity.', icon: GitCompare },
] as const

type UpdateDraft = (value: Partial<AuditDraft>) => void

export function ModelFields({ draft, update, tasks, models }: {
  draft: AuditDraft; update: UpdateDraft; tasks?: PredictionTask[]; models?: ModelCatalogEntry[]
}) {
  const modelList = useId()
  const { model } = draft
  const task = model.prediction_task
  const target = model.target_type as keyof typeof targetLabels
  const targets = (key: keyof typeof taskLabels) => tasks?.find(item => item.prediction_task === key)?.target_types ?? targetsByTask[key]
  const updateModel = (fields: Partial<ModelSpecification>) => update({ model: { ...model, ...fields } })
  const changeTarget = (target: string, task: ModelSpecification['prediction_task']) => update({
    model: { ...model, prediction_task: task, target_type: target, classification_subtype: task === 'classification'
      ? target === 'categorical' ? 'multiclass' : target === 'multilabel' ? 'multilabel' : 'binary' : undefined },
  })
  const modelFields = [
    ['model_type', 'Model type', 'e.g. Ridge or Linear Regression'],
    ['custom_model_name', 'Custom model name', 'Optional research identifier'],
    ['prediction_target', 'Prediction target', 'e.g. Next-quarter Treasury yield'],
    ['forecast_horizon', 'Forecast horizon', 'e.g. One quarter'],
    ['target_units', 'Target units', 'e.g. Percentage points'],
  ] as const

  return <>
    <Field label="Prediction task"><Select value={task} onChange={event => {
      const next = event.target.value as typeof task
      changeTarget(targets(next)[0], next)
    }}>{(tasks?.map(item => item.prediction_task) ?? Object.keys(taskLabels) as (keyof typeof taskLabels)[]).map(id => <option key={id} value={id}>{taskLabels[id]}</option>)}</Select></Field>
    <Field label={task === 'classification' ? 'Classification subtype' : 'Target type'}>
      <Select value={target} onChange={event => changeTarget(event.target.value, task)}>
        {targets(task).map(id => <option key={id} value={id}>{task === 'classification'
          ? { binary: 'Binary', categorical: 'Multiclass', multilabel: 'Multilabel' }[id as 'binary' | 'categorical' | 'multilabel']
          : targetLabels[id as keyof typeof targetLabels] ?? id}</option>)}
      </Select>
    </Field>
    {modelFields.map(([key, label, placeholder]) => <Field key={key} label={label}><TextInput maxLength={2000}
      value={model[key] ?? ''} list={key === 'model_type' && models ? modelList : undefined} placeholder={placeholder} onChange={event => updateModel({ [key]: event.target.value })} /></Field>)}
    {models && <datalist id={modelList}>{models.filter(item => item.prediction_task === task)
      .map(item => <option key={item.model_type} value={item.model_type} />)}</datalist>}
  </>
}

export function ModelEvaluation({ draft, update, standalone }: { draft: AuditDraft; update: UpdateDraft; standalone: boolean }) {
  const [tasks, setTasks] = useState<PredictionTask[]>()
  const [models, setModels] = useState<ModelCatalogEntry[]>()
  const metrics = draft.metrics
  const [loadError, setLoadError] = useState('')
  const [validation, setValidation] = useState('')
  const [validating, setValidating] = useState(false)
  const { prediction_task, target_type, classification_subtype } = draft.model
  const rememberMetrics = useEffectEvent((value: MetricDefinition[], defaults: string[]) => update({ metrics: value, metricDefaults: defaults }))
  const computable = (tasks?.find(item => item.prediction_task === prediction_task)?.computable_target_types ?? ['continuous', 'binary']).includes(target_type ?? '')
  useEffect(() => {
    const controller = new AbortController()
    void Promise.all([workspaceClient.tasks(controller.signal), workspaceClient.models(controller.signal)]).then(([taskResult, modelResult]) => {
      setTasks(taskResult.tasks)
      setModels(modelResult.models)
    }).catch(failure => { if (!controller.signal.aborted) setLoadError(failure.message) })
    return () => controller.abort()
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    const model = { prediction_task, target_type, classification_subtype }
    void Promise.all([workspaceClient.applicable(model, controller.signal), workspaceClient.validate(model, {}, controller.signal).catch(() => null)])
      .then(([result, defaults]) => {
        if (!controller.signal.aborted) rememberMetrics(result.metrics, defaults?.recommended_metrics ?? [])
      }).catch(failure => {
        if (!controller.signal.aborted) setLoadError(failure.message)
      })
    return () => controller.abort()
  }, [prediction_task, target_type, classification_subtype])
  const selected = metrics.find(item => item.metric_id === draft.primary)
  const choices = metrics.filter(metric => draft.path === 'plan' || metric.implementation_status === 'computable')
  const retainedMetric = draft.primary && !choices.some(metric => metric.metric_id === draft.primary)

  async function validate() {
    setValidating(true)
    setValidation('')
    try {
      const model = Object.fromEntries(Object.entries(draft.model).filter(([, value]) => value)) as unknown as ModelSpecification
      const result = await workspaceClient.validate(model, { primary_metric: draft.primary || undefined,
        secondary_metrics: metricIds(draft.secondary), metric_config: evaluationParameters(draft), evaluation_objective: draft.evaluationObjective.trim() || undefined,
        custom_metrics: draft.custom.name && draft.custom.definition ? [{ name: draft.custom.name,
          definition: draft.custom.definition, optimization_direction: draft.custom.direction }] : undefined })
      setValidation([result.status.replaceAll('_', ' '), ...result.issues, ...result.metrics.map(metric =>
        metric.metric_id + ': ' + metric.status.replaceAll('_', ' ') + (metric.missing_parameters.length ? ' · missing ' + metric.missing_parameters.join(', ') : ''))].join(' · '))
    } catch (failure) {
      setValidation(failure instanceof Error ? failure.message : 'Configuration validation failed.')
    } finally {
      setValidating(false)
    }
  }
  return <div className="page-stack compact-stack">
    {standalone && <div className="model-entry-grid" aria-label="Evaluation mode">{paths.map(({ id, detail, icon: Icon }) =>
      <button className={`panel path-card ${draft.path === id ? 'path-card--active' : ''}`} type="button" key={id} aria-pressed={draft.path === id} onClick={() => update({ path: id })}>
        <span className="icon-tile"><Icon size={20} aria-hidden /></span><strong>{evaluationLabels[id]}</strong><span>{detail}</span>
      </button>)}</div>}
    <section className="panel" aria-label="Model and evaluation configuration">
      <div className="panel-header"><div><h2>Evaluation specification</h2><p>Define the task, target, and evidence needed to answer the model question.</p></div><Status value="configuration_only" /></div>
      <div className="config-body">
        <div className="config-grid">
          {!standalone && <Field label="Evaluation mode"><Select value={draft.path} onChange={event => update({ path: event.target.value as EvaluationPath })}>
            {Object.entries(evaluationLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </Select></Field>}
          <ModelFields draft={draft} update={update} tasks={tasks} models={models} />
          <Field label="Primary metric" help={computable ? undefined : 'Supported entries are configuration only for this target type.'}>
            <Select value={draft.primary} onChange={event => update({ primary: event.target.value })} disabled={!retainedMetric && (!choices.length || (draft.path !== 'plan' && !computable))}>
              <option value="">Use task defaults</option>
              {retainedMetric && <option value={draft.primary}>{draft.primary} (check compatibility)</option>}
              {choices.map(metric => <option key={metric.metric_id} value={metric.metric_id}>{metric.display_name}{metric.implementation_status === 'configuration_only' ? ' (configuration only)' : ''}</option>)}
            </Select>
          </Field>
          <Field label="Secondary metrics" help="Optional metric IDs, separated by commas."><TextInput value={draft.secondary} placeholder="e.g. mae, r_squared"
            onChange={event => update({ secondary: event.target.value })} /></Field>
          <Field label="Evaluation objective (optional)"><TextInput maxLength={2000} value={draft.evaluationObjective} onChange={event => update({ evaluationObjective: event.target.value })} /></Field>
          <Field label="Business objective"><textarea className="input" rows={2} maxLength={2000} value={draft.model.business_objective ?? ''}
            onChange={event => update({ model: { ...draft.model, business_objective: event.target.value } })} /></Field>
        </div>
        {loadError && <Notice tone="warning">{loadError} Live model and metric choices may be unavailable.</Notice>}
        {selected && <p className="field-note">{selected.optimization_direction} · {selected.implementation_status.replaceAll('_', ' ')} ·
          Required inputs: {selected.required_inputs.join(', ') || 'None'} · {selected.limitations}</p>}
        <label className="choice"><input type="checkbox" checked={draft.remediation}
          onChange={event => update({ remediation: event.target.checked })} />Include remediation recommendations</label>
        <details className="panel disclosure advanced-options">
          <summary><strong>Advanced options</strong><ChevronDown className="disclosure-arrow" size={16} aria-hidden /></summary>
          <div className="disclosure-content">
            <div className="config-grid">
              <Field label="Custom metric name"><TextInput maxLength={2000} value={draft.custom.name} onChange={event => update({ custom: { ...draft.custom, name: event.target.value } })} /></Field>
              <Field label="Custom metric definition"><TextInput maxLength={2000} value={draft.custom.definition} onChange={event => update({ custom: { ...draft.custom, definition: event.target.value } })} /></Field>
              <Field label="Optimization direction"><Select value={draft.custom.direction} onChange={event => update({
                custom: { ...draft.custom, direction: event.target.value as AuditDraft['custom']['direction'] },
              })}><option value="minimize">Minimize</option><option value="maximize">Maximize</option></Select></Field>
            </div>
            <Field label="Metric parameters (JSON)" help="Key each parameter object by metric ID."><textarea className="input font-mono" rows={2}
              maxLength={20000} value={draft.metricParameters} onChange={event => update({ metricParameters: event.target.value })} /></Field>
            <Field label="Additional instructions"><textarea className="input" rows={2} maxLength={2400} value={draft.instructions} onChange={event => update({ instructions: event.target.value })} /></Field>
          </div>
        </details>
        <div className="run-row"><Button variant="secondary" disabled={validating || !tasks} onClick={() => { void validate() }}>Validate configuration</Button>
          {validation && <p className="field-note" role="status">{validation}</p>}</div>
        {draft.path === 'plan' && <p className="field-note">Planning requires no prediction outputs. Computed performance and quantitative impact require appropriate prediction evidence.</p>}
      </div>
    </section>
    {draft.path !== 'plan' && <>
      {!computable && <Notice tone="warning">Choose a continuous or binary target to compute metrics. You can still use the current target for evaluation planning.</Notice>}
      <PredictionInput draft={draft} update={update} />
    </>}
  </div>
}
