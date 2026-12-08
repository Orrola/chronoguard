import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { chooseIndicator, selectObservation } from './auditInputs'

const fixtures = [
  ['A191RL1Q225SBEA', 'Real Gross Domestic Product', 'Quarterly', 'Percent Change from Preceding Period'],
  ['CPIAUCSL', 'Consumer Price Index', 'Monthly', 'Index 1982–1984=100'],
  ['DGS10', 'Market Yield on U.S. Treasury Securities at 10-Year Constant Maturity', 'Daily', 'Percent'],
  ['A_FIXTURE', 'Annual test series', 'Annual', 'Units'],
  ['W_FIXTURE', 'Weekly test series', 'Weekly', 'Units'],
  ['EXTRA', 'Additional test series', 'Monthly', 'Units'],
].map(([series_id, title, frequency, units]) => ({
  series_id, title, frequency, units, category: 'Fixture',
  seasonal_adjustment: 'Fixture', observation_start: '1990-01-01', observation_end: '2024-12-31',
}))

const testDates: Record<string, string[]> = {
  A191RL1Q225SBEA: ['2024-01-17', '2024-03-28', '2024-04-22'], CPIAUCSL: ['2024-03-20', '2024-04-27'],
  DGS10: ['2024-03-28'], A_FIXTURE: ['2024-12-31'], W_FIXTURE: ['2024-03-30'],
}

async function fixturesFor(page: Page) {
  await page.route('**/api/v1/indicators/**', async route => {
    const url = new URL(route.request().url())
    const [, , , , id, resource] = url.pathname.split('/')
    if (id === 'catalog') return route.fulfill({ json: { status: 'verified', indicators: fixtures.filter(item => item.series_id !== 'DGS10') } })
    if (id === 'search') return route.fulfill({ json: { status: 'verified', indicators: fixtures.filter(item => item.series_id === url.searchParams.get('q')) } })
    if (resource === 'observations') {
      const start = url.searchParams.get('start') ?? ''
      const end = url.searchParams.get('end') ?? ''
      const days = (testDates[id] ?? []).filter(day => start <= day && day <= end)
      const offset = Number(url.searchParams.get('offset'))
      return route.fulfill({ json: { status: 'verified', next_offset: days.length > offset + 1 ? offset + 1 : null,
        observations: days.slice(offset, offset + 1).map(observation_date => ({
          observation_date, value: '1', realtime_start: '2024-12-31', realtime_end: '2024-12-31',
        })) } })
    }
    const indicator = fixtures.find(item => item.series_id === id)
    return route.fulfill({ json: { status: 'verified', indicator, historical_availability: 'not_assessed',
      vintage_coverage: { status: 'verified', first: '2000-01-01', last: '2024-12-31', count: 36 } } })
  })
  await page.route('**/api/v1/health', route => route.fulfill({ json: { status: 'operational' } }))
}

async function capture(page: Page, name: string) {
  const directory = process.env.CHRONOGUARD_INPUT_UX_SCREENSHOTS
  if (!directory) return
  await mkdir(directory, { recursive: true })
  await page.evaluate(() => { window.scrollTo(0, 0); return document.fonts.ready })
  await page.screenshot({ path: join(directory, name + '.png'), fullPage: true, animations: 'disabled' })
}

