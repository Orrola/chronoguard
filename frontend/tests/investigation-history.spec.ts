import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import type { AuditRun, InvestigationReport, RunStatus } from '../src/api/contracts'

const timestamp = '2026-12-09T15:00:00.000Z'
const runId = '01'.repeat(16)
const nextId = '02'.repeat(16)
const question = 'Was U.S. real GDP growth (A191RL1Q225SBEA) for 2024 Q1 available at the forecast cutoff of 2024-03-31? I was planning to use it.'
const prompt = (page: Page) => page.getByRole('textbox', { name: 'Research question', exact: true })
const mainAudit = (page: Page) => page.getByRole('link', { name: 'Model Risk Audit', exact: true })
const recent = (page: Page) => page.getByRole('link', { name: /Real GDP growth/ })
const start = (page: Page) => page.getByRole('button', { name: 'Start an Investigation', exact: true })

function fixtureReport(status: RunStatus, id: string): InvestigationReport {
  return { run_id: id, status: status === 'failed' ? 'execution_failed' : status,
    configuration: { dimensions: ['availability'], validation_status: 'verified', feature_inputs: [{ series_id: 'A191RL1Q225SBEA' }] },
    limitations: [], clarification: [], historical_results: [], model_impact: [], evidence_ids: ['E01'],
    features: [{ feature_index: 0, feature_eligibility: 'not_eligible_for_examined_dates' }],
    evidence_registry: { E01: { evidence_id: 'E01', series_id: 'A191RL1Q225SBEA', source: '/fred/series/observations',
      observation_dates: ['2024-01-01'], observed_values: [null], query_mode: 'as_of' } },
    execution: { agent_executions: [] },
    conversation: { configuration: { dimensions: ['availability'], features: [{ series_id: 'A191RL1Q225SBEA' }] },
      question: status === 'clarification_required' ? { field: 'forecast_cutoff', text: 'Which forecast cutoff should be used?' } : null,
      defaults: [], turn: 1, can_continue: status === 'clarification_required', series_options: [], validation_message: null },
  }
}

async function mock(page: Page, initial: RunStatus = 'completed') {
  let status = initial
  let denied = 0
  let reportAvailable = true
  let eventRequests = 0
  let fred = 0
  const posts: unknown[] = []
  const snapshot = (id: string, current: RunStatus, available = false): AuditRun => ({
    run_id: id, status: current, report_available: available, accepted_at: timestamp,
    started_at: timestamp, finished_at: available ? timestamp : null, error: null,
  })
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/session')) return route.fulfill({ json: { status: 'ready' } })
    if (path.endsWith('/conversation')) {
      posts.push(route.request().postDataJSON())
      return route.fulfill({ status: 202, json: snapshot(posts.length === 1 ? runId : nextId, 'accepted') })
    }
    if (path.includes('/indicators/')) fred++
    const id = path.includes(nextId) ? nextId : runId
    const observed = id === runId ? status : 'completed'
    if (path.endsWith('/events')) {
      eventRequests++
      const events = [
        { event: 'run_started', at: timestamp },
        ...(observed === 'clarification_required' ?
          [{ event: 'tool_completed', at: timestamp, role: 'lead', tool: 'resolve_research_scope', status: 'completed' }] :
          [{ event: 'specialists_dispatched', at: timestamp, roles: ['availability'] },
            { event: 'specialist_started', at: timestamp, role: 'availability' }]),
      ]
      if (observed !== 'running') events.push({ event: 'report_available', at: timestamp })
      return route.fulfill({ contentType: 'text/event-stream',
        body: events.map((event, index) => 'id: ' + (index + 1) + '\ndata: ' + JSON.stringify(event) + '\n\n').join('') })
    }
    if (path.endsWith('/report')) return route.fulfill({ json: fixtureReport(observed, id) })
    if (denied) return route.fulfill({ status: denied, json: { error: { code: 'fixture_unavailable', message: 'Run unavailable.' } } })
    return route.fulfill({ json: snapshot(id, observed, reportAvailable && observed !== 'running') })
  })
  return { posts, deny: (code: number) => { denied = code }, finish: () => { status = 'completed' },
    loseReport: () => { reportAvailable = false }, events: () => eventRequests, fred: () => fred }
}

async function submit(page: Page) {
  await page.goto('/audit')
  await expect(prompt(page)).toBeEmpty()
  await prompt(page).fill(question)
  await start(page).click()
}

