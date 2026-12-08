import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { createHash } from 'node:crypto'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import { chooseIndicator, selectObservation } from './auditInputs'
import type { Download, Page } from '@playwright/test'

const output = process.env.CHRONOGUARD_STAGE44_OUTPUT
const screenshots = process.env.CHRONOGUARD_SCREENSHOTS
const phase = process.env.CHRONOGUARD_STAGE44_PHASE === 'recheck' ? 'recheck' : 'initial'
test.describe.configure({ mode: 'default', timeout: 155_000 })
test.beforeEach(() => test.skip(process.env.CHRONOGUARD_STAGE44_LIVE !== '1', 'Live FRED and Vertex calls are opt-in.'))
test.afterEach(async ({ page }, info) => {
  if (info.status !== 'failed' || !output) return
  await record(info.title.slice(0, 3), { passed: false, status: 'assertion_failed', route: new URL(page.url()).pathname, duration_seconds: info.duration / 1000 })
})

const go = (page: Page, stage: string) => page.getByRole('navigation', { name: 'Configuration stages' }).getByRole('button', { name: stage, exact: true }).click()
const date = (page: Page, name: string, value: string) => page.getByRole('textbox', { name, exact: true }).fill(value)
const fillMetric = (page: Page, key: string) => page.getByLabel('Primary metric').selectOption(key)
const headline = (page: Page) => page.getByTestId('live-report')
const csvFixture = (body: string, name: string) => ({ name, mimeType: 'text/csv', buffer: Buffer.from(body) })
const getText = async (file: Download) => {
  const path = await file.path()
  if (!path) throw new Error('Expected a local download.')
  return readFile(path, 'utf8')
}

async function record(id: string, details: Record<string, unknown>) {
  if (!output) return
  await mkdir(output, { recursive: true })
  const protocol = await readFile('../evals/STAGE_4_3_4_4_ACCEPTANCE.md')
  await writeFile(join(output, `${id.toLowerCase()}_${phase}.json`), JSON.stringify({
    id, phase, source: 'Chrome against the local service and frozen artifacts',
    ...(phase === 'recheck' ? { reason: id === 'P01' ? 'Verify historical report table containment after visual correction.' :
      'Verify the saved lambda and risk alpha column mapping after presentation correction.' } : {}),
    acceptance_protocol_sha256: createHash('sha256').update(protocol).digest('hex'),
    recorded_at: new Date().toISOString(), ...details,
  }, null, 2) + '\n')
}

async function shot(page: Page, name: string) {
  if (!screenshots) return
  await mkdir(screenshots, { recursive: true })
  await page.evaluate(() => { window.scrollTo(0, 0); return document.fonts.ready })
  await page.screenshot({ path: join(screenshots, name + '.png'), fullPage: true, animations: 'disabled' })
}

async function workflow(page: Page, verifyPayload: (value: Record<string, unknown>) => void, screenshot?: string) {
  const started = Date.now()
  let requests = 0
  const errors: string[] = []
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().endsWith('/api/v1/audits')) requests += 1
  })
  page.on('pageerror', failure => errors.push(failure.message))
  await go(page, 'Review & Run')
  const sent = page.waitForRequest(request => request.method() === 'POST' && request.url().endsWith('/api/v1/audits'))
  const reportResponse = page.waitForResponse(response => /\/audits\/[^/]+\/report$/.test(response.url()), { timeout: 137_000 })
  await page.getByRole('button', { name: 'Run Investigation', exact: true }).click()
  verifyPayload((await sent).postDataJSON())
  await page.locator('.execution-details > summary').click()
  const events = page.getByRole('list', { name: 'Observed backend events' })
  await expect(events.getByText('tool started', { exact: true }).first()).toBeVisible({ timeout: 110_000 })
  if (screenshot) await shot(page, screenshot)
  const response = await reportResponse
  expect(response.status()).toBe(200)
  const report = await response.json()
  await expect(headline(page)).toBeVisible()
  await expect(events.getByText('report available', { exact: true })).toBeVisible()
  expect(requests).toBe(1)
  expect(errors).toEqual([])
  return { report, seconds: (Date.now() - started) / 1000 }
}

function measurements(report: Record<string, unknown>) {
  const info = report.execution as Record<string, unknown>
  return { status: report.status, evidence_count: (report.evidence_ids as unknown[]).length,
    execution: Object.fromEntries(['duration_seconds', 'model_calls_recorded', 'fred_http_requests', 'token_usage_by_agent']
      .map(key => [key, info[key]])),
    roles: (info.agent_executions as { role: string; status: string }[]).map(({ role, status }) => ({ role, status })),
  }
}