async function configureThree(page: Page, live: boolean) {
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.name))
  page.on('console', message => { if (message.type() === 'error') errors.push('console error') })
  await page.goto('/audit?mode=feature')
  await expect(page.getByText('API connected', { exact: true })).toBeVisible()
  await page.getByLabel('Forecast cutoff', { exact: true }).fill('2024-05-31')
  const gdp = await chooseIndicator(page, 'A191RL1Q225SBEA')
  const gdpDate = live ? '2024-01-01' : '2024-03-28'
  await selectObservation(page, 'A191RL1Q225SBEA', gdpDate, 'Quarter')
  await expect(gdp.getByText(/Selected observation date:/)).toContainText(gdpDate)
  if (!live) await expect(gdp.getByRole('option', { name: '2024 Q1 (2024-01-17)' })).toHaveCount(1)
  await gdp.getByLabel('How are you using this feature?').selectOption('proposed')
  const cpi = await chooseIndicator(page, 'CPIAUCSL')
  const cpiDate = live ? '2024-03-01' : '2024-03-20'
  const cpiEnd = live ? '2024-04-01' : '2024-04-27'
  await selectObservation(page, 'CPIAUCSL', cpiDate, 'Month')
  await expect(cpi.getByRole('option', { name: 'March 2024', exact: true })).toHaveCount(1)
  const cpiUsage = live ? 'proposed' : 'reported'
  await cpi.getByLabel('How are you using this feature?').selectOption(cpiUsage)
  if (!live) {
    await cpi.getByLabel('Reported observation date', { exact: true }).fill(cpiDate)
    await cpi.getByRole('textbox', { name: /^Reported value/ }).fill('312.332')
  }
  await cpi.getByText('Series details and vintages').click()
  await cpi.getByText('Include an observation range').click()
  await cpi.getByLabel('Range end year').fill('2024')
  await cpi.getByRole('combobox', { name: 'Month', exact: true }).last().selectOption(cpiEnd, { timeout: 20_000 })
  await cpi.getByLabel('Comparison vintage (optional)', { exact: true }).fill('2024-05-15')
  await cpi.getByText('Series details and vintages').click()
  const daily = await chooseIndicator(page, 'DGS10', true)
  await expect(daily.getByText(/Daily · Percent/)).toBeVisible()
  await daily.getByLabel('Observation', { exact: true }).fill('2024-03-28')
  await expect(daily.getByText('Date returned by FRED.', { exact: false })).toBeVisible({ timeout: 20_000 })
  await expect(daily.getByLabel('How are you using this feature?')).toHaveValue('unspecified')
  await page.getByRole('radio', { name: /^Full Feature Audit/ }).check()
  const sidebar = page.getByRole('complementary', { name: 'Configuration summary' })
  await expect(sidebar).toContainText('DGS10')
  await expect(sidebar).toContainText('Ready for review')
  if (live) {
    await capture(page, 'data-risk-three-indicators-desktop')
    await page.setViewportSize({ width: 390, height: 844 })
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1)
    await capture(page, 'data-risk-three-indicators-mobile')
    expect(errors).toEqual([])
  }
  await sidebar.getByRole('button', { name: 'Continue to Review & Run' }).click()
  await page.route('**/api/v1/session', route => route.fulfill({ json: { status: 'ready' } }))
  await page.route('**/api/v1/audits', route => route.fulfill({ status: 422, json: { error: {
    code: 'run_not_found', message: 'Deterministic request capture.', fields: [],
  } } }))
  const submitted = page.waitForRequest(request => request.method() === 'POST' && new URL(request.url()).pathname === '/api/v1/audits')
  await page.getByRole('button', { name: 'Run Investigation', exact: true }).click()
  const payload = (await submitted).postDataJSON()
  expect(payload).toMatchObject({ forecast_cutoff: '2024-05-31', granularity: 'single_cutoff', depth: 'full_feature_audit',
    dimensions: ['availability', 'revision'], features: [
      { series_id: 'A191RL1Q225SBEA', observation_start: gdpDate, usage: 'proposed' },
      { series_id: 'CPIAUCSL', observation_start: cpiDate, observation_end: cpiEnd, usage: cpiUsage,
        ...(!live ? { actual_values: [{ observation_date: cpiDate, value: '312.332' }] } : {}), comparison_vintage: '2024-05-15' },
      { series_id: 'DGS10', observation_start: '2024-03-28', usage: 'unspecified' },
    ] })
  expect(payload.features[0]).not.toHaveProperty('observation_end')
  expect(payload.features[2]).not.toHaveProperty('actual_values')
  await expect(page.getByText('Deterministic request capture.')).toBeVisible()
  await page.getByRole('navigation', { name: 'Configuration stages' }).getByRole('button', { name: 'Data & Risk' }).click()
  if (!live) await expect(page.getByLabel('Reported value')).toHaveValue('312.332')
  await expect(page.getByRole('combobox', { name: 'Quarter', exact: true })).toHaveValue(gdpDate)
  await expect(page.getByLabel('Observation', { exact: true })).toHaveValue('2024-03-28')
}

test('serializes irregular FRED dates and independent feature settings from the revised controls', async ({ page }) => {
  await fixturesFor(page)
  await configureThree(page, false)
})

test('supports annual and weekly dates and enforces the removable five-indicator limit', async ({ page }) => {
  await fixturesFor(page)
  await page.goto('/audit?mode=full')
  const annual = await chooseIndicator(page, 'A_FIXTURE')
  await annual.getByLabel('Observation year').fill('2024')
  await annual.getByLabel('Available observation').selectOption({ label: '2024' })
  await expect(annual.getByText(/Selected observation date:/)).toContainText('2024-12-31')
  const weekly = await chooseIndicator(page, 'W_FIXTURE')
  await weekly.getByLabel('Observation', { exact: true }).fill('2024-03-30')
  await expect(weekly.getByText(/Use the exact FRED observation date/)).toBeVisible()
  await expect(weekly.getByText('Date returned by FRED.', { exact: false })).toBeVisible()
  await chooseIndicator(page, 'A191RL1Q225SBEA')
  await chooseIndicator(page, 'CPIAUCSL')
  await chooseIndicator(page, 'EXTRA')
  await expect(page.getByRole('button', { name: 'Find an indicator' })).toBeDisabled()
  await annual.getByRole('button', { name: 'Remove A_FIXTURE' }).click()
  await expect(annual).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Find an indicator' })).toBeEnabled()
})

test('verifies live GDP, CPI and daily DGS10 controls without executing an audit', async ({ page }) => {
  test.skip(process.env.CHRONOGUARD_INPUT_UX_FRED !== '1', 'Live FRED reads are opt-in.')
  test.setTimeout(100_000)
  await configureThree(page, true)
})
