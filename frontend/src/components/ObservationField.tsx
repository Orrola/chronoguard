import { useEffect, useState } from 'react'
import { workspaceClient } from '../api/client'
import type { Indicator } from '../api/contracts'
import { monthTitle, parseDay, quarterLabel } from '../lib/dates'
import { DateField } from './DateField'
import { Field, Select, TextInput } from './ui'

type ObservationProps = { indicator: Indicator; label: string; value: string; onChange: (day: string) => void; required?: boolean }

export function observationLabel(day: string, frequency: string) {
  const date = parseDay(day)
  if (!date) return 'Not set'
  switch (frequency.toLowerCase()) {
    case 'quarterly': return quarterLabel(day)
    case 'monthly': return monthTitle(date)
    case 'annual': return day.slice(0, 4)
    default: return day
  }
}

function useObservationDates(id: string, start: string, end: string) {
  const key = start && end ? id + '/' + start + '/' + end : ''
  const [result, setResult] = useState<{ key: string; days: string[]; failed?: boolean }>()
  useEffect(() => {
    if (!key) return
    const controller = new AbortController()
    const timer = setTimeout(async () => {
      try {
        const days: string[] = []
        let offset = 0
        do {
          const page = await workspaceClient.observations(id, start, end, '', offset, controller.signal)
          days.push(...page.observations.map(row => row.observation_date).filter(day => parseDay(day) && start <= day && day <= end))
          const next = page.next_offset
          if (next == null) break
          if (!Number.isInteger(next) || next <= offset || next > 366) throw new Error('Invalid observation page.')
          offset = next
        } while (offset)
        if (!controller.signal.aborted) setResult({ key, days: [...new Set(days)].sort() })
      } catch {
        if (!controller.signal.aborted) setResult({ key, days: [], failed: true })
      }
    }, 260)
    return () => { clearTimeout(timer); controller.abort() }
  }, [key, id, start, end])
  return result?.key === key ? result : undefined
}

function ExactObservation({ indicator, label, value, onChange, required }: ObservationProps) {
  const day = parseDay(value) ? value : ''
  const result = useObservationDates(indicator.id, day, day)
  const note = !day || !result ? '' : result.failed
    ? 'This date could not be checked against the latest observations.'
    : result.days.length ? 'Date returned by FRED. Availability at the forecast cutoff is checked separately.'
      : 'FRED did not return this date in the latest data. Check the requested date or keep it for the audit.'
  return <div className="observation-control">
    <DateField label={label} value={value} onChange={onChange} required={required} />
    {note && <p className="field-note" role="status">{note}</p>}
  </div>
}

function PeriodObservation({ indicator, label, value, onChange, required, frequency }: ObservationProps & { frequency: string }) {
  const [year, setYear] = useState(() => parseDay(value) ? value.slice(0, 4) : '')
  const [exact, setExact] = useState(false)
  const completeYear = /^\d{4}$/.test(year) && year !== '0000'
  const result = useObservationDates(indicator.id, completeYear && !exact ? year + '-01-01' : '',
    completeYear && !exact ? year + '-12-31' : '')
  const days = result?.days ?? []
  const options = days.map(day => ({ day, name: observationLabel(day, frequency) }))
  const selected = parseDay(value) && value.startsWith(year) ? value : ''
  const period = frequency === 'quarterly' ? 'Quarter' : frequency === 'monthly' ? 'Month' : 'Available observation'
  function switchMethod() {
    if (exact) setYear(parseDay(value) ? value.slice(0, 4) : '')
    setExact(!exact)
  }
  return <div className="observation-control">
    {exact ? <ExactObservation indicator={indicator} label={label + ' date'} value={value} onChange={onChange} required={required} />
      : <>
        <div className="observation-selects">
          <Field label={label + ' year'}><TextInput inputMode="numeric" maxLength={4} placeholder="YYYY" autoComplete="off"
            aria-required={required || undefined} value={year} onChange={event => {
              const next = event.target.value.replace(/\D/g, '')
              if (next === year) return
              setYear(next)
              if (value) onChange('')
            }} /></Field>
          <Field label={period}><Select value={selected} aria-required={required || undefined} disabled={!options.length && !selected}
            onChange={event => onChange(event.target.value)}>
            <option value="">{completeYear ? 'Select an observation' : 'Enter a year first'}</option>
            {selected && !days.includes(selected) && <option value={selected}>{observationLabel(selected, frequency)} ({selected})</option>}
            {options.map(({ day, name }) => <option key={day} value={day}>
              {name}{options.some(option => option.day !== day && option.name === name) ? ' (' + day + ')' : ''}
            </option>)}
          </Select></Field>
        </div>
        {completeYear && <p className="field-note" role="status">{selected ? 'Selected observation date: ' + selected + '.' : ''}
          {result?.failed ? ' FRED observation dates could not be loaded.' : result && !days.length ? ' FRED returned no observation dates for this year.'
            : !result ? ' Loading FRED observation dates…' : selected && !days.includes(selected) ? ' This date is absent from the latest response.'
              : !selected ? 'Choose an observation for this year.' : ''}
        </p>}
      </>}
    <button type="button" className="text-link observation-method" onClick={switchMethod}>{exact ? 'Choose by period' : 'Enter an exact date instead'}</button>
  </div>
}

export function ObservationField(props: ObservationProps) {
  const frequency = props.indicator.frequency.toLowerCase()
  if (['quarterly', 'monthly', 'annual'].includes(frequency)) return <PeriodObservation {...props} frequency={frequency} />
  return <div className="observation-control">
    <ExactObservation {...props} />
    {frequency !== 'daily' && <p className="field-note">Use the exact FRED observation date for this frequency.</p>}
  </div>
}
