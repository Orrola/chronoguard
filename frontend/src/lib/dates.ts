const dayMilliseconds = 86_400_000
const monthFormatter = new Intl.DateTimeFormat('en-US', { month: 'long', year: 'numeric', timeZone: 'UTC' })
const dayFormatter = new Intl.DateTimeFormat('en-US', { dateStyle: 'full', timeZone: 'UTC' })
const easternDate = new Intl.DateTimeFormat('en-US', { year: 'numeric', month: '2-digit', day: '2-digit', timeZone: 'America/New_York' })

export function utcDate(year: number, month: number, day: number) {
  const date = new Date(0)
  date.setUTCFullYear(year, month, day)
  return date
}

export function isoDay(date: Date) {
  return date.toISOString().slice(0, 10)
}

export function parseDay(value: string) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith('0000')) return null
  const [year, month, day] = value.split('-').map(Number)
  const date = utcDate(year, month - 1, day)
  return date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day ? date : null
}

export function formatDate(value?: string | null, fallback = 'Unavailable') {
  return value && parseDay(value) ? value : fallback
}

export function formatTimestamp(value: string) {
  if (!/^\d{4}-\d{2}-\d{2}T.*(?:Z|[+-]\d{2}:\d{2})$/.test(value)) return formatDate(value)
  const date = new Date(value)
  return Number.isFinite(date.valueOf()) ? date.toISOString().slice(0, 19).replace('T', ' ') + ' UTC' : 'Unavailable'
}

export function historicalToday(now = new Date()) {
  const part = (type: 'year' | 'month' | 'day') => easternDate.formatToParts(now).find(item => item.type === type)?.value
  return [part('year'), part('month'), part('day')].join('-')
}

export const addDays = (date: Date, days: number) => new Date(date.valueOf() + days * dayMilliseconds)
export const daysBetween = (start: Date, end: Date) => (end.valueOf() - start.valueOf()) / dayMilliseconds
export const monthTitle = (date: Date) => monthFormatter.format(date)
export const monthDayLabel = (date: Date) => dayFormatter.format(date)
export const weekdays = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'] as const
export const quarterLabel = (value: string) => parseDay(value)
  ? `${value.slice(0, 4)} Q${Math.ceil(Number(value.slice(5, 7)) / 3)}`
  : 'Unavailable'
