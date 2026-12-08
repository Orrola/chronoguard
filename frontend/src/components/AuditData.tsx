import { CalendarDays, Database, ListChecks, Search, Trash2 } from 'lucide-react'
import { useEffect, useId, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { asIndicator, workspaceClient } from '../api/client'
import type { CatalogResult, Indicator, SeriesDetails } from '../api/contracts'
import { useWorkspaceCatalog } from '../lib/useWorkspaceCatalog'
import { formatDate } from '../lib/dates'
import { addIndicator, featureLimit, riskLabels } from '../lib/auditDraft'
import type { AuditDraft, FeatureDraft } from '../lib/auditDraft'
import { DateField } from './DateField'
import { ObservationField, observationLabel } from './ObservationField'
import { Button, Field, Notice, Select, TextInput } from './ui'

type UpdateDraft = (value: Partial<AuditDraft> | ((current: AuditDraft) => Partial<AuditDraft>)) => void
const usages = { unspecified: 'Not sure', proposed: 'Planning to use', reported: 'Already used' }

function ForecastConfiguration({ draft, update }: { draft: AuditDraft; update: UpdateDraft }) {
  const { schedule } = draft
  function updateSchedule(fields: Partial<AuditDraft['schedule']>) {
    update(current => ({ schedule: { ...current.schedule, ...fields } }))
  }
  return <section className="panel">
    <div className="panel-header"><div><h2>Forecast environment</h2><p>When are you forecasting?</p></div><CalendarDays size={18} aria-hidden /></div>
    <div className="config-body forecast-inputs">
      <fieldset><legend>Forecast timing</legend><div className="choice-row">
        {([['single_cutoff', 'Single cutoff'], ['historical_schedule', 'Historical schedule']] as const).map(([id, title]) =>
          <label className="choice" key={id}><input type="radio" name="granularity" checked={draft.granularity === id}
            onChange={() => update({ granularity: id })} />{title}</label>)}
      </div></fieldset>
      {draft.granularity === 'single_cutoff'
        ? <DateField label="Forecast cutoff" value={draft.cutoff} required onChange={cutoff => update({ cutoff })} />
        : <div className="schedule-inputs">
          <Field label="Schedule frequency"><Select value={schedule.frequency} onChange={event => updateSchedule({ frequency: event.target.value as typeof schedule.frequency })}>
            <option value="quarterly">Quarterly</option><option value="monthly">Monthly</option>
          </Select></Field>
          <Field label="Cutoff offset (days)"><TextInput type="number" min={0} max={60} step={1} value={schedule.offset}
            onChange={event => updateSchedule({ offset: event.target.value })} /></Field>
          <DateField label="Start period" value={schedule.start} required onChange={start => updateSchedule({ start })} />
          <DateField label="End period" value={schedule.end} required onChange={end => updateSchedule({ end })} />
          <p className="field-note">Use the first day of each native period and the same frequency for every indicator. The offset is applied after each period ends.</p>
        </div>}
    </div>
  </section>
}

function ReportedInputs({ feature, update }: { feature: FeatureDraft; update: (fields: Partial<FeatureDraft>) => void }) {
  return <div className="feature-detail-body">
    <p className="field-note">The observation date, value or data vintage actually used can help distinguish potential risk from confirmed leakage. Supply any evidence you can verify.</p>
    <div className="config-grid">
      <DateField label="Reported observation date" value={feature.reportedDate} onChange={reportedDate => update({ reportedDate })} />
      <Field label="Reported value" help="Pair the value with its observation date."><TextInput inputMode="decimal" value={feature.reportedValue}
        onChange={event => update({ reportedValue: event.target.value })} /></Field>
      <DateField label="Reported vintage (optional)" value={feature.reportedVintage} onChange={reportedVintage => update({ reportedVintage })} />
    </div>
    {feature.additionalReported.map((row, index) => <div className="config-grid" key={index}>
      <DateField label={'Reported observation date ' + (index + 2)} value={row.date} onChange={date =>
        update({ additionalReported: feature.additionalReported.map((item, position) => position === index ? { ...item, date } : item) })} />
      <Field label={'Reported value ' + (index + 2)}><TextInput inputMode="decimal" value={row.value} onChange={event =>
        update({ additionalReported: feature.additionalReported.map((item, position) => position === index ? { ...item, value: event.target.value } : item) })} /></Field>
      <div className="field-align-end"><Button variant="secondary" onClick={() =>
        update({ additionalReported: feature.additionalReported.filter((_, position) => position !== index) })}>Remove reported observation {index + 2}</Button></div>
    </div>)}
    <div className="button-row"><Button variant="secondary" disabled={feature.additionalReported.length >= 365} onClick={() =>
      update({ additionalReported: [...feature.additionalReported, { date: '', value: '' }] })}>Add reported observation</Button></div>
  </div>
}

function FeatureCard({ feature, scheduled, scheduleFrequency, updateDraft, initialDetails, focus }: {
  feature: FeatureDraft; scheduled: boolean; scheduleFrequency: string; updateDraft: UpdateDraft; initialDetails?: SeriesDetails; focus: boolean
}) {
  const { indicator } = feature
  const { id } = indicator
  const heading = useRef<HTMLHeadingElement>(null)
  const headingId = useId()
  const [details, setDetails] = useState(initialDetails)
  const [failed, setFailed] = useState(false)
  const [range, setRange] = useState(Boolean(feature.observationEnd))
  const [advanced, setAdvanced] = useState(false)
  useEffect(() => {
    if (!focus) return
    const frame = requestAnimationFrame(() => heading.current?.focus())
    return () => cancelAnimationFrame(frame)
  }, [focus])
  useEffect(() => {
    if (initialDetails) return
    const controller = new AbortController()
    workspaceClient.series(id, controller.signal).then(result => {
      if (controller.signal.aborted) return
      setDetails(result)
      const verified = asIndicator(result.indicator, result)
      updateDraft(current => ({ features: current.features.map(item => item.indicator.id === id
        ? { ...item, indicator: verified } : item) }))
    }).catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [id, initialDetails, updateDraft])
  const update = (fields: Partial<FeatureDraft>) => updateDraft(current => ({ features: current.features.map(item =>
    item.indicator.id === id ? { ...item, ...fields } : item) }))
  const coverage = indicator.archive
  return <article className="feature-card" aria-labelledby={headingId}>
    <header className="feature-card-header">
      <div><h3 id={headingId} ref={heading} tabIndex={-1}>{indicator.title} <code>{id}</code></h3>
        <p className="field-note">{indicator.frequency} · {indicator.units}</p></div>
      <button type="button" className="icon-button" aria-label={'Remove ' + id}
        onClick={() => updateDraft(current => ({ features: current.features.filter(item => item.indicator.id !== id) }))}><Trash2 size={16} aria-hidden /></button>
    </header>
    {scheduled && indicator.frequency.toLowerCase() !== scheduleFrequency && <Notice tone="warning">This indicator’s native frequency does not match the selected schedule.</Notice>}
    <div className="feature-primary">
      {scheduled ? <div className="field"><span className="field-label">Observation period</span><p>From the historical schedule</p></div>
        : <ObservationField indicator={indicator} label="Observation" value={feature.observationStart}
          onChange={observationStart => update({ observationStart })} required />}
      <Field label="How are you using this feature?"><Select value={feature.usage} onChange={event => update({ usage: event.target.value as FeatureDraft['usage'] })}>
        {Object.entries(usages).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </Select></Field>
    </div>
    {feature.usage === 'reported' && <ReportedInputs feature={feature} update={update} />}
    <details className="feature-details" onToggle={event => setAdvanced(event.currentTarget.open)}>
      <summary>Series details and vintages{!scheduled && feature.observationEnd && <span>Range ends {observationLabel(feature.observationEnd, indicator.frequency)}</span>}</summary>
      <div className="feature-detail-body">
        <div className="feature-metadata">
          <span>Observation coverage <code>{formatDate(indicator.start)} to {formatDate(indicator.end)}</code></span>
          {coverage && <span>{details ? 'Recorded vintages' : 'Saved vintage coverage'} <code>{coverage.start} to {coverage.end}</code></span>}
          <Link className="text-link" to={'/data?series=' + encodeURIComponent(id)}>Inspect in Data Explorer</Link>
        </div>
        <p className="field-note">{failed ? 'Live metadata is unavailable. Series coverage shown here is saved or previously retrieved.'
          : !details ? 'Checking live series and archive metadata…'
            : !coverage ? 'Recorded vintage coverage is insufficient or unavailable.' : 'Recorded vintage coverage describes this series.'} Availability at a specific cutoff requires separate evidence.</p>
        {!scheduled && <label className="choice"><input type="checkbox" checked={range} onChange={event => {
          setRange(event.target.checked)
          if (!event.target.checked) update({ observationEnd: '' })
        }} />Include an observation range</label>}
        {!scheduled && range && advanced && <ObservationField indicator={indicator} label="Range end" value={feature.observationEnd}
          onChange={observationEnd => update({ observationEnd })} />}
        <DateField label="Comparison vintage (optional)" value={feature.comparisonVintage} onChange={comparisonVintage => update({ comparisonVintage })} />
        <p className="field-note">For revision checks, leave this blank to compare the cutoff data with the latest available version. Enter an as-of date to compare with a specific archived version.</p>
      </div>
    </details>
  </article>
}

function SelectedIndicators({ draft, update }: { draft: AuditDraft; update: UpdateDraft }) {
  const catalog = useWorkspaceCatalog()
  const [params] = useSearchParams()
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<CatalogResult>()
  const [searched, setSearched] = useState('')
  const [searchError, setSearchError] = useState('')
  const [busy, setBusy] = useState(false)
  const [pickerOpen, setPickerOpen] = useState(false)
  const pickerId = useId()
  const searchInput = useRef<HTMLInputElement>(null)
  const [focusedIndicator, setFocusedIndicator] = useState('')
  const searchRequest = useRef<AbortController>(null)
  const [verified, setVerified] = useState<Record<string, SeriesDetails>>({})
  useEffect(() => () => searchRequest.current?.abort(), [])
  const scheduled = draft.granularity === 'historical_schedule'
  const atLimit = draft.features.length >= featureLimit
  const term = query.trim().toLowerCase()
  const showingLive = results && searched === query.trim()
  const suggestions = showingLive ? results.indicators.map(row => asIndicator(row))
    : catalog.rows.filter(item => (item.id + ' ' + item.title).toLowerCase().includes(term))
  const available = suggestions.filter(row => !draft.features.some(feature => feature.indicator.id === row.id))

  async function search(offset = 0) {
    if (!term || busy) return
    const controller = new AbortController()
    searchRequest.current = controller
    setBusy(true)
    setSearchError('')
    try {
      const page = await workspaceClient.search(query.trim(), offset, controller.signal)
      if (controller.signal.aborted) return
      if (page.status === 'api_failure') throw new Error('FRED search failed.')
      setResults(offset && results ? { ...page, indicators: [...results.indicators, ...page.indicators] } : page)
      setSearched(query.trim())
    } catch {
      if (!controller.signal.aborted) setSearchError('FRED search is unavailable. Try again or select a curated series.')
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  async function select(indicator: Indicator) {
    if (showingLive && !verified[indicator.id]) {
      const controller = new AbortController()
      searchRequest.current = controller
      setBusy(true)
      setSearchError('')
      try {
        const details = await workspaceClient.series(indicator.id, controller.signal)
        if (controller.signal.aborted) return
        const selected = asIndicator(details.indicator, details)
        setVerified(current => ({ ...current, [selected.id]: details }))
        update(current => ({ features: addIndicator(current, selected).features }))
      } catch {
        if (!controller.signal.aborted) setSearchError('The selected series metadata could not be verified. Try again.')
        return
      } finally {
        if (!controller.signal.aborted) setBusy(false)
      }
    } else {
      update(current => ({ features: addIndicator(current, indicator).features }))
    }
    setPickerOpen(false)
    setQuery('')
    setResults(undefined)
    setSearchError('')
    setFocusedIndicator(indicator.id)
  }

  return <section className="panel">
    <div className="panel-header"><div><h2>Model inputs</h2><p>What economic information are you using?</p></div><Database size={18} aria-hidden /></div>
    <div className="config-body">
      <div className="indicator-trigger">
        <Button variant="secondary" aria-expanded={pickerOpen && !atLimit} aria-controls={pickerId}
          onClick={() => {
            setPickerOpen(!pickerOpen)
            if (!pickerOpen) requestAnimationFrame(() => searchInput.current?.focus())
          }} disabled={atLimit}><Search size={15} aria-hidden />Find an indicator</Button>
        <span className="field-note">{draft.features.length} of {featureLimit} indicators selected{atLimit ? '. Remove one to add another.' : '.'}</span>
      </div>
      <div id={pickerId} hidden={!pickerOpen || atLimit} className="indicator-results">
        <form className="indicator-picker" onSubmit={event => { event.preventDefault(); void search() }}>
          <Field label="Search indicators by name or ID"><TextInput ref={searchInput} type="search" value={query} maxLength={120}
            placeholder="e.g. GDP or DGS10" disabled={busy} onChange={event => { setQuery(event.target.value); setSearchError('') }} /></Field>
          <Button variant="secondary" type="submit" disabled={!term || busy}>Search FRED</Button>
        </form>
        {searchError && <Notice tone="warning">{searchError}</Notice>}
        <p className="field-note" role="status">{busy ? 'Requesting FRED data…' : showingLive
          ? 'FRED search results · ' + (results.total ?? results.indicators.length) + ' matches'
          : catalog.live ? catalog.issues.length ? 'Curated suggestions · some series could not be verified' : 'Curated FRED suggestions'
            : 'Curated suggestions from the saved catalog'}</p>
        {!available.length && <p className="field-note">{showingLive ? 'No selectable matches on this page.' : 'No matching suggestions. Search FRED for other series.'}</p>}
        <ul className="indicator-options">{available.map(item => <li key={item.id}>
          <button type="button" disabled={busy} onClick={() => { void select(item) }}>
            <span><strong>{item.title}</strong> <code>{item.id}</code></span>
            <small>{item.frequency} · {item.units}</small>
          </button>
        </li>)}</ul>
        {showingLive && results.next_offset != null && <div><Button variant="secondary" disabled={busy}
          onClick={() => { void search(results.next_offset!) }}>More FRED results</Button></div>}
      </div>
      {draft.features.map(feature => <FeatureCard key={feature.indicator.id} feature={feature} scheduled={scheduled}
        scheduleFrequency={draft.schedule.frequency} updateDraft={update} initialDetails={verified[feature.indicator.id]}
        focus={(focusedIndicator || params.get('feature')) === feature.indicator.id} />)}
    </div>
  </section>
}

export function AuditData({ draft, update }: { draft: AuditDraft; update: UpdateDraft }) {
  return <div className="page-stack compact-stack">
    <ForecastConfiguration draft={draft} update={update} />
    <SelectedIndicators draft={draft} update={update} />
    <section className="panel">
      <div className="panel-header"><div><h2>Investigation objectives</h2><p>What should ChronoGuard investigate?</p></div><ListChecks size={18} aria-hidden /></div>
      <div className="config-body">
        <fieldset><legend>Temporal risk dimensions</legend><div className="choice-row">
          {(['availability', 'revision'] as const).map(id => <label className="choice" key={id}>
            <input type="checkbox" checked={draft.risks.includes(id)} onChange={event =>
              update({ risks: event.target.checked ? [...draft.risks, id] : draft.risks.filter(risk => risk !== id) })} />{riskLabels[id]}</label>)}
        </div></fieldset>
        <fieldset><legend>Audit depth</legend><div className="depth-options">
          <label className="depth-option"><input type="radio" name="audit-depth" checked={draft.depth === 'quick_check'}
            onChange={() => update({ depth: 'quick_check' })} /><span><strong>Quick Check</strong>
              <small>Check the requested observations for the selected risks at each cutoff.</small></span></label>
          <label className="depth-option"><input type="radio" name="audit-depth" checked={draft.depth === 'full_feature_audit'}
            onChange={() => update({ depth: 'full_feature_audit' })} /><span><strong>Full Feature Audit</strong>
              <small>{draft.risks.includes('availability')
                ? 'Expand publication evidence and look for earlier eligible observations where the archive and query budget allow.'
                : 'Select Publication Lag to investigate first recorded releases and earlier eligible observations.'}</small></span></label>
        </div></fieldset>
      </div>
    </section>
  </div>
}