test('new entry and returning from a completed audit keep history, split view, expansion and exports', async ({ page, browser }) => {
  const api = await mock(page)
  await page.goto('/')
  await mainAudit(page).click()
  await expect(prompt(page)).toBeEmpty()
  await expect(page.getByRole('link', { name: 'Configure Manually' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Configure prediction CSV' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Example investigations' })).toBeVisible()
  await prompt(page).fill(question)
  await expect(recent(page)).toContainText('Draft')
  await start(page).dblclick()
  await expect(page.getByRole('heading', { name: 'Investigation summary' })).toBeVisible()
  await expect(recent(page)).toContainText('Completed')
  const expand = page.getByRole('button', { name: 'Expand report' })
  await expect(expand).toBeVisible()
  await expand.click()
  await expect(page.getByRole('button', { name: 'Return to split view' })).toBeVisible()
  await page.getByRole('link', { name: 'Overview', exact: true }).click()
  await mainAudit(page).click()
  await expect(prompt(page)).toBeEmpty()
  await expect(expand).toHaveCount(0)
  await recent(page).click()
  await expect(expand).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Investigation summary' })).toBeVisible()
  await expect(page.getByText('Resolved configuration', { exact: true })).toBeVisible()
  for (const [name, extension] of [['Download report JSON', '.json'], ['Download feature CSV', '.csv']]) {
    const download = page.waitForEvent('download')
    await page.getByRole('button', { name }).click()
    expect((await download).suggestedFilename()).toContain(extension)
  }
  await page.getByRole('button', { name: 'New Investigation', exact: true }).click()
  await expect(prompt(page)).toBeEmpty()
  await expect(recent(page)).toContainText('Completed')
  await page.reload()
  await expect(prompt(page)).toBeEmpty()
  await recent(page).click()
  await expect(expand).toBeVisible()
  expect(api.posts).toHaveLength(1)
  expect(api.fred()).toBe(0)
  const saved = await page.evaluate(() => sessionStorage.getItem('chronoguard.recent-investigations'))
  expect(saved).toContain(runId)
  expect(saved).not.toContain(question)
  expect(saved).not.toContain('evidence_registry')
  expect(await page.evaluate(() => Object.keys(localStorage))).toHaveLength(0)

  const isolated = await browser.newContext()
  try {
    const visitor = await isolated.newPage()
    await visitor.goto(new URL('/audit', page.url()).toString())
    await expect(visitor.getByRole('navigation', { name: 'Primary navigation' }).getByText('No investigations in this tab.')).toBeVisible()
    await expect(recent(visitor)).toHaveCount(0)
  } finally {
    await isolated.close()
  }
})

test('opening the tab does not select an older failed run over a recently completed one', async ({ page }) => {
  const api = await mock(page)
  await page.addInitScript(({ currentId, olderId, time }) => {
    sessionStorage.setItem('chronoguard.recent-investigations', JSON.stringify([
      { id: 'current', kind: 'conversation', runId: currentId, title: 'Real GDP growth', status: 'completed', createdAt: time, reportAvailable: true },
      { id: 'older', kind: 'conversation', runId: olderId, title: 'Older audit', status: 'failed', createdAt: time, reportAvailable: false },
    ]))
  }, { currentId: runId, olderId: nextId, time: timestamp })
  await page.goto('/audit')
  await expect(prompt(page)).toBeEmpty()
  await expect(recent(page)).toContainText('Completed')
  await expect(page.getByRole('link', { name: /Older audit Failed/ })).toBeVisible()
  expect(api.events()).toBe(0)
  expect(api.posts).toHaveLength(0)
})

test('active execution reconnects and survives opening a clean workspace', async ({ page }) => {
  const api = await mock(page, 'running')
  await submit(page)
  await expect(recent(page)).toContainText('Running')
  await expect(page.getByRole('group', { name: 'Observed agent routing' })).toBeVisible()
  const before = api.events()
  await page.getByRole('link', { name: 'Overview', exact: true }).click()
  await mainAudit(page).click()
  await expect.poll(api.events).toBeGreaterThan(before)
  await expect(page.getByRole('group', { name: 'Observed agent routing' })).toBeVisible()
  await page.getByRole('button', { name: 'New Investigation', exact: true }).click()
  await expect(page.getByText('The current investigation will keep running.', { exact: false })).toBeVisible()
  await page.getByRole('button', { name: 'Start new investigation', exact: true }).click()
  await expect(prompt(page)).toBeEmpty()
  api.finish()
  await expect(recent(page)).toContainText('Completed', { timeout: 8000 })
  await recent(page).click()
  await expect(page.getByRole('button', { name: 'Expand report' })).toBeVisible()
  expect(api.posts).toHaveLength(1)
})

