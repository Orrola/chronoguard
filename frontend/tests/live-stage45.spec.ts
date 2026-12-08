import { createHash } from 'node:crypto'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import { chooseIndicator, selectObservation } from './auditInputs'
import type { Page } from '@playwright/test'
import type { AuditRequest } from '../src/api/contracts'

const output = process.env.CHRONOGUARD_STAGE45_OUTPUT
const screenshots = process.env.CHRONOGUARD_SCREENSHOTS
const phase = process.env.CHRONOGUARD_STAGE45_PHASE ?? 'initial'
const observedReports = new WeakMap<Page, Record<string, unknown>>()
const target = 'Next-quarter average U.S. ten-year Treasury yield'

test.describe.configure({ mode: 'default', timeout: 155_000 })
test.beforeEach(() => test.skip(process.env.CHRONOGUARD_STAGE45_LIVE !== '1', 'Live acceptance is opt-in.'))

async function record(id: string, details: Record<string, unknown>) {
  if (!output) return
  const protocol = await readFile('../evals/STAGE_4_5_ACCEPTANCE.md')
  await mkdir(output, { recursive: true })
  await writeFile(join(output, id.toLowerCase() + '_' + phase + '.json'), JSON.stringify({
    id, phase, source: 'Chrome on the local production build and same-origin API',
    protocol_sha256: createHash('sha256').update(protocol).digest('hex'),
    recorded_at: new Date().toISOString(),
    ...(phase === 'recheck' ? { reason: process.env.CHRONOGUARD_STAGE45_RECHECK_REASON } : {}),
    ...details,
  }, null, 2) + '\n', { flag: 'wx' })
}

test.afterEach(async ({ page }, info) => {
  if (info.status === 'failed' || info.status === 'timedOut') {
    await record(info.title.slice(0, 3), { passed: false, browser_status: info.status,
      route: new URL(page.url()).pathname, elapsed_seconds: info.duration / 1000,
      ...observedReports.get(page) })
  }
})

async function screenshot(page: Page, name: string) {
  if (!screenshots) return
  await mkdir(screenshots, { recursive: true })
  await page.evaluate(() => { window.scrollTo(0, 0); return document.fonts.ready })
  await page.screenshot({ path: join(screenshots, name + '.png'), fullPage: true, animations: 'disabled' })
}

function stage(page: Page, name: string) {
  return page.getByRole('navigation', { name: 'Configuration stages' }).getByRole('button', { name, exact: true }).click()
}

async function feature(page: Page, id: string, date: string) {
  const card = await chooseIndicator(page, id)
  await selectObservation(page, id, date, id === 'A191RL1Q225SBEA' ? 'Quarter' : 'Month')
  await card.getByLabel('How are you using this feature?').selectOption('proposed')
}

async function configure(page: Page, path: string) {
  await page.goto(path)
  await expect(page.getByText('API connected', { exact: true })).toBeVisible()
  await page.getByRole('textbox', { name: 'Forecast cutoff', exact: true }).fill('2024-03-31')
  await page.getByRole('radio', { name: /^Full Feature Audit/ }).check()
  await feature(page, 'A191RL1Q225SBEA', '2024-01-01')
}

async function submit(page: Page, verify: (body: AuditRequest) => void, executionScreenshot?: string) {
  const started = Date.now()
  let posts = 0
  let streamStatus = 0
  let streamType = ''
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().endsWith('/api/v1/audits')) posts += 1
  })
  page.on('response', response => {
    if (/\/audits\/[^/]+\/events$/.test(new URL(response.url()).pathname)) {
      streamStatus = response.status()
      streamType = response.headers()['content-type']
    }
  })
  await stage(page, 'Review & Run')
  const request = page.waitForRequest(request => request.method() === 'POST' && request.url().endsWith('/api/v1/audits'))
  const response = page.waitForResponse(response => /\/audits\/[^/]+\/report$/.test(response.url()), { timeout: 137_000 })
  await page.getByRole('button', { name: 'Run Investigation', exact: true }).click()
  verify((await request).postDataJSON())
  await page.locator('.execution-details > summary').click()
  const events = page.getByRole('list', { name: 'Observed backend events' })
  await expect(events.getByText('tool started', { exact: true }).first()).toBeVisible({ timeout: 110_000 })
  if (executionScreenshot) await screenshot(page, executionScreenshot)
  const finished = await response
  expect(finished.status()).toBe(200)
  const report = await finished.json()
  observedReports.set(page, { ...execution(report), submissions: posts, sse_http_status: streamStatus })
  await expect(page.getByTestId('live-report')).toBeVisible()
  await expect(events.getByText('report available', { exact: true })).toBeVisible()
  expect(posts).toBe(1)
  expect(streamStatus).toBe(200)
  expect(streamType).toContain('text/event-stream')
  return { report, events, elapsed_seconds: (Date.now() - started) / 1000 }
}

function observeErrors(page: Page) {
  const failures: string[] = []
  page.on('pageerror', () => failures.push('browser_exception'))
  page.on('console', message => { if (message.type() === 'error') failures.push('console_error') })
  return failures
}

