import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import type { AuditProgress, InvestigationReport } from '../src/api/contracts'

const screenshots = process.env.CHRONOGUARD_DECISION_SCREENSHOTS
const output = process.env.CHRONOGUARD_DECISION_OUTPUT
const concise = process.env.CHRONOGUARD_DECISION_CONCISE === '1'
const recheck = process.env.CHRONOGUARD_DECISION_RECHECK === '1'
const time = '2026-12-08T15:00:00.000Z'
const runId = '28'.repeat(16)
const GDP = 'A191RL1Q225SBEA'
const prompt = 'Was U.S. real GDP growth (' + GDP + ') for 2024 Q1 available at forecast cutoff 2024-03-31? I was planning to use it. Use Full Feature Audit to check the first release and alternatives.'
const integrated = 'Run a Full Feature Audit of publication lag and data revision for U.S. real GDP growth (' + GDP + '), observation date 2024-01-01, at forecast cutoff 2024-03-31. I was planning to use it. Plan an XGBoost regression evaluation for next-quarter average U.S. ten-year Treasury yield using RMSE and MAE and recommend corrective actions.'

async function shot(page: Page, name: string, area?: string) {
  if (!screenshots) return
  await mkdir(screenshots, { recursive: true })
  await page.evaluate(() => { window.scrollTo(0, 0); return document.fonts.ready })
  const path = join(screenshots, name + '.png')
  if (area) await page.locator(area).screenshot({ path, animations: 'disabled' })
  else await page.screenshot({ path, fullPage: true, animations: 'disabled' })
}

test('renders the integrity diagram on desktop and mobile and opens conversation from the hero', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Build more reliable time-series models.' })).toBeVisible()
  await expect(page.getByText('The Information Integrity Gap')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'What ChronoGuard does' })).toBeVisible()
  await expect(page.getByRole('heading', { name: /Research evidence|Research workspaces/i })).toHaveCount(0)
  await shot(page, '01-overview-desktop')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/')
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1)
  if (screenshots) {
    await page.evaluate(() => document.fonts.ready)
    await page.screenshot({ path: join(screenshots, '02-overview-mobile.png'), animations: 'disabled' })
    await shot(page, '02b-mobile-integrity-diagram', '.integrity-diagram')
  }
  await page.setViewportSize({ width: 1440, height: 1000 })
  await page.getByRole('link', { name: 'Start an Investigation' }).click()
  await expect(page.getByRole('heading', { name: 'What would you like to investigate?' })).toBeVisible()
  await shot(page, '03-conversation')
})

function fixtureReport(overrides: Partial<InvestigationReport>): InvestigationReport {
  return { run_id: runId, status: 'completed', configuration: { dimensions: ['availability'], validation_status: 'verified',
    feature_inputs: [{ series_id: GDP, observation_start: '2024-01-01' }] }, limitations: [], clarification: [], historical_results: [],
    model_impact: [], features: [], evidence_ids: [], evidence_registry: {}, execution: { agent_executions: [] }, ...overrides }
}

async function replay(page: Page, report: InvestigationReport | null, events: AuditProgress[], status: string, retry?: (payload: unknown) => void) {
  await page.addInitScript(id => sessionStorage.setItem('chronoguard.conversation-run', id), runId)
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/session')) return route.fulfill({ json: { status: 'ready' } })
    if (path.endsWith('/conversation')) {
      retry?.(route.request().postDataJSON())
      return route.fulfill({ status: 202, json: { run_id: '29'.repeat(16), status: 'accepted', report_available: false,
        accepted_at: time, started_at: null, finished_at: null, error: null } })
    }
    if (path.endsWith('/events')) return route.fulfill({ contentType: 'text/event-stream',
      body: events.map((event, index) => 'id: ' + (index + 1) + '\ndata: ' + JSON.stringify(event) + '\n\n').join('') })
    if (path.endsWith('/report')) return route.fulfill({ json: report })
    return route.fulfill({ json: { run_id: path.split('/').at(-1), status, report_available: !!report,
      accepted_at: time, started_at: time, finished_at: time, error: report ? null : 'The investigation could not return a report.' } })
  })
  await page.goto('/audit')
}