test('clarification and draft answers resume across navigation without another submission', async ({ page }) => {
  const api = await mock(page, 'clarification_required')
  await submit(page)
  const answer = page.getByRole('textbox', { name: 'Your answer' })
  const phases = page.getByRole('list', { name: 'Investigation phases' })
  await expect(phases.getByRole('listitem').filter({ hasText: 'Understand Request' })).toContainText('Completed')
  await expect(phases.getByRole('listitem').filter({ hasText: 'Validate Scope' })).toContainText('Awaiting clarification')
  for (const phase of ['Investigate Risks', 'Review Evidence', 'Generate Report']) {
    await expect(phases.getByRole('listitem').filter({ hasText: phase })).toContainText('Pending')
  }
  await expect(page.getByText('Final Report · Not yet available')).toBeVisible()
  await answer.fill('Use the cutoff 2024-05-01.')
  await page.getByRole('link', { name: 'Overview', exact: true }).click()
  await mainAudit(page).click()
  await expect(answer).toHaveValue('Use the cutoff 2024-05-01.')
  await expect(recent(page)).toContainText('Awaiting clarification')
  await page.getByRole('button', { name: 'New Investigation', exact: true }).click()
  await expect(page.getByText('You can return to answer its clarification.', { exact: false })).toBeVisible()
  await page.getByRole('button', { name: 'Start new investigation', exact: true }).click()
  await expect(prompt(page)).toBeEmpty()
  await recent(page).click()
  await expect(answer).toHaveValue('Use the cutoff 2024-05-01.')
  expect(api.posts).toHaveLength(1)
  await page.getByRole('button', { name: 'Continue investigation' }).click()
  await expect(page.getByRole('button', { name: 'Expand report' })).toBeVisible()
  expect(api.posts[1]).toMatchObject({ previous_run_id: runId })
  await expect(recent(page)).toHaveCount(1)
})

for (const [reason, heading] of [[404, 'This investigation has expired.'], [401, 'This workspace session has ended.'],
  [0, 'The report is unavailable.']] as const) {
  test('distinguishes ' + heading, async ({ page }) => {
    const api = await mock(page)
    await submit(page)
    await expect(page.getByRole('button', { name: 'Expand report' })).toBeVisible()
    await page.getByRole('button', { name: 'New Investigation', exact: true }).click()
    if (reason) api.deny(reason)
    else api.loseReport()
    await recent(page).click()
    await expect(page.getByRole('heading', { name: heading })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Expand report' })).toHaveCount(0)
    if (reason === 404) {
      await page.getByRole('button', { name: 'Reuse research question' }).click()
      await expect(prompt(page)).toHaveValue(question)
    } else {
      await page.getByRole('button', { name: 'Start new investigation', exact: true }).click()
      await expect(prompt(page)).toBeEmpty()
    }
    expect(api.posts).toHaveLength(1)
    expect(api.fred()).toBe(0)
  })
}

test('failed recovery is preserved and only retries on request', async ({ page }) => {
  const api = await mock(page, 'failed')
  await submit(page)
  const retry = page.getByRole('button', { name: 'Retry Investigation' })
  await expect(retry).toBeVisible()
  await page.getByRole('link', { name: 'Overview', exact: true }).click()
  await mainAudit(page).click()
  await expect(retry).toBeVisible()
  await expect(recent(page)).toContainText('Failed')
  expect(api.posts).toHaveLength(1)
  await retry.click()
  await expect.poll(() => api.posts.length).toBe(2)
  await expect(page.getByRole('button', { name: 'Expand report' })).toBeVisible()
  expect(api.posts[1]).toMatchObject({ retry: true, previous_run_id: runId })
})

test('sidebar collapses on both widths and fits the mobile drawer', async ({ page }) => {
  await mock(page)
  await submit(page)
  await expect(page.getByRole('button', { name: 'Expand report' })).toBeVisible()
  const toggle = page.getByRole('button', { name: 'Investigation navigation' })
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await expect(recent(page)).toBeHidden()
  await toggle.click()
  const output = process.env.CHRONOGUARD_HISTORY_SCREENSHOTS
  if (output) {
    await mkdir(output, { recursive: true })
    await page.evaluate(() => document.fonts.ready)
    await page.screenshot({ path: join(output, 'investigation-history-desktop.png'), animations: 'disabled' })
  }
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('button', { name: 'Open navigation' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(recent(page)).toBeVisible()
  if (output) await page.screenshot({ path: join(output, 'investigation-history-mobile.png'), animations: 'disabled' })
  await toggle.click()
  await expect(recent(page)).toBeHidden()
  await toggle.click()
  await recent(page).click()
  await expect(page.getByRole('dialog')).toBeHidden()
  await expect(page.getByRole('button', { name: 'Expand report' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(391)
})
