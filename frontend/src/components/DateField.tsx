import { CalendarDays, ChevronLeft, ChevronRight } from 'lucide-react'
import { useId, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import { addDays, formatDate, historicalToday, isoDay, monthDayLabel, monthTitle, parseDay, utcDate, weekdays } from '../lib/dates'
import { Button, TextInput } from './ui'

function moveMonth(date: Date, months: number) {
  const year = date.getUTCFullYear()
  const month = date.getUTCMonth() + months
  return utcDate(year, month, Math.min(date.getUTCDate(), utcDate(year, month + 1, 0).getUTCDate()))
}

export function DateField({ label, value, onChange, required = false }: {
  label: string; value: string; onChange: (value: string) => void; required?: boolean
}) {
  const id = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const active = useRef<HTMLButtonElement>(null)
  const [touched, setTouched] = useState(false)
  const [focused, setFocused] = useState(false)
  const [cursor, setCursor] = useState(() => parseDay(value) ?? parseDay(historicalToday())!)
  const first = utcDate(cursor.getUTCFullYear(), cursor.getUTCMonth(), 1)
  const start = addDays(first, -first.getUTCDay())
  const activeValue = isoDay(cursor)
  const invalid = (focused ? value.length === 10 : touched) && (value ? !parseDay(value) : required)
  const select = (date: Date) => {
    setTouched(true)
    onChange(isoDay(date))
    dialog.current?.close()
  }

  function focusDay(date: Date) {
    if (date.getUTCFullYear() < 1 || date.getUTCFullYear() > 9999) return
    setCursor(date)
    requestAnimationFrame(() => { if (dialog.current?.open) active.current?.focus() })
  }

  function open() {
    dialog.current?.showModal()
    focusDay(parseDay(value) ?? parseDay(historicalToday())!)
  }

  function handleKeys(event: KeyboardEvent<HTMLButtonElement>, date: Date) {
    const deltas: Record<string, number> = {
      ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7, Home: -date.getUTCDay(), End: 6 - date.getUTCDay(),
    }
    if (event.key === 'PageUp' || event.key === 'PageDown') {
      event.preventDefault()
      focusDay(moveMonth(date, (event.key === 'PageUp' ? -1 : 1) * (event.shiftKey ? 12 : 1)))
    } else if (event.key in deltas) {
      event.preventDefault()
      focusDay(addDays(date, deltas[event.key]))
    }
  }

  return <div className="field date-field">
    <label htmlFor={id}>{label}</label>
    <div className="date-input-row">
      <TextInput id={id} className="font-mono" placeholder="YYYY-MM-DD" value={value} maxLength={10} autoComplete="off"
        spellCheck={false} aria-required={required || undefined} aria-invalid={invalid || undefined}
        aria-describedby={invalid ? `${id}-error` : undefined}
        onChange={event => onChange(event.target.value)} onFocus={() => setFocused(true)}
        onBlur={() => { setFocused(false); setTouched(true) }} />
      <Button variant="secondary" ref={trigger} aria-label={`Open ${label.toLowerCase()} calendar`} aria-haspopup="dialog" onClick={open}>
        <CalendarDays size={16} aria-hidden />
      </Button>
    </div>
    {invalid && <small id={`${id}-error`} className="date-error">{value ? 'Enter a valid date in YYYY-MM-DD.' : 'Enter a date in YYYY-MM-DD.'}</small>}
    <dialog className="panel date-calendar" aria-label={`${label} calendar`} ref={dialog} onClose={() => trigger.current?.focus()}
      onClick={event => { if (event.target === event.currentTarget) dialog.current?.close() }}>
      <div className="calendar-body">
        <div className="calendar-header">
          <Button variant="secondary" aria-label="Previous month" onClick={() => focusDay(moveMonth(cursor, -1))}><ChevronLeft size={16} aria-hidden /></Button>
          <strong id={`${id}-month`} aria-live="polite">{monthTitle(cursor)}</strong>
          <Button variant="secondary" aria-label="Next month" onClick={() => focusDay(moveMonth(cursor, 1))}><ChevronRight size={16} aria-hidden /></Button>
        </div>
        <table className="calendar-grid" aria-labelledby={`${id}-month`}>
          <thead><tr>{weekdays.map(day => <th key={day} scope="col" aria-label={day}>{day.slice(0, 3)}</th>)}</tr></thead>
          <tbody>{Array.from({ length: 6 }, (_, row) => <tr key={row}>{weekdays.map((day, col) => {
            const date = addDays(start, row * 7 + col)
            const iso = isoDay(date)
            const valid = date.getUTCFullYear() >= 1 && date.getUTCFullYear() <= 9999
            return <td key={day}>{valid && <button type="button" aria-label={monthDayLabel(date)} aria-pressed={iso === value}
              tabIndex={iso === activeValue ? 0 : -1} ref={iso === activeValue ? active : undefined}
              className={date.getUTCMonth() !== cursor.getUTCMonth() ? 'calendar-outside' : undefined}
              onKeyDown={event => handleKeys(event, date)} onClick={() => select(date)}>{date.getUTCDate()}</button>}</td>
          })}</tr>)}</tbody>
        </table>
        <div className="calendar-footer">
          <span className="font-mono">{formatDate(value, 'No date selected')}</span>
          <Button variant="secondary" onClick={() => dialog.current?.close()}>Close</Button>
        </div>
      </div>
    </dialog>
  </div>
}