test('P01 real historical schedule report and auditable evidence exports', async ({ page }) => {
  await page.goto('/audit?mode=feature')
  await expect(page.getByText('API connected', { exact: true })).toBeVisible()
  await page.getByRole('radio', { name: 'Historical schedule' }).check()
  await page.getByLabel('Schedule frequency').selectOption('monthly')
  await date(page, 'Start period', '2024-01-01')
  await date(page, 'End period', '2024-03-01')
  await page.getByLabel('Cutoff offset (days)').fill('15')
  await chooseIndicator(page, 'UNRATE')
  await page.getByLabel('How are you using this feature?').selectOption('proposed')
  const { report, seconds } = await workflow(page, payload => {
    expect(payload.dimensions).toEqual(['availability', 'revision'])
    expect(payload.schedule).toMatchObject({ start_period: '2024-01-01', end_period: '2024-03-01', frequency: 'monthly', offset_days: 15 })
    expect(payload.features).toMatchObject([{ series_id: 'UNRATE' }])
  }, 'p01-real-execution')
  expect(report.status).toBe('completed')
  expect(report.schedule).toHaveLength(3)
  await expect(page.getByRole('table', { name: 'Historical publication results by cutoff' }).getByRole('row', { name: /2024-01-01/ })).toBeVisible()
  await expect(page.getByRole('table', { name: 'Historical revision results by cutoff' })).toBeVisible()
  const evidence = page.getByRole('table', { name: 'Historical publication results by cutoff' }).getByRole('link').first()
  const href = await evidence.getAttribute('href')
  await evidence.click()
  await expect(page.locator(href!)).toHaveAttribute('open', '')
  const featureDownload = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Download feature CSV' }).click()
  const featureCsv = await getText(await featureDownload)
  expect(featureCsv).toContain('UNRATE')
  expect(featureCsv).toContain('forecast_cutoff')
  expect(featureCsv).toContain('2024-01-01')
  const jsonDownload = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Download report JSON' }).click()
  const downloaded = JSON.parse(await getText(await jsonDownload))
  expect(downloaded.evidence_ids).toEqual(report.evidence_ids)
  await shot(page, 'p01-historical-schedule-report')
  await record('P01', { passed: true, elapsed_seconds: seconds, assessed_cutoffs: report.schedule.length, exports: ['report_json', 'feature_csv'], ...measurements(report) })
})