test('replays a bounded HTTP 504 failure, preserves diagnostics and retries only on user action', async ({ page }) => {
  const retryRequests: unknown[] = []
  const report = fixtureReport({ status: 'execution_failed', forecast_cutoff: '2024-03-31', execution_issue: 'provider_timeout',
    features: [{ historical_availability: 'not_assessed' }], limitations: ['Vertex AI HTTP 504 DEADLINE_EXCEEDED.'],
    conversation: { configuration: { dimensions: ['availability'], forecast_cutoff: '2024-03-31', features: [{ series_id: GDP }] },
      defaults: [], turn: 1, question: null, can_continue: false, series_options: [], validation_message: null } })
  await replay(page, report, [
    { event: 'scope_validated', at: time, dimensions: ['availability'] },
    { event: 'specialists_dispatched', at: time, roles: ['availability'] },
    { event: 'specialist_started', at: time, role: 'availability' },
    { event: 'provider_retry', at: time, role: 'availability' },
    { event: 'specialist_finished', at: time, role: 'availability', status: 'model_error' },
    { event: 'report_available', at: time, status: 'failed' },
  ], 'failed', body => retryRequests.push(body))
  await expect(page.getByRole('heading', { name: 'Investigation could not be completed' })).toBeVisible()
  await expect(page.getByText('The AI provider did not respond', { exact: false })).toBeVisible()
  await expect(page.getByText('Not verified', { exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Publication Lag Analysis' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Download report JSON' })).toBeVisible()
  await page.getByText('Observed execution', { exact: true }).click()
  await page.getByText('Execution Details', { exact: true }).click()
  await expect(page.getByText(/bounded retry is in progress/).last()).toBeVisible()
  await shot(page, '10-timeout-recovery-replay')
  expect(retryRequests).toHaveLength(0)
  await page.getByRole('button', { name: 'Retry Investigation' }).click()
  await expect.poll(() => retryRequests.length).toBe(1)
  expect(retryRequests[0]).toMatchObject({ retry: true, previous_run_id: runId })
})

test('replays historical coverage and standalone model evaluation without FRED routing', async ({ page }) => {
  const report = fixtureReport({ schedule: [{ identity: 'fixture' }],
    historical_results: [{ role: 'availability', summaries: { [GDP]: { series_id: GDP, statistics: {
      requested: 5, assessed: 3, available: 2, not_yet_available: 1, explicit_missing: 0,
      unknown_or_archive_unavailable: 1, unexamined: 1, historical_availability_rate: 2 / 3, evidence_coverage_rate: 0.6,
      lag_median_days: 25, lag_min_days: 24, lag_max_days: 26, lag_p95_days: 25.9,
    } } }, rows: [{ schedule: { series_id: GDP, observation_date: '2024-01-01', forecast_cutoff: '2024-03-31' },
      availability: 'not_yet_available', first_recorded_release: '2024-04-25', publication_lag_days: 25, risk: { status: 'POTENTIAL_RISK' } }] }] })
  await replay(page, report, [{ event: 'report_available', at: time, status: 'completed' }], 'completed')
  await expect(page.getByRole('meter')).toHaveAttribute('value', '3')
  await expect(page.getByRole('table', { name: 'Historical publication results by cutoff' })).toBeVisible()
  await shot(page, '09-historical-schedule-replay', '#report-availability')
  await page.unroute('**/api/v1/**')
  const modelReport = fixtureReport({ configuration: { dimensions: ['model_impact'], validation_status: 'verified' },
    model_evaluation: { status: 'metrics_computed', sample_size: 3, metrics: [{ metric_id: 'rmse', value: 1, units: 'percentage points', sample_size: 3 }] } })
  await replay(page, modelReport, [
    { event: 'scope_validated', at: time, dimensions: ['model_impact'] },
    { event: 'specialists_dispatched', at: time, roles: ['model_impact'] },
    { event: 'specialist_started', at: time, role: 'model_impact' },
    { event: 'specialist_finished', at: time, role: 'model_impact', status: 'completed' },
    { event: 'report_available', at: time },
  ], 'completed')
  await expect(page.getByRole('table', { name: 'Evaluation metrics' })).toBeVisible()
  await page.getByText('Observed execution', { exact: true }).click()
  const flow = page.getByRole('group', { name: 'Observed agent routing' })
  await expect(flow).toContainText('Agent C')
  await expect(flow).not.toContainText('Agent A')
})

