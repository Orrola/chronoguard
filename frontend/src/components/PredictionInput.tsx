import { FileSpreadsheet, Plus, Trash2 } from 'lucide-react'
import { useRef, useState } from 'react'
import { bodyLimit, fieldLabel, outputFields, readPredictionCsv, suggestMapping } from '../lib/predictionCsv'
import type { CsvDataset, Variant } from '../lib/predictionCsv'
import { predictionPreparation, selectedMetricDefinitions } from '../lib/auditDraft'
import type { AuditDraft } from '../lib/auditDraft'
import { Button, DataTable, Field, Notice, Select, TextInput } from './ui'

const variants: Variant[] = ['naive', 'lag_adjusted', 'point_in_time']

function CsvPicker({ label, disabled, onFile, replace = false }: {
  label: string; disabled: boolean; onFile: (file: File) => void; replace?: boolean
}) {
  const input = useRef<HTMLInputElement>(null)
  return <div className="field csv-picker">
    <span>{label}</span>
    <input ref={input} className="sr-only" tabIndex={-1} type="file" accept=".csv,text/csv"
      aria-label={label} disabled={disabled} onChange={event => {
        const file = event.target.files?.[0]
        if (file) onFile(file)
        event.target.value = ''
      }} />
    <Button variant="secondary" disabled={disabled} onClick={() => input.current?.click()}>
      <FileSpreadsheet size={15} aria-hidden />{replace ? 'Choose replacement file' : 'Choose CSV file'}
    </Button>
  </div>
}