test('P02 one integrated request and one unified A B C report', async ({ page }) => {
  await page.goto('/audit?mode=full')
  await expect(page.getByText('API connected', { exact: true })).toBeVisible()
  await date(page, 'Forecast cutoff', '2024-06-30')
  await page.getByRole('radio', { name: /^Full Feature Audit/ }).check()
  await chooseIndicator(page, 'A191RL1Q225SBEA')
  await selectObservation(page, 'A191RL1Q225SBEA', '2024-04-01', 'Quarter')
  await page.getByLabel('How are you using this feature?').selectOption('proposed')
  await shot(page, 'p02-full-audit-configuration')
  await go(page, 'Model & Evaluation')
  await fillMetric(page, 'rmse')
  await page.getByRole('checkbox', { name: 'Include remediation recommendations' }).check()
  const { report, seconds } = await workflow(page, body => {
    expect(body.dimensions).toEqual(['availability', 'revision', 'model_impact'])
    expect(body.evaluation_mode).toBe('evaluation_plan')
    expect(body.remediation).toMatchObject({ include_remediation_recommendations: true })
  }, 'p02-real-execution')
  expect(report.execution.agent_executions).toEqual(expect.arrayContaining(
    ['availability', 'revision', 'model_impact'].map(role => expect.objectContaining({ role }))))
  expect(report.model_evaluation.status).toBe('evaluation_planned')
  expect(report.model_evaluation.metrics).toHaveLength(0)
  expect(report.remediation.recommendations.length).toBeGreaterThan(0)
  await expect(page.getByRole('heading', { name: 'Recommended Next Actions' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Proposed Model Evaluation Plan' })).toBeVisible()
  await shot(page, 'p02-unified-report')
  await record('P02', { passed: true, elapsed_seconds: seconds, evaluation_status: report.model_evaluation.status,
    computed_metrics: report.model_evaluation.metrics.length, recommendations: report.remediation.recommendations.length,
    parallel_dispatch: report.execution.routing.some((row: { parallel_requested?: boolean }) => row.parallel_requested), ...measurements(report) })
})

test('P03 mapped regression CSV computes actual fixture metrics', async ({ page }) => {
  await page.goto('/audit?mode=evaluation')
  await page.getByRole('button', { name: /Evaluate existing predictions/ }).click()
  await fillMetric(page, 'mse')
  await page.getByLabel('Secondary metrics').fill('rmse')
  await page.getByLabel('Upload prediction CSV 1').setInputFiles(csvFixture('id,outcome,forecast\nr1,1,1\nr2,2,3\nr3,3,2\n', 'regression-fixture.csv'))
  await page.getByLabel('Actual outcome').selectOption('outcome')
  await page.getByLabel('Predicted value').selectOption('forecast')
  await expect(page.getByText('Column mappings pass local validation.')).toBeVisible()
  await shot(page, 'p03-csv-column-mapping')
  const { report, seconds } = await workflow(page, body => {
    expect(body.dimensions).toEqual(['model_impact'])
    expect(body.features).toEqual([])
    expect(body.prediction_outputs).toMatchObject([{ evaluation_ids: ['r1', 'r2', 'r3'], y_true: [1, 2, 3], y_pred: [1, 3, 2] }])
  })
  const evaluation = report.model_evaluation
  expect(evaluation.status).toBe('metrics_computed')
  const metrics = Object.fromEntries(evaluation.metrics.map((row: { metric_id: string; value: number }) => [row.metric_id, row.value]))
  expect(evaluation.sample_size).toBe(3)
  expect(metrics.mse).toBeCloseTo(2 / 3, 12)
  expect(metrics.rmse).toBeCloseTo(Math.sqrt(2 / 3), 12)
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Download metric CSV' }).click()
  expect(await getText(await download)).toContain('mse')
  await shot(page, 'p03-provided-prediction-results')
  await record('P03', { passed: true, elapsed_seconds: seconds, sample_size: 3, metrics, fixture: 'Deterministic regression inputs',
    ...measurements(report) })
})

test('P04 matched prediction comparison preserves sample and provenance limits', async ({ page }) => {
  await page.goto('/audit?mode=evaluation')
  await page.getByRole('button', { name: /Compare model outputs/ }).click()
  await page.getByLabel('Prediction target').fill('Fixture outcome')
  await page.getByLabel('Target units').fill('Fixture units')
  await fillMetric(page, 'rmse')
  await page.getByLabel('Upload prediction CSV 1').setInputFiles(csvFixture('id,actual,prediction\na,1,1\nb,2,2\nc,3,3\n', 'naive-fixture.csv'))
  await page.getByLabel('Upload prediction CSV 2').setInputFiles(csvFixture('id,actual,prediction\nc,3,4\na,1,2\nb,2,3\n', 'pit-fixture.csv'))
  await page.getByLabel('Dataset 2 temporal variant').selectOption('point_in_time')
  const { report, seconds } = await workflow(page, body => {
    expect(body.prediction_outputs).toMatchObject([{ variant: 'naive' }, { variant: 'point_in_time' }])
    expect(body.features).toEqual([])
  })
  const evaluation = report.model_evaluation
  expect(evaluation.status).toBe('model_outputs_compared')
  expect(evaluation.sample_size).toBe(3)
  expect(evaluation.comparison_kind).toBe('descriptive')
  expect(evaluation.applicable_risk_ids).toEqual([])
  const row = evaluation.comparisons.find((value: { metric_id: string }) => value.metric_id === 'rmse')
  expect(row.signed_difference).toBe(-1)
  await expect(page.getByRole('table', { name: 'Matched prediction comparisons' })).toBeVisible()
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Download comparison CSV' }).click()
  expect(await getText(await download)).toContain('descriptive')
  await shot(page, 'p04-matched-prediction-comparison')
  await record('P04', { passed: true, elapsed_seconds: seconds, sample_size: 3, kind: evaluation.comparison_kind,
    rmse_signed_difference: row.signed_difference, risk_ids: evaluation.applicable_risk_ids, ...measurements(report) })
})

test('P05 frozen feature diagnostics remediation and adverse out-of-time evidence', async ({ page }) => {
  const start = Date.now()
  await page.goto('/experiments')
  await expect(page.getByText('9.60% lower RMSE')).toBeVisible()
  await expect(page.getByRole('cell', { name: '1.055837' })).toBeVisible()
  await page.getByRole('tab', { name: 'Feature Diagnostics' }).click()
  for (const name of ['Feature revision exposure at fitting cutoff', 'Saved A/B/C observation and vintage lineage', 'Fixed feature ablation', 'Saved coefficient diagnostics']) {
    await expect(page.getByRole('table', { name, exact: true })).toBeVisible()
  }
  await shot(page, 'p05-feature-diagnostics')
  await page.getByRole('tab', { name: 'Remediation Analysis' }).click()
  await expect(page.getByRole('table', { name: 'Selected Model D hyperparameters' }).locator('tbody tr')).toHaveCount(19)
  const winners = page.getByRole('table', { name: 'Inner-validation winners by family' })
  await expect(winners.locator('tbody tr')).toHaveCount(3)
  await page.getByLabel('Inspect inner-validation origin').selectOption('2021-03-31')
  const ridge = winners.getByRole('row', { name: /D2 · Standard Ridge/ }).getByRole('cell')
  await expect(ridge.nth(1)).toHaveText('1')
  await expect(ridge.nth(2)).toHaveText('0')
  await shot(page, 'p05-remediation-analysis')
  await page.getByRole('tab', { name: 'Out-of-time Validation' }).click()
  await expect(page.getByText('0.41% higher RMSE')).toBeVisible()
  await expect(page.getByRole('cell', { name: '0.945647' })).toBeVisible()
  await expect(page.getByRole('row', { name: /2026 Q4.*incomplete/ })).toBeVisible()
  await shot(page, 'p05-2026-out-of-time')
  const past = await (await page.request.get('/api/v1/experiments/historical')).json()
  const future = await (await page.request.get('/api/v1/experiments/out-of-time')).json()
  expect([past.sample_size, future.sample_size]).toEqual([19, 3])
  expect(future.metrics.C_point_in_time_ols.rmse).toBeCloseTo(.941767, 6)
  expect(future.metrics.D_selected.rmse).toBeCloseTo(.945647, 6)
  await record('P05', { passed: true, elapsed_seconds: (Date.now() - start) / 1000, sample_sizes: [past.sample_size, future.sample_size],
    rmse: { historical_c: past.metrics.C_point_in_time_ols.rmse, historical_d: past.metrics.D_selected.rmse,
      out_of_time_c: future.metrics.C_point_in_time_ols.rmse, out_of_time_d: future.metrics.D_selected.rmse } })
})

test('P06 invalid CSV and incompatible metric are rejected before execution', async ({ page }) => {
  const started = Date.now()
  await page.goto('/audit?mode=evaluation')
  await page.getByRole('button', { name: /Evaluate existing predictions/ }).click()
  await fillMetric(page, 'rmse')
  await page.getByLabel('Upload prediction CSV 1').setInputFiles(csvFixture('id,actual,prediction\na,1,1\na,2,2\n', 'invalid-identity-fixture.csv'))
  await expect(page.getByText(/duplicates an earlier evaluation identity/)).toBeVisible()
  await go(page, 'Review & Run')
  await expect(page.getByRole('button', { name: 'Run Investigation', exact: true })).toBeDisabled()
  await go(page, 'Model & Evaluation')
  await page.getByLabel('Replace CSV 1').setInputFiles(csvFixture('id,actual,prediction\na,1,1\nb,2,2\n', 'recovered-fixture.csv'))
  await expect(page.getByText('Column mappings pass local validation.')).toBeVisible()
  await page.request.post('/api/v1/session')
  const rejected = await page.request.post('/api/v1/audits', {
    headers: { 'Idempotency-Key': 'stage44-invalid-fixture' },
    data: { dimensions: ['model_impact'], evaluation_mode: 'evaluation_plan', model_specification: { prediction_task: 'regression' },
      evaluation_configuration: { primary_metric: 'roc_auc' } },
  })
  const failure = await rejected.json()
  expect(rejected.status()).toBe(422)
  expect(failure.error.fields[0].field).toBe('evaluation_configuration')
  expect(failure.run_id).toBeUndefined()
  await record('P06', { passed: true, elapsed_seconds: (Date.now() - started) / 1000, validation_status: 422,
    error_field: failure.error.fields[0].field, run_accepted: false, recovered_csv: true })
})
