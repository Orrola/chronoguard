import { Database, Search } from 'lucide-react'
import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router'
import { asIndicator, workspaceClient } from '../api/client'
import type { CatalogResult, Indicator, ObservationsResult, SeriesDetails, VintagesResult } from '../api/contracts'
import { DateField } from '../components/DateField'
import { Button, DataTable, EmptyState, EvidenceReference, Field, Notice, PageHeader, Select, TextInput } from '../components/ui'
import { addIndicator, featureLimit } from '../lib/auditDraft'
import { daysBetween, formatDate, formatTimestamp, parseDay } from '../lib/dates'
import { useAuditDraft } from '../lib/useAuditDraft'
import { useWorkspaceCatalog } from '../lib/useWorkspaceCatalog'

const ObservationChart = lazy(() => import('../components/charts').then(module => ({ default: module.ObservationChart })))

function ObservationTable({ result }: { result: ObservationsResult }) {
  const label = result.requested_as_of ? 'As of ' + formatDate(result.requested_as_of) : 'Latest observations'
  return <div className="page-stack compact-stack">
    <h3>{label}</h3>
    {result.status === 'archive_unavailable' ? <Notice tone="warning">The requested historical archive is unavailable.</Notice> :
      result.observations.length === 0 ? <p className="field-note">No rows were returned for this window. Publication timing has not been verified.</p> :
        <DataTable label={label}>
          <thead><tr><th scope="col">Observation date</th><th scope="col">Value</th><th scope="col">Vintage interval</th></tr></thead>
          <tbody>{result.observations.map(row => <tr key={row.observation_date}>
            <th scope="row"><code>{formatDate(row.observation_date)}</code></th><td>{row.value ?? 'Missing'}</td>
            <td><code>{formatDate(row.realtime_start)} to {formatDate(row.realtime_end)}</code></td>
          </tr>)}</tbody>
        </DataTable>}
    {result.retrieval && <p className="field-note">{result.frequency} · {result.units} · Retrieved {formatTimestamp(result.retrieval.retrieved_at)}</p>}
  </div>
}