test('replays observed parallel routing and the integrated recommendation layout', async ({ page }) => {
  const events: AuditProgress[] = [
    { event: 'run_started', at: time },
    { event: 'scope_validated', at: time, dimensions: ['availability', 'revision', 'model_impact'] },
    { event: 'specialists_dispatched', at: time, roles: ['availability', 'revision'], parallel_requested: true },
    { event: 'specialist_started', at: time, role: 'availability', invocation_id: 'fixture-a' },
    { event: 'specialist_started', at: time, role: 'revision', invocation_id: 'fixture-b' },
    { event: 'tool_started', at: time, role: 'availability', tool: 'inspect_availability' },
  ]
  await replay(page, null, events, 'running')
  const scope = page.getByRole('group', { name: 'Observed agent routing' })
  await expect(scope.getByText('Parallel dispatch', { exact: true })).toBeVisible()
  await expect(scope.getByText('Running', { exact: true })).toHaveCount(3)
  await expect(scope.getByText('Pending', { exact: true })).toBeVisible()
  await shot(page, '05-parallel-ab-replay')
  await page.unroute('**/api/v1/**')
  const report = fixtureReport({
    configuration: { dimensions: ['availability', 'revision', 'model_impact'], validation_status: 'verified',
      feature_inputs: [{ series_id: GDP, observation_start: '2024-01-01' }] },
    forecast_cutoff: '2024-03-31',
    features: [{ historical_availability: 'not_fully_available', feature_eligibility: 'not_eligible_for_examined_dates',
      actual_leakage_status: 'POTENTIAL_RISK' }],
    evidence_ids: ['fixture-1'], evidence_registry: { 'fixture-1': { feature_index: 0, series_id: GDP,
      query_mode: 'earlier_eligibility_check', observation_dates: ['2023-10-01'], observed_values: ['3.4'],
      realtime_intervals: [['2024-03-31', '2024-03-31']], source: '/fred/series/observations', forecast_cutoff: '2024-03-31' } },
    model_evaluation: { status: 'evaluation_planned', evaluation_mode: 'evaluation_plan', metrics: [],
      metric_requirements: [{ metric_id: 'rmse', required_inputs: ['y_true', 'y_pred'], missing_inputs: ['y_true', 'y_pred'] }] },
    remediation: { scope: 'recommendation_only', recommendations: [
      { validation_status: 'verified_data_correction', title: 'Use an eligible earlier observation', category: 'observation_period_correction',
        recommendation_description: 'The archived value was available at the original cutoff.',
        proposed_action: { series_id: GDP, observation_dates: ['2023-10-01'], values: ['3.4'],
          units: 'Percent change from preceding period', as_of: '2024-03-31' },
        affected_features: [GDP], rationale: 'Correct the historical information constraint.',
        validation_method: 'Verify the source vintage and cutoff.', supporting_evidence_ids: ['fixture-1'] },
      { validation_status: 'candidate_model_improvement', title: 'Compare point-in-time feature sets',
        recommendation_description: 'Compare the candidate model using chronological folds.',
        validation_method: 'Evaluate the candidate on matched chronological folds.', supporting_evidence_ids: ['fixture-1'] },
    ] },
  })
  await replay(page, report, [...events, { event: 'lead_review', at: time, roles: ['availability', 'revision'] },
    { event: 'specialists_dispatched', at: time, roles: ['model_impact'] }, { event: 'report_available', at: time }], 'completed')
  const actions = page.locator('#report-remediation')
  await expect(actions.getByRole('heading', { name: 'Verified data correction' })).toBeVisible()
  await expect(actions.getByRole('heading', { name: 'Candidate model improvement' })).toBeVisible()
  await expect(actions.getByText('Current Input', { exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Proposed Model Evaluation Plan' })).toBeVisible()
  await shot(page, '07-integrated-report-replay')
  await shot(page, '08-recommended-actions-replay', '#report-remediation')
  await actions.getByRole('link', { name: 'fixture-1', exact: true }).first().click()
  await expect(page.locator('#evidence-fixture-1')).toHaveAttribute('open', '')
  await expect(page.getByRole('button', { name: 'Download feature CSV' })).toBeVisible()
})

test.describe('bounded live decision journeys', () => {
  test.describe.configure({ mode: 'default', timeout: 170_000 })
  test.beforeEach(() => test.skip(process.env.CHRONOGUARD_DECISION_LIVE !== '1', 'Live providers are opt-in.'))
  const alternative = 'Audit publication availability and revision for A191RL1Q225SBEA observation date 2024-01-01 at forecast cutoff 2024-03-31. Full Feature Audit, proposed use. Plan an XGBoost regression evaluation for next-quarter Treasury yield. Primary RMSE, secondary MAE. Recommend remediation.'
  for (const journey of [{ id: 'feature', message: prompt }, { id: 'integrated', message: concise ? alternative : integrated }]) {
    test('observes the real ' + journey.id + ' investigation', async ({ page }) => {
      const errors: string[] = []
      page.on('pageerror', error => errors.push(error.name))
      page.on('console', message => { if (message.type() === 'error') errors.push('console error') })
      let posts = 0
      page.on('request', request => { if (request.method() === 'POST' && request.url().endsWith('/audits/conversation')) posts++ })
      await page.goto('/audit')
      await page.getByRole('textbox', { name: 'Research question' }).fill(journey.message)
      const pending = page.waitForResponse(response => /\/api\/v1\/audits\/[^/]+\/report$/.test(response.url()) && response.status() === 200,
        { timeout: 147_000 })
      const started = Date.now()
      await page.getByRole('button', { name: 'Start an Investigation', exact: true }).click()
      const observed = page.getByRole('group', { name: 'Observed agent routing' })
      const parallel = journey.id === 'integrated'
      const captureExecution = (parallel ? observed.getByText('Parallel dispatch', { exact: true }) : observed.getByText('Agent A', { exact: true }))
        .waitFor({ timeout: 115_000 }).then(async () => {
          const active = await page.getByRole('heading', { name: 'Investigation in progress' }).isVisible()
          if (active) await shot(page, parallel ? '05-live-parallel-ab' : '04-live-execution')
          return active
        }).catch(() => false)
      const report: InvestigationReport = await (await pending).json()
      const elapsed = (Date.now() - started) / 1000
      let passed = false
      try {
        expect(report.status).toBe('completed')
        expect(report.forecast_cutoff).toBe('2024-03-31')
        expect(report.conversation?.question).toBeNull()
        await expect(page.getByRole('heading', { name: 'Model Reliability Report' })).toBeVisible()
        await expect(page.getByRole('heading', { name: 'Key Findings' })).toBeVisible()
        await expect(page.getByRole('heading', { name: 'Recommended Next Actions' })).toBeVisible()
        if (parallel) {
          expect(report.execution.routing).toEqual(expect.arrayContaining([expect.objectContaining({ roles: ['availability', 'revision'], parallel_requested: true })]))
          expect(report.model_evaluation).toMatchObject({ status: 'evaluation_planned', metrics: [] })
          expect(report.remediation).toMatchObject({ recommendations: expect.arrayContaining([
            expect.objectContaining({ validation_status: 'verified_data_correction' }),
            expect.objectContaining({ validation_status: 'candidate_model_improvement' }),
          ]) })
          await shot(page, '07-live-integrated-report')
          await shot(page, '08-live-recommended-actions', '#report-remediation')
        } else {
          await expect(page.getByText('2024-04-25', { exact: true }).first()).toBeVisible()
          await shot(page, '06-live-feature-report')
        }
        await expect(page.getByRole('button', { name: 'Download report JSON' })).toBeVisible()
        expect(posts).toBe(1)
        expect(errors).toEqual([])
        passed = true
      } finally {
        const executionCaptured = await Promise.race([captureExecution, new Promise<boolean>(resolve => setTimeout(() => resolve(false), 900))])
        if (output) {
          await mkdir(output, { recursive: true })
          await writeFile(join(output, journey.id + (concise ? recheck ? '-concise-recheck' : '-concise' : recheck ? '-recheck' : '') + '.json'), JSON.stringify({
            source: 'Local Chrome with real FRED and Vertex', scenario: concise ? 'Concise explicit integrated scope' : 'Standard scope', passed, posts, execution_captured: executionCaptured,
            report_status: report.status, question: report.conversation?.question?.field ?? null,
            execution_issue: report.execution_issue ?? null, validation_message: report.conversation?.validation_message ?? null, browser_seconds: elapsed,
            fred_requests: report.execution.fred_http_requests, model_calls: report.execution.model_calls_recorded,
            tokens: report.execution.token_usage_by_agent, routing: report.execution.routing,
            recommendations: (report.remediation as { recommendations?: { validation_status: string }[] } | undefined)
              ?.recommendations?.map(item => item.validation_status) ?? [],
          }, null, 2) + '\n', { flag: 'wx' })
        }
      }
    })
  }
})
