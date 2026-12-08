import assert from 'node:assert/strict'
import { test } from 'node:test'
import { addDays, formatDate, formatTimestamp, historicalToday, isoDay, monthDayLabel, monthTitle, parseDay, quarterLabel } from '../src/lib/dates.ts'

test('validates ISO calendar days without rolling over invalid dates', () => {
  for (const value of ['', '2024-2-29', '2023-02-29', '1900-02-29', '2024-13-01', '2024-04-31', '0000-01-01']) {
    assert.equal(parseDay(value), null, value)
  }
  for (const value of ['0001-01-01', '0099-05-01', '2000-02-29', '2024-02-29', '9999-12-31']) {
    assert.equal(isoDay(parseDay(value)), value)
  }
  assert.equal(formatDate('', 'Not set'), 'Not set')
})

test('uses English calendar labels and UTC date-only arithmetic', () => {
  const leapDay = parseDay('2024-02-29')
  assert.equal(monthTitle(leapDay), 'February 2024')
  assert.equal(monthDayLabel(leapDay), 'Thursday, February 29, 2024')
  assert.equal(isoDay(addDays(leapDay, 1)), '2024-03-01')
  assert.equal(quarterLabel('2024-07-01'), '2024 Q3')
  assert.equal(formatTimestamp('2024-03-01T01:01:00+08:00'), '2024-02-29 17:01:00 UTC')
  assert.equal(historicalToday(new Date('2024-03-01T01:01:00Z')), '2024-02-29')
})
