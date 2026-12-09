import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'

const metric = {
  metric_id: 'rmse', display_name: 'RMSE', supported_target_types: ['continuous'], applicable_prediction_tasks: ['regression'],
  required_inputs: ['y_true', 'y_pred'], required_parameters: [], optional_parameters: [],
  optimization_direction: 'minimize', implementation_status: 'computable', limitations: 'Test fixture.',
}
const time = '2026-12-07T20:00:00.000Z'
const runId = '44'.repeat(16)
const run = { run_id: runId, status: 'partial', report_available: true, error: null, accepted_at: time, started_at: time, finished_at: time }

test('renders an authoritative partial result, replays events, and opens focused evidence on mobile', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const runPath = `/api/v1/audits/${runId}`
  await page.addInitScript(id => sessionStorage.setItem('chronoguard.active-run', id), runId)
  let submits = 0
  const events = ['run_started', 'specialist_started', 'specialist_finished', 'report_available'].map((event, index) => ({
    event, at: time, ...(index === 1 || index === 2 ? { role: 'availability', status: 'insufficient_evidence' } : {}),
  }))

  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname
    if (route.request().method() === 'POST') submits += 1
    if (path === runPath + '/events') return route.fulfill({ contentType: 'text/event-stream',
      body: events.map((event, index) => `id: ${index + 1}\ndata: ${JSON.stringify(event)}\n\n`).join('') })
    if (path === runPath) return route.fulfill({ json: run })
    if (path === runPath + '/report') return route.fulfill({ json: {
      run_id: runId, status: 'partially_completed', configuration: { dimensions: ['availability', 'model_impact'],
        validation_status: 'verified', feature_inputs: [{ series_id: 'UNRATE' }] },
      limitations: ['The requested vintage was unavailable.'], clarification: [], forecast_cutoff: '2024-05-01', historical_results: [],
      model_impact: [], features: [{ feature_index: 0, historical_availability: 'unknown', feature_eligibility: 'unknown',
        usage_status_by_dimension: { availability: 'INSUFFICIENT_EVIDENCE' }, actual_leakage_status: 'INSUFFICIENT_EVIDENCE',
        availability_findings: [{ category: 'archive_unavailable', explanation: 'The archive returned no value.', evidence_ids: ['E01'] }] }],
      evidence_ids: ['E01'], evidence_registry: { E01: { evidence_id: 'E01', feature_index: 0, series_id: 'UNRATE',
        query_mode: 'as_of', source: '/fred/series/observations', observation_dates: ['2024-04-01'], observed_values: [null],
        retrieved_at: time, forecast_cutoff: '2024-05-01', details: { status: 'archive_unavailable' } } },
      model_evaluation: { status: 'metrics_undefined', evaluation_mode: 'provided_predictions',
        metrics: [{ metric_id: 'r_squared', value: null, status: 'undefined', reason: 'Constant outcomes.' }], sample_size: 3 },
      execution: { agent_executions: [] },
    } })
    return route.fulfill({ json: { status: 'operational' } })
  })

  await page.goto('/audit?mode=full&stage=review')
  await expect(page.getByRole('status').getByText('Investigation partial')).toBeVisible()
  await page.locator('.execution-details > summary').click()
  await expect(page.getByRole('list', { name: 'Observed backend events' }).getByText('report available', { exact: true })).toBeVisible()
  await page.locator('#report-technical > summary').click()
  await expect(page.locator('#report-limitations').getByText('The requested vintage was unavailable.')).toBeVisible()
  await expect(page.getByRole('table', { name: 'Evaluation metrics' }).getByText('Constant outcomes.')).toBeVisible()
  await page.getByText('Feature risk overview', { exact: true }).click()
  await expect(page.getByRole('table', { name: 'Feature risk findings' }).getByText('Insufficient evidence')).toBeVisible()
  await page.getByRole('link', { name: 'E01', exact: true }).click()
  await expect(page.locator('#evidence-E01')).toHaveAttribute('open', '')
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1)
  expect(submits).toBe(0)
})

test('recovers an expired run without automatically submitting a new audit', async ({ page }) => {
  await page.addInitScript(id => sessionStorage.setItem('chronoguard.active-run', id), runId)
  let submits = 0
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname
    if (route.request().method() === 'POST') submits += 1
    return path.endsWith('/health') ? route.fulfill({ json: { status: 'operational' } }) : route.fulfill({ status: 404,
      json: { error: { code: 'run_not_found', message: 'This investigation is unavailable for the current session.', fields: [] } } })
  })
  await page.goto('/audit?mode=evaluation&stage=review')
  await expect(page.getByRole('heading', { name: 'This investigation has expired.' })).toBeVisible()
  await page.getByRole('button', { name: 'Start new investigation', exact: true }).click()
  await expect(page.getByRole('textbox', { name: 'Research question', exact: true })).toBeEmpty()
  expect(submits).toBe(0)
})

test.describe('CSV controls in a Chinese browser locale', () => {
  test.use({ locale: 'zh-CN', timezoneId: 'Asia/Shanghai' })
  test('supports the English picker and shows mapped values without executing an audit', async ({ page }) => {
    await page.route('**/api/v1/**', route => {
      const path = new URL(route.request().url()).pathname
      const answers: Record<string, unknown> = {
        '/api/v1/models/tasks': { tasks: [{ prediction_task: 'regression', target_types: ['continuous'], computable_target_types: ['continuous'] }] },
        '/api/v1/models/catalog': { models: [] },
        '/api/v1/metrics/applicable': { metrics: [metric] },
        '/api/v1/evaluation/validate': { recommended_metrics: ['rmse'], status: 'configuration_accepted', issues: [], metrics: [] },
      }
      return route.fulfill({ json: answers[path] ?? { status: 'operational' } })
    })
    await page.goto('/audit?mode=evaluation')
    await page.getByRole('button', { name: /Evaluate existing predictions/ }).click()
    await page.getByLabel('Primary metric').selectOption('rmse')
    const chooser = page.waitForEvent('filechooser')
    await page.getByRole('button', { name: 'Choose CSV file' }).click()
    await (await chooser).setFiles({ name: 'regression-fixture.csv', mimeType: 'text/csv',
      buffer: Buffer.from('id,actual,prediction\nr1,1,1\nr2,2,3\nr3,3,2\n') })
    await expect(page.getByRole('button', { name: 'Choose replacement file' })).toBeVisible()
    await expect(page.getByRole('table', { name: 'CSV preview 1' }).getByRole('row')).toHaveCount(4)
    await expect(page.getByText('Column mappings pass local validation.')).toBeVisible()
    const output = process.env.CHRONOGUARD_SCREENSHOTS
    if (output) {
      await mkdir(output, { recursive: true })
      await page.evaluate(() => { window.scrollTo(0, 0); return document.fonts.ready })
      await page.screenshot({ path: join(output, 'csv-mapping-english.png'), fullPage: true, animations: 'disabled' })
    }
  })
})
