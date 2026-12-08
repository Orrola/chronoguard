import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import { chooseIndicator, selectObservation } from './auditInputs'

const output = process.env.CHRONOGUARD_LIVE_OUTPUT
const screenshots = process.env.CHRONOGUARD_SCREENSHOTS

test('I07 runs a real historical GDP audit through the React workspace', async ({ page }) => {
  test.skip(process.env.CHRONOGUARD_LIVE !== '1', 'Real FRED and Vertex acceptance runs only when explicitly enabled.')
  test.setTimeout(160_000)
  const started = Date.now()
  const errors: string[] = []
  let submissions = 0
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()) })
  page.on('request', request => {
    if (request.method() === 'POST' && new URL(request.url()).pathname === '/api/v1/audits') submissions += 1
  })

  await page.goto('/audit?mode=full')
  await expect(page.getByText('API connected', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: /Feature Risk Audit/ }).click()
  await page.getByRole('checkbox', { name: 'Data revision' }).uncheck()
  await page.getByRole('radio', { name: /^Full Feature Audit/ }).check()
  await page.getByRole('textbox', { name: 'Forecast cutoff', exact: true }).fill('2024-06-30')
  await chooseIndicator(page, 'A191RL1Q225SBEA')
  await selectObservation(page, 'A191RL1Q225SBEA', '2024-04-01', 'Quarter')
  await page.getByLabel('How are you using this feature?').selectOption('proposed')
  await page.getByRole('navigation', { name: 'Configuration stages' }).getByRole('button', { name: 'Review & Run' }).click()

  const submitted = page.waitForRequest(request => request.method() === 'POST' && request.url().endsWith('/api/v1/audits'))
  const acknowledgement = page.waitForResponse(response => response.url().endsWith('/api/v1/audits') && response.request().method() === 'POST')
  const connected = page.waitForResponse(response => /\/audits\/[^/]+\/events(?:\?|$)/.test(response.url()))
  const retrieved = page.waitForResponse(response => /\/audits\/[^/]+\/report$/.test(response.url()))
  await page.getByRole('button', { name: 'Run Investigation', exact: true }).click()
  const payload = (await submitted).postDataJSON()
  expect(payload.dimensions).toEqual(['availability'])
  expect(payload.features[0]).toMatchObject({ series_id: 'A191RL1Q225SBEA', observation_start: '2024-04-01', usage: 'proposed' })
  expect(payload.forecast_cutoff).toBe('2024-06-30')
  expect((await acknowledgement).status()).toBe(202)
  expect((await connected).headers()['content-type']).toContain('text/event-stream')
  await page.locator('.execution-details > summary').click()
  const events = page.getByRole('list', { name: 'Observed backend events' })
  await expect(events.getByText('tool started', { exact: true }).first()).toBeVisible({ timeout: 100_000 })

  if (screenshots) {
    await mkdir(screenshots, { recursive: true })
    await page.locator('#execution-preview').scrollIntoViewIfNeeded()
    await page.screenshot({ path: join(screenshots, 'live-execution.png'), fullPage: true, animations: 'disabled' })
  }
  const response = await retrieved
  expect(response.status()).toBe(200)
  const report = await response.json()
  expect(report.status).toBe('completed')
  await expect(page.getByTestId('live-report')).toBeVisible()
  await expect(page.getByRole('table', { name: 'Verified eligible alternatives' }).getByRole('row', { name: /^2024-01-01/ })).toBeVisible()
  await expect(events.getByText('report available', { exact: true })).toBeVisible()
  expect(submissions).toBe(1)
  expect(errors).toEqual([])
  if (screenshots) {
    await page.locator('#report-preview').scrollIntoViewIfNeeded()
    await page.screenshot({ path: join(screenshots, 'live-report.png'), fullPage: true, animations: 'disabled' })
  }
  if (output) {
    await mkdir(output, { recursive: true })
    await writeFile(join(output, 'browser_initial.json'), JSON.stringify({
      case: 'I07', passed: true, source: 'Chrome to FastAPI, live FRED and Vertex ADC', recorded_at: new Date().toISOString(),
      elapsed_seconds: (Date.now() - started) / 1000, submissions, risk: report.features[0].actual_leakage_status,
      eligible_alternative: '2024-01-01', backend_status: report.status, evidence_count: report.evidence_ids.length,
      execution: { model_calls_recorded: report.execution.model_calls_recorded, fred_http_requests: report.execution.fred_http_requests,
        token_usage_by_agent: report.execution.token_usage_by_agent, duration_seconds: report.execution.duration_seconds },
    }, null, 2) + '\n')
  }
})

test('loads live PAYEMS metadata and compares two genuine GDP vintages', async ({ page }) => {
  test.skip(process.env.CHRONOGUARD_LIVE !== '1', 'Live FRED is opt-in.')
  await page.goto('/data')
  await page.getByRole('searchbox', { name: 'Search economic indicators' }).fill('all employees total nonfarm')
  await page.getByRole('button', { name: 'Search FRED' }).click()
  await page.getByRole('button', { name: /PAYEMS/ }).click({ timeout: 25_000 })
  await expect(page.getByText('Verified FRED metadata', { exact: true })).toBeVisible({ timeout: 25_000 })
  await expect(page.getByRole('button', { name: 'Add to Audit' })).toBeEnabled()
  await page.getByRole('button', { name: 'Back to catalog' }).click()
  await page.getByRole('button', { name: /A191RL1Q225SBEA/ }).click({ timeout: 25_000 })
  await page.getByRole('textbox', { name: 'Observation start', exact: true }).fill('2024-01-01')
  await page.getByRole('textbox', { name: 'Observation end', exact: true }).fill('2024-01-01')
  await page.getByRole('textbox', { name: 'As of (optional)', exact: true }).fill('2024-05-01')
  await page.getByRole('textbox', { name: 'Compare vintage (optional)', exact: true }).fill('2024-06-01')
  await page.getByRole('button', { name: 'Retrieve observations' }).click()
  await expect(page.getByRole('table', { name: 'As of 2024-05-01' }).getByRole('cell', { name: '1.6', exact: true })).toBeVisible({ timeout: 25_000 })
  await expect(page.getByRole('table', { name: 'As of 2024-06-01' }).getByRole('cell', { name: '1.3', exact: true })).toBeVisible({ timeout: 25_000 })
  await expect(page.getByRole('img', { name: /Native-frequency observation history/ })).toBeVisible()
  await page.getByRole('button', { name: 'Retrieve vintage dates' }).click()
  await expect(page.getByRole('button', { name: 'Load more vintage dates' })).toBeVisible({ timeout: 25_000 })
  if (screenshots) {
    await mkdir(screenshots, { recursive: true })
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.screenshot({ path: join(screenshots, 'live-data-explorer.png'), fullPage: true, animations: 'disabled' })
  }
  await page.goto('/audit?mode=feature')
  const payrolls = await chooseIndicator(page, 'PAYEMS', true)
  await payrolls.getByText('Series details and vintages', { exact: true }).click()
  await page.getByRole('link', { name: 'Inspect in Data Explorer' }).click()
  await expect(page.getByRole('heading', { name: 'All Employees, Total Nonfarm' })).toBeVisible({ timeout: 20_000 })
})