function execution(report: Record<string, unknown>) {
  const info = report.execution as Record<string, unknown>
  return { status: report.status, evidence_count: (report.evidence_ids as unknown[]).length,
    provider_usage: Object.fromEntries(['duration_seconds', 'model_calls_recorded', 'fred_http_requests', 'token_usage_by_agent']
      .map(key => [key, info[key]])),
    roles: (info.agent_executions as { role: string; status: string }[]).map(({ role, status }) => ({ role, status })),
  }
}

async function download(page: Page, label: string) {
  const pending = page.waitForEvent('download')
  await page.getByRole('button', { name: label, exact: true }).click()
  return readFile(await (await pending).path(), 'utf8')
}

test('J01 actual GDP availability, vintage evidence and browser downloads', async ({ page }) => {
  const errors = observeErrors(page)
  await configure(page, '/audit?mode=feature')
  const { report, elapsed_seconds } = await submit(page, body => {
    expect(body).toMatchObject({ forecast_cutoff: '2024-03-31', granularity: 'single_cutoff', depth: 'full_feature_audit',
      dimensions: ['availability', 'revision'], features: [{ series_id: 'A191RL1Q225SBEA', observation_start: '2024-01-01', usage: 'proposed' }] })
  })
  expect(report.status).toBe('completed')
  const result = report.features[0]
  expect(result).toMatchObject({ historical_availability: 'not_fully_available',
    feature_eligibility: 'not_eligible_for_examined_dates', actual_leakage_status: 'POTENTIAL_RISK' })
  const first = result.publication_lag.find((row: { observation_date: string }) => row.observation_date === '2024-01-01')
  expect(first.first_recorded_release).toBe('2024-04-25')
  const alternative = result.recommended_eligible_alternatives.find((row: { recommended_observation_date: string }) => row.recommended_observation_date === '2023-10-01')
  expect(Number(alternative.point_in_time_value)).toBeCloseTo(3.4)
  const table = page.getByRole('table', { name: 'Verified eligible alternatives' })
  const anchor = table.getByRole('row', { name: /2023-10-01/ }).getByRole('link', { name: alternative.evidence_id })
  const href = await anchor.getAttribute('href')
  expect(href).toBeTruthy()
  await anchor.click()
  await expect(page.locator(href!)).toHaveAttribute('open', '')
  await expect(page.locator(href!)).toContainText(alternative.evidence_id)
  const json = JSON.parse(await download(page, 'Download report JSON'))
  expect(json.evidence_ids).toEqual(report.evidence_ids)
  const csv = await download(page, 'Download feature CSV')
  for (const value of ['2024-03-31', '2024-04-25', first.evidence_id]) expect(csv).toContain(value)
  expect(errors).toEqual([])
  await record('J01', { passed: true, elapsed_seconds, ...execution(report), console_errors: errors.length,
    availability: result.historical_availability, eligibility: result.feature_eligibility, usage_risk: result.actual_leakage_status,
    first_recorded_release: first.first_recorded_release, eligible_observation: alternative.recommended_observation_date,
    eligible_value: alternative.point_in_time_value, verified_exports: ['report_json', 'feature_evidence_csv'] })
})

test('J02 actual full audit with parallel evidence and evaluated remediation scope', async ({ page }) => {
  const errors = observeErrors(page)
  await configure(page, '/audit?mode=full')
  await feature(page, 'CPIAUCSL', '2024-03-01')
  await feature(page, 'UNRATE', '2024-03-01')
  await stage(page, 'Model & Evaluation')
  await page.getByLabel('Model type').fill('XGBoost Regressor')
  await page.getByLabel('Prediction target').fill(target)
  await page.getByLabel('Primary metric').selectOption('rmse')
  await page.getByLabel('Secondary metrics').fill('mae')
  await page.getByRole('checkbox', { name: 'Include remediation recommendations' }).check()
  await stage(page, 'Review & Run')
  await screenshot(page, '02-full-audit-configuration')
  const { report, events, elapsed_seconds } = await submit(page, body => {
    expect(body).toMatchObject({ forecast_cutoff: '2024-03-31', granularity: 'single_cutoff', depth: 'full_feature_audit',
      dimensions: ['availability', 'revision', 'model_impact'], evaluation_mode: 'evaluation_plan',
      features: [['A191RL1Q225SBEA', '2024-01-01'], ['CPIAUCSL', '2024-03-01'], ['UNRATE', '2024-03-01']]
        .map(([series_id, observation_start]) => ({ series_id, observation_start, usage: 'proposed' })),
      model_specification: { model_type: 'XGBoost Regressor', prediction_task: 'regression', target_type: 'continuous', prediction_target: target },
      evaluation_configuration: { primary_metric: 'rmse', secondary_metrics: ['mae'] },
      remediation: { include_remediation_recommendations: true } })
  }, '03-real-agent-execution')
  await screenshot(page, '04-unified-model-risk-report')
  expect(report.status).toBe('completed')
  const trace = (await events.getByRole('listitem').allTextContents()).reverse()
  const parallel = trace.findIndex(row => /specialists dispatched.*Availability Auditor.*Revision Auditor.*Parallel dispatch/.test(row))
  const review = trace.findIndex((row, index) => index > parallel && /lead review.*Availability Auditor.*Revision Auditor/.test(row))
  const impact = trace.findIndex(row => /specialists dispatched.*Model Impact Analyst/.test(row))
  expect(parallel).toBeGreaterThanOrEqual(0)
  expect(review).toBeGreaterThan(parallel)
  expect(impact).toBeGreaterThan(review)
  expect(report.model_evaluation.status).toBe('evaluation_planned')
  expect(report.model_evaluation.metrics).toHaveLength(0)
  const statuses = report.remediation.recommendations.map((row: { validation_status: string }) => row.validation_status)
  expect(statuses).toEqual(expect.arrayContaining(['verified_data_correction', 'candidate_model_improvement']))
  for (const name of ['Publication Lag Analysis', 'Data Revision Analysis', 'Proposed Model Evaluation Plan', 'Recommended Next Actions']) {
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  }
  expect(errors).toEqual([])
  await record('J02', { passed: true, elapsed_seconds, ...execution(report), console_errors: errors.length,
    observed_order: ['parallel_availability_revision', 'lead_review', 'model_impact'],
    evaluation_status: report.model_evaluation.status, customer_performance_metrics: 0, remediation_statuses: statuses })
})

