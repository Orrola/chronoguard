import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import type { InvestigationReport } from '../src/api/contracts'

const screenshots = process.env.CHRONOGUARD_CONVERSATION_SCREENSHOTS
const liveOutput = process.env.CHRONOGUARD_CONVERSATION_OUTPUT
const recheck = process.env.CHRONOGUARD_CONVERSATION_RECHECK === '1'
const requestText = 'Was U.S. real GDP growth (A191RL1Q225SBEA) for 2024 Q1 available at the forecast cutoff of 2024-05-01? I was planning to use it.'
const missingDate = 'Was U.S. real GDP growth (A191RL1Q225SBEA) for 2024 Q1 available for my forecast? I was planning to use it.'

async function shot(page: Page, name: string) {
  if (!screenshots) return
  await mkdir(screenshots, { recursive: true })
  await page.evaluate(() => { window.scrollTo(0, 0); return document.fonts.ready })
  await page.screenshot({ path: join(screenshots, name + '.png'), fullPage: true, animations: 'disabled' })
}

function waitForReport(page: Page) {
  return page.waitForResponse(response => response.status() === 200 &&
    /\/api\/v1\/audits\/[a-f0-9]{32}\/report$/.test(new URL(response.url()).pathname), { timeout: 145_000 })
}

async function record(name: string, details: unknown) {
  if (!liveOutput) return
  await mkdir(liveOutput, { recursive: true })
  await writeFile(join(liveOutput, name + (recheck ? '-recheck' : '') + '.json'), JSON.stringify(details, null, 2) + '\n', { flag: 'wx' })
}

function measurements(report: InvestigationReport, started: number) {
  const value = report.execution
  return { status: report.status, browser_seconds: (Date.now() - started) / 1000,
    execution_seconds: value.duration_seconds, model_calls: value.model_calls_recorded,
    fred_requests: value.fred_http_requests, token_usage: value.token_usage_by_agent,
    evidence_count: report.evidence_ids.length, question: report.conversation?.question?.field ?? null,
    dimensions: report.conversation?.configuration.dimensions ?? [], validation_message: report.conversation?.validation_message ?? null }
}

test('C08 keeps a composed prompt and manual forecast input when switching views', async ({ page }) => {
  let submitted = 0
  await page.route('**/api/v1/audits/conversation', async route => { submitted++; await route.abort() })
  await page.goto('/audit')
  await page.getByRole('button', { name: /^Historical availability/ }).click()
  const prompt = page.getByRole('textbox', { name: 'Research question', exact: true })
  await expect(prompt).toHaveValue(/GDP/)
  expect(submitted).toBe(0)
  await page.getByRole('link', { name: 'Configure Manually' }).click()
  const cutoff = page.getByRole('textbox', { name: 'Forecast cutoff', exact: true })
  await cutoff.fill('2024-05-01')
  await page.getByRole('link', { name: 'Back to conversation' }).click()
  await expect(prompt).toHaveValue(/GDP/)
  await page.getByRole('link', { name: 'Configure Manually' }).click()
  await expect(cutoff).toHaveValue('2024-05-01')
})

test('captures the revised homepage and initial conversation at desktop and mobile sizes', async ({ page }) => {
  test.skip(!screenshots, 'Set screenshot output to capture the product pages.')
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Build more reliable time-series models.' })).toBeVisible()
  await shot(page, 'overview-desktop')
  await page.getByRole('link', { name: 'Start an Investigation' }).click()
  await expect(page.getByRole('heading', { name: 'What would you like to investigate?' })).toBeVisible()
  await shot(page, 'conversation-desktop')
  await page.setViewportSize({ width: 390, height: 844 })
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1)
  await shot(page, 'conversation-mobile')
})

test.describe('bounded real Vertex and FRED browser acceptance', () => {
  test.describe.configure({ mode: 'default', timeout: 250_000 })
  test.beforeEach(() => test.skip(process.env.CHRONOGUARD_CONVERSATION_LIVE !== '1', 'Real research calls are opt-in.'))

  for (const entry of [{ id: 'C01', message: requestText }, { id: 'C02', message: missingDate }]) {
    test(entry.id + ' runs through the real research service', async ({ page }) => {
      let posts = 0
      const errors: string[] = []
      page.on('pageerror', error => errors.push(error.name))
      page.on('console', message => { if (message.type() === 'error') errors.push('console error') })
      page.on('request', request => {
        if (request.method() === 'POST' && request.url().endsWith('/api/v1/audits/conversation')) posts++
      })
      await page.goto('/audit')
      await page.getByRole('textbox', { name: 'Research question', exact: true }).fill(entry.message)
      const results = []
      let started = Date.now()
      const pending = waitForReport(page)
      await page.getByRole('button', { name: 'Start an Investigation', exact: true }).click()
      if (entry.id === 'C01') {
        await expect(page.getByRole('group', { name: 'Observed agent routing' })).toBeVisible({ timeout: 50_000 })
        await shot(page, 'conversation-execution')
      }
      let report: InvestigationReport = await (await pending).json()
      results.push(measurements(report, started))
      try {
        if (entry.id === 'C02') {
          expect(report.conversation?.question?.field).toBe('forecast_cutoff')
          expect(report.execution.agent_executions).toHaveLength(0)
          await expect(page.getByRole('heading', { name: 'One detail to continue' })).toBeVisible()
          await shot(page, 'conversation-clarification')
          await page.getByRole('textbox', { name: 'Forecast cutoff', exact: true }).fill('2024-05-01')
          started = Date.now()
          const continuation = waitForReport(page)
          await page.getByRole('button', { name: 'Use cutoff', exact: true }).click()
          report = await (await continuation).json()
          results.push(measurements(report, started))
        }
        expect(report.conversation?.question).toBeNull()
        expect(report.status).toBe('completed')
        expect(report.forecast_cutoff).toBe('2024-05-01')
        expect(report.conversation?.configuration.features?.[0]).toMatchObject({ series_id: 'A191RL1Q225SBEA', observation_start: '2024-01-01' })
        await expect(page.getByTestId('live-report')).toBeVisible()
        await expect(page.getByRole('button', { name: 'Download report JSON' })).toBeVisible()
        await expect(page.getByRole('list', { name: 'Observed backend events' })).toHaveCount(0)
        expect(posts).toBe(entry.id === 'C02' ? 2 : 1)
        expect(errors).toEqual([])
        if (entry.id === 'C01') await shot(page, 'conversation-report')
        await record(entry.id, { passed: true, source: 'Chrome, real Vertex and FRED through the local API', posts, turns: results })
      } catch (error) {
        await record(entry.id, { passed: false, source: 'Chrome, real Vertex and FRED through the local API', posts, turns: results })
        throw error
      }
    })
  }
})