function SeriesHistory({ series }: { series: Indicator }) {
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [asOf, setAsOf] = useState('')
  const [compareAsOf, setCompareAsOf] = useState('')
  const [results, setResults] = useState<ObservationsResult[]>([])
  const [vintages, setVintages] = useState<VintagesResult>()
  const [busy, setBusy] = useState(false)
  const [vintageBusy, setVintageBusy] = useState(false)
  const [error, setError] = useState('')
  const [vintageError, setVintageError] = useState('')
  const request = useRef<AbortController>(null)
  const archiveRequest = useRef<AbortController>(null)
  const executed = useRef<{ start: string; end: string; dates: string[] }>(null)
  useEffect(() => () => { request.current?.abort(); archiveRequest.current?.abort() }, [])

  async function load(nextIndex?: number, offset = 0) {
    const lower = parseDay(start)
    const upper = parseDay(end)
    if (nextIndex === undefined && (!lower || !upper || daysBetween(lower, upper) < 0 || daysBetween(lower, upper) > 365 ||
      (asOf && !parseDay(asOf)) || (compareAsOf && (!parseDay(compareAsOf) || compareAsOf === asOf)))) {
      setError('Enter an ordered observation window of at most 366 days and valid, distinct vintages.')
      return
    }
    const window = nextIndex === undefined ? { start, end, dates: compareAsOf ? [asOf, compareAsOf] : [asOf] } : executed.current
    if (!window) return
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError('')
    try {
      if (nextIndex === undefined) {
        const comparisons: ObservationsResult[] = []
        const problems: string[] = []
        for (const date of window.dates) {
          try {
            comparisons.push(await workspaceClient.observations(series.id, window.start, window.end, date, 0, controller.signal))
          } catch (failure) {
            if (controller.signal.aborted) return
            problems.push(`${date ? 'As of ' + formatDate(date) : 'Latest'}: ${failure instanceof Error ? failure.message : 'Observation retrieval failed.'}`)
          }
        }
        if (!controller.signal.aborted) {
          setResults(comparisons)
          executed.current = { ...window, dates: comparisons.map(result => result.requested_as_of ?? '') }
          setError(problems.join(' '))
        }
      } else {
        const page = await workspaceClient.observations(series.id, window.start, window.end, window.dates[nextIndex], offset, controller.signal)
        setResults(previous => previous.map((prior, index) => index === nextIndex
          ? { ...page, observations: [...prior.observations, ...page.observations] } : prior))
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : 'Observation retrieval failed.')
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  async function loadVintages(offset: number) {
    const controller = new AbortController()
    archiveRequest.current?.abort()
    archiveRequest.current = controller
    setVintageBusy(true)
    setVintageError('')
    try {
      const batch = await workspaceClient.vintages(series.id, offset, controller.signal)
      setVintages(previous => offset && previous ? { ...batch, dates: [...previous.dates, ...batch.dates] } : batch)
    } catch (failure) {
      if (!controller.signal.aborted) setVintageError(failure instanceof Error ? failure.message : 'Vintage retrieval failed.')
    } finally {
      if (!controller.signal.aborted) setVintageBusy(false)
    }
  }

  return <div className="page-stack compact-stack">
    <section className="panel preview-panel"><h2>Observation and vintage comparison</h2>
      <div className="two-columns history-fields">
        <DateField label="Observation start" value={start} onChange={setStart} required />
        <DateField label="Observation end" value={end} onChange={setEnd} required />
        <DateField label="As of (optional)" value={asOf} onChange={setAsOf} />
        <DateField label="Compare vintage (optional)" value={compareAsOf} onChange={setCompareAsOf} />
      </div>
      <p className="field-note">A blank as-of date requests the latest release. Each selected vintage is shown separately at its original frequency.</p>
      <Button variant="secondary" disabled={busy} onClick={() => { void load() }}>{busy ? 'Retrieving observations…' : 'Retrieve observations'}</Button>
      {error && <Notice tone="warning">{error}</Notice>}
      {results.some(result => result.observations.some(row => row.value !== null)) &&
        <Suspense fallback={<p className="field-note">Loading chart…</p>}><ObservationChart results={results} /></Suspense>}
      {results.map((result, index) => <div className="history-result" key={result.requested_as_of ?? 'latest'}>
        <ObservationTable result={result} />
        {result.next_offset !== null && <Button variant="secondary" disabled={busy} onClick={() => { void load(index, result.next_offset!) }}>Load more observations</Button>}
      </div>)}
    </section>
    <section className="panel preview-panel"><h2>Recorded vintage history</h2>
      <p className="field-note">Series-level release and revision dates. These dates alone do not verify the availability of an individual observation.</p>
      {vintageError && <Notice tone="warning">{vintageError}</Notice>}
      {vintages?.status === 'archive_unavailable' && <Notice tone="warning">Recorded vintage coverage is unavailable.</Notice>}
      {!!vintages?.dates.length && <ul className="vintage-dates">{vintages.dates.map(date => <li key={date}><code>{formatDate(date)}</code></li>)}</ul>}
      {(!vintages || vintages.next_offset !== null) && <Button variant="secondary" disabled={vintageBusy} onClick={() => { void loadVintages(vintages?.next_offset ?? 0) }}>
        {vintageBusy ? 'Retrieving vintages…' : vintages ? 'Load more vintage dates' : 'Retrieve vintage dates'}
      </Button>}
    </section>
  </div>
}

export function DataExplorer() {
  const [draft, setDraft] = useAuditDraft()
  const navigate = useNavigate()
  const catalog = useWorkspaceCatalog()
  const [query, setQuery] = useState('')
  const [frequency, setFrequency] = useState('')
  const [role, setRole] = useState('')
  const [params] = useSearchParams()
  const [selected, setSelected] = useState(() => params.get('series') ?? '')
  const [linkedIndicator, setLinkedIndicator] = useState<Indicator>()
  const linkedId = params.get('series')
  useEffect(() => {
    if (!linkedId) return
    const controller = new AbortController()
    workspaceClient.series(linkedId, controller.signal).then(result => setLinkedIndicator(asIndicator(result.indicator, result))).catch(() => {})
    return () => controller.abort()
  }, [linkedId])
  const [search, setSearch] = useState<{ query: string; result: CatalogResult }>()
  const [searchError, setSearchError] = useState('')
  const [searchBusy, setSearchBusy] = useState(false)
  const [details, setDetails] = useState<SeriesDetails>()
  const [detailsError, setDetailsError] = useState('')
  const searchRequest = useRef<AbortController>(null)
  useEffect(() => () => searchRequest.current?.abort(), [])
  const rows = search ? search.result.indicators.map(row => asIndicator(row)) : linkedIndicator &&
    !catalog.rows.some(row => row.id === linkedIndicator.id) ? [linkedIndicator, ...catalog.rows] : catalog.rows
  const matches = rows.filter(row => (!frequency || row.frequency === frequency) && (!role || row.role === role)
    && (search || `${row.title} ${row.id}`.toLowerCase().includes(query.trim().toLowerCase())))
  const current = matches.find(row => row.id === selected) ?? matches[0]
  const currentId = current?.id
  useEffect(() => {
    if (!currentId) return
    const controller = new AbortController()
    workspaceClient.series(currentId, controller.signal).then(result => {
      setDetails(result)
      setDetailsError('')
    }).catch(failure => {
      if (!controller.signal.aborted) setDetailsError(failure.message)
    })
    return () => controller.abort()
  }, [currentId])
  const resolved = details?.indicator.series_id === currentId ? details : undefined
  const active = current && (resolved ? asIndicator(resolved.indicator, resolved) : current)
  const added = current && draft.features.some(feature => feature.indicator.id === current.id)
  const atLimit = draft.features.length >= featureLimit

  async function submitSearch(next = false) {
    const text = next ? search?.query ?? '' : query.trim()
    if (!text) return
    searchRequest.current?.abort()
    const controller = new AbortController()
    searchRequest.current = controller
    setSearchBusy(true)
    setSearchError('')
    try {
      const result = await workspaceClient.search(text, next ? search?.result.next_offset ?? 0 : 0, controller.signal)
      setSearch({ query: text, result: next && search ? { ...result, indicators: [...search.result.indicators, ...result.indicators] } : result })
      setRole('')
      setFrequency('')
    } catch (failure) {
      if (!controller.signal.aborted) setSearchError(failure instanceof Error ? failure.message : 'FRED search failed.')
    } finally {
      if (!controller.signal.aborted) setSearchBusy(false)
    }
  }

  function transfer() {
    if (!active || (atLimit && !added)) return
    setDraft(previous => addIndicator(previous, active))
    navigate(`/audit?${new URLSearchParams({ mode: 'full', stage: 'data', feature: active.id })}`)
  }

  return <div className="page-stack">
    <PageHeader title="Data Explorer">
      Browse curated economic indicators or search FRED. Verify observation coverage and recorded vintages before adding a series to an audit.
    </PageHeader>
    {catalog.error && !search && <Notice tone="warning">{catalog.error} Showing the saved Stage 1 coverage snapshot.</Notice>}
    {catalog.issues.length > 0 && !search && <Notice tone="warning">FRED did not verify all curated entries. Unverified IDs: {catalog.issues.map(item => item.series_id).filter(Boolean).join(', ')}.</Notice>}
    {searchError && <Notice tone="warning">{searchError} {search ? 'The last successful FRED query remains visible.' : 'The catalog remains visible.'}</Notice>}
    <div className="data-layout">
      <section className="panel results-panel" aria-label="Economic indicators">
        <div className="panel-header"><div><h2>Economic indicators</h2><p>{search ? `FRED results for “${search.query}” · ${search.result.total ?? rows.length} matches`
          : `${matches.length} of ${rows.length} ${catalog.live ? 'curated' : 'saved'} series`}</p></div><Database size={18} aria-hidden /></div>
        <form className="filter-grid" onSubmit={event => { event.preventDefault(); void submitSearch() }}>
          <Field label="Search economic indicators"><span className="search-field"><Search size={16} aria-hidden />
            <TextInput type="search" maxLength={120} value={query} onChange={event => setQuery(event.target.value)} placeholder="Name or FRED series ID" />
          </span></Field>
          <Field label="Frequency"><Select value={frequency} onChange={event => setFrequency(event.target.value)}>
            <option value="">All frequencies</option>{[...new Set(rows.map(row => row.frequency))].map(value => <option key={value}>{value}</option>)}
          </Select></Field>
          <Field label="Category"><Select value={role} onChange={event => setRole(event.target.value)}>
            <option value="">All categories</option>{[...new Set(rows.map(row => row.role))].filter(Boolean).map(value => <option key={value}>{value}</option>)}
          </Select></Field>
          <div className="source-row full-grid"><Button type="submit" variant="secondary" disabled={!query.trim() || searchBusy}>
            {searchBusy ? 'Searching FRED…' : 'Search FRED'}</Button>
            {search && <Button variant="secondary" onClick={() => { setSearch(undefined); setQuery(''); setFrequency(''); setRole(''); setSearchError('') }}>Back to catalog</Button>}
          </div>
        </form>
        {matches.length ? <DataTable label="Filtered economic indicators">
          <thead><tr><th scope="col">Series</th><th scope="col">Frequency</th><th scope="col">Units</th></tr></thead>
          <tbody>{matches.map(row => <tr key={row.id} className={current?.id === row.id ? 'selected-row' : ''}>
            <th scope="row"><button type="button" className="series-button" aria-pressed={current?.id === row.id} onClick={() => { setSelected(row.id); setDetailsError('') }}>
              <code>{row.id}</code><span>{row.title}</span>
            </button></th><td>{row.frequency}</td><td>{row.units}</td>
          </tr>)}</tbody>
        </DataTable> : <EmptyState title="No matching series">Change your search or filters to browse indicators.</EmptyState>}
        {search && search.result.next_offset != null && <div className="config-body"><Button variant="secondary" disabled={searchBusy} onClick={() => { void submitSearch(true) }}>Load more FRED results</Button></div>}
      </section>
      <div className="page-stack compact-stack">
        <section className="panel preview-panel">
          <div className="preview-heading"><Database size={17} aria-hidden /><h2>Series details</h2></div>
          {active ? <>
            <code className="series-code">{active.id}</code><h3 className="series-title">{active.title}</h3>
            <p className="field-note">{resolved ? 'Verified FRED metadata' : search ? 'FRED search result · details pending' : catalog.live ? 'Curated indicator · details pending' : 'Saved metadata snapshot'}</p>
            <dl className="detail-list">
              <div><dt>Native frequency</dt><dd>{active.frequency}</dd></div>
              <div><dt>Units</dt><dd>{active.units}</dd></div>
              <div><dt>Seasonal adjustment</dt><dd>{active.adjustment}</dd></div>
              <div><dt>Observation coverage</dt><dd className="date-range">{formatDate(active.start)}<br />{formatDate(active.end)}</dd></div>
              <div><dt>Recorded vintage range</dt><dd className="date-range">{active.archive ? <>{formatDate(active.archive.start)}<br />{formatDate(active.archive.end)}</> : 'Unavailable'}</dd></div>
              <div><dt>Recorded vintages</dt><dd className="font-mono">{active.archive?.count ?? 'Unavailable'}</dd></div>
            </dl>
            {detailsError && <Notice tone="warning">{detailsError}</Notice>}
            {resolved?.vintage_coverage.status === 'api_failure' && <Notice tone="warning">FRED could not complete the vintage coverage check.</Notice>}
            <p className="field-note">Archive bounds describe the series. Historical eligibility depends on the specific observation and cutoff.</p>
            <Button variant="secondary" onClick={transfer} disabled={(atLimit && !added) || Boolean(search && !resolved)}>
              {added ? 'View in Audit' : 'Add to Audit'}</Button>
            {atLimit && !added && <p className="field-note">The audit already contains the maximum of five indicators.</p>}
          </> : <EmptyState title="No series selected">Select a matching series to inspect its metadata.</EmptyState>}
        </section>
        {active && <SeriesHistory key={active.id} series={active} />}
      </div>
      {!catalog.live && !search && <div className="source-row"><EvidenceReference path="data/diagnostics/series_metadata.csv" /><EvidenceReference path="data/diagnostics/vintage_coverage.csv" /></div>}
    </div>
  </div>
}