test('J03 production browser reviews the frozen Experiment Lab and navigation', async ({ page }) => {
  const started = Date.now()
  const errors = observeErrors(page)
  let auditPosts = 0
  page.on('request', request => { if (request.method() === 'POST' && request.url().endsWith('/api/v1/audits')) auditPosts += 1 })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Build more reliable time-series models.', exact: true })).toBeVisible()
  await screenshot(page, '01-overview')
  await page.goto('/data')
  await expect(page.getByRole('heading', { name: 'Data Explorer', exact: true })).toBeVisible()
  await expect(page.getByText('A191RL1Q225SBEA', { exact: true }).first()).toBeVisible()
  await screenshot(page, '05-data-explorer')
  await page.goto('/experiments')
  await expect(page.getByText('9.60% lower RMSE')).toBeVisible()
  for (const value of ['0.836377', '1.146983', '1.167916', '1.055837']) await expect(page.getByRole('cell', { name: value, exact: true })).toBeVisible()
  for (const title of ['Current observation · latest vintage', 'Eligible observation · latest vintage', 'Eligible observation · historical vintage', 'Point-in-time data · inner-selected strategy']) {
    await expect(page.getByText(title, { exact: false }).first()).toBeVisible()
  }
  await screenshot(page, '06-experiment-lab')
  await page.getByRole('tab', { name: 'Feature Diagnostics' }).click()
  for (const name of ['Feature revision exposure at fitting cutoff', 'Saved A/B/C observation and vintage lineage', 'Fixed feature ablation', 'Saved coefficient diagnostics']) {
    await expect(page.getByRole('table', { name, exact: true })).toBeVisible()
  }
  await screenshot(page, '09-feature-diagnostics')
  await page.getByRole('tab', { name: 'Remediation Analysis' }).click()
  await expect(page.getByRole('table', { name: 'Selected Model D hyperparameters' }).locator('tbody tr')).toHaveCount(19)
  const winners = page.getByRole('table', { name: 'Inner-validation winners by family' })
  await expect(winners.locator('tbody tr')).toHaveCount(3)
  await page.getByLabel('Inspect inner-validation origin').selectOption('2021-03-31')
  const ridge = winners.getByRole('row', { name: /D2 · Standard Ridge/ }).getByRole('cell')
  await expect(ridge.nth(1)).toHaveText('1')
  await expect(ridge.nth(2)).toHaveText('0')
  await screenshot(page, '07-remediation-analysis')
  await page.getByRole('tab', { name: 'Out-of-time Validation' }).click()
  await expect(page.getByText('0.41% higher RMSE')).toBeVisible()
  for (const value of ['0.941767', '0.945647']) await expect(page.getByRole('cell', { name: value, exact: true })).toBeVisible()
  await expect(page.getByRole('row', { name: /2026 Q4.*incomplete/ })).toBeVisible()
  await screenshot(page, '08-2026-out-of-time')
  await page.getByRole('tab', { name: 'Experiment Provenance' }).click()
  await expect(page.getByText('The API verified the same frozen protocol as the bundled experiment charts.')).toBeVisible()
  await expect(page.getByText(/Matched comparisons are descriptive/)).toBeVisible()
  const past = await (await page.request.get('/api/v1/experiments/historical')).json()
  const future = await (await page.request.get('/api/v1/experiments/out-of-time')).json()
  expect([past.sample_size, future.sample_size]).toEqual([19, 3])
  expect(auditPosts).toBe(0)
  expect(errors).toEqual([])
  await record('J03', { passed: true, elapsed_seconds: (Date.now() - started) / 1000, console_errors: errors.length, audit_posts: auditPosts,
    historical: { sample_size: past.sample_size, metrics: past.metrics },
    out_of_time: { sample_size: future.sample_size, metrics: future.metrics, unscored_period: '2026 Q4' },
    frozen_protocol_verified_in_browser: true })
})