export function PredictionInput({ draft, update }: { draft: AuditDraft; update: (value: Partial<AuditDraft>) => void }) {
  const compare = draft.path === 'compare'
  const binary = draft.model.target_type === 'binary'
  const datasets = compare ? draft.datasets : draft.datasets.slice(0, 1)
  const [more, setMore] = useState(false)
  const [fileError, setFileError] = useState('')
  const [loading, setLoading] = useState(false)
  const preparation = predictionPreparation(draft)
  const definitions = selectedMetricDefinitions(draft)
  const showThreshold = definitions.some(metric => metric.optional_parameters.includes('threshold'))

  async function upload(file: File, index: number) {
    setLoading(true)
    setFileError('')
    try {
      if (file.size > bodyLimit) throw new Error('CSV exceeds the 4 MiB file limit.')
      const parsed = readPredictionCsv(await file.text())
      const dataset: CsvDataset = { ...parsed, name: file.name.replace(/\.csv$/i, '').slice(0, 120),
        columns: suggestMapping(parsed.headers), variant: draft.datasets[index]?.variant
          ?? variants.find(value => !draft.datasets.some(item => item.variant === value)) ?? 'naive' }
      const next = [...draft.datasets]
      next[index] = dataset
      update({ datasets: next })
      setMore(false)
    } catch (failure) {
      setFileError(failure instanceof Error ? failure.message : 'Could not read the CSV file.')
    } finally {
      setLoading(false)
    }
  }

  function patch(index: number, values: Partial<CsvDataset>) {
    update({ datasets: draft.datasets.map((item, i) => i === index ? { ...item, ...values } : item) })
  }

  return <section className="panel">
    <div className="panel-header"><div><h2>{compare ? 'Matched prediction datasets' : 'Prediction CSV'}</h2>
      <p>{compare ? 'Upload two or three variants with identical actual outcomes and evaluation identities.' : 'Upload one dataset and map columns to the selected metrics.'}</p></div><FileSpreadsheet size={19} aria-hidden /></div>
    <div className="config-body">
      <Notice>CSV inputs stay in this page’s memory until submission. The service processes them temporarily and normally retains the report for 15 minutes. Use public or synthetic data in this course project.</Notice>
      {binary && <div className="config-grid">
        <Field label="Positive class label" help="Enter the exact CSV label, for example up or 1."><TextInput value={draft.positiveLabel} maxLength={256}
          onChange={event => update({ positiveLabel: event.target.value })} /></Field>
        {showThreshold && <>
          <Field label="Decision threshold (optional)" help="Leave blank to use predicted labels."><TextInput inputMode="decimal" value={draft.threshold}
            onChange={event => update({ threshold: event.target.value })} /></Field>
          {!!draft.threshold && <Field label="Threshold source"><Select value={draft.thresholdSource} onChange={event => update({ thresholdSource: event.target.value as AuditDraft['thresholdSource'] })}>
            <option value="">Automatic</option><option value="probability">Predicted probability</option><option value="score">Prediction score</option>
          </Select></Field>}
        </>}
      </div>}
      {fileError && <Notice tone="warning">{fileError}</Notice>}
      {datasets.map((dataset, index) => <section className="prediction-dataset" key={index} aria-label={`CSV dataset ${index + 1}`}>
        <div className="preview-heading"><h3>Dataset {index + 1}</h3>
          <span className="field-note">{dataset.rows.length.toLocaleString('en-US')} rows · {dataset.headers.length} columns</span>
          <Button className="dataset-remove" variant="secondary" onClick={() => update({ datasets: draft.datasets.filter((_, i) => index !== i) })}>
            <Trash2 size={14} aria-hidden />Remove dataset {index + 1}</Button></div>
        <div className="config-grid">
          <Field label={`Dataset ${index + 1} name`}><TextInput value={dataset.name} maxLength={120} onChange={event => patch(index, { name: event.target.value })} /></Field>
          {compare && <Field label={`Dataset ${index + 1} temporal variant`}><Select value={dataset.variant} onChange={event => patch(index, { variant: event.target.value as Variant })}>
            <option value="naive">Naive</option><option value="lag_adjusted">Lag-adjusted</option><option value="point_in_time">Point-in-time</option>
          </Select></Field>}
          <CsvPicker label={`Replace CSV ${index + 1}`} disabled={loading} replace onFile={file => { void upload(file, index) }} />
        </div>
        <details open className="prediction-mapping"><summary>Column mapping</summary>
          <div className="config-grid">{outputFields.filter(field => binary || (field !== 'y_score' && field !== 'y_probability')).map(field =>
            <Field key={field} label={fieldLabel(field, binary)}><Select value={dataset.columns[field] ?? ''}
              onChange={event => patch(index, { columns: { ...dataset.columns, [field]: event.target.value } })}>
              <option value="">Unmapped</option>{dataset.headers.map(header => <option key={header} value={header}>{header}</option>)}
            </Select></Field>)}</div>
        </details>
        <details open className="prediction-mapping"><summary>Preview first three records</summary>
          <DataTable label={`CSV preview ${index + 1}`}>
            <thead><tr>{dataset.headers.map(header => <th key={header} scope="col">{header}</th>)}</tr></thead>
            <tbody>{dataset.rows.slice(0, 3).map((row, index) => <tr key={index}>{row.map((value, i) => <td key={i}>{value.slice(0, 100)}</td>)}</tr>)}</tbody>
          </DataTable>
        </details>
      </section>)}
      {(!datasets.length || compare && (datasets.length < 2 || more)) && <CsvPicker label={`Upload prediction CSV ${datasets.length + 1}`}
        disabled={loading} onFile={file => { void upload(file, datasets.length) }} />}
      {compare && datasets.length === 2 && !more && <Button variant="secondary" onClick={() => setMore(true)}><Plus size={15} aria-hidden />Add third dataset</Button>}
      {compare && <p className="field-note">Matching actual outcomes, identities, cutoff dates where applicable, and shared target and units are required. The comparison is descriptive.</p>}
      {!!preparation.issues.length && <ul className="form-issues" aria-label="Prediction validation">{preparation.issues.map((issue, index) => <li key={index}>{issue}</li>)}</ul>}
      {!preparation.issues.length && <p className="field-note" role="status">Column mappings pass local validation.</p>}
    </div>
  </section>
}
