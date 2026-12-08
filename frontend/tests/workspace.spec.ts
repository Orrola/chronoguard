import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'
import { chooseIndicator, indicatorCard, selectObservation } from './auditInputs'

test.beforeEach(async ({ page }) => {
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url())
    const path = url.pathname.replace('/api/v1', '')
    const metric = { metric_id: 'rmse', display_name: 'RMSE', supported_target_types: ['continuous'],
      applicable_prediction_tasks: ['regression'], required_inputs: ['y_true', 'y_pred'],
      required_parameters: [], optional_parameters: [], optimization_direction: 'minimize',
      implementation_status: 'computable', limitations: 'Fixture metric for deterministic browser tests.' }
    const series = [
      ['A191RL1Q225SBEA', 'Real Gross Domestic Product', 'Quarterly'],
      ['CPIAUCSL', 'Consumer Price Index', 'Monthly'], ['UNRATE', 'Unemployment Rate', 'Monthly'],
      ['FEDFUNDS', 'Federal Funds Effective Rate', 'Monthly'], ['GS10', '10-Year Treasury Yield', 'Monthly'],
    ].map(([series_id, title, frequency]) => ({ series_id, title, frequency, units: 'Fixture units', category: 'Fixture category',
      seasonal_adjustment: 'Fixture adjustment', observation_start: '2000-01-01', observation_end: '2020-12-01' }))
    const answers: Record<string, unknown> = {
      '/health': { status: 'unavailable' },
      '/indicators/catalog': { status: 'verified', indicators: series },
      '/models/tasks': { tasks: ['regression', 'classification', 'time_series_forecasting', 'ranking', 'financial_strategy', 'other']
        .map(prediction_task => ({ prediction_task, target_types: prediction_task === 'classification' ? ['binary', 'categorical', 'multilabel'] : ['continuous'],
          classification_subtypes: [], computable_target_types: ['continuous', 'binary'] })) },
      '/models/catalog': { models: [{ prediction_task: 'regression', model_type: 'Ridge', limitations: '' }] },
      '/metrics/applicable': { metrics: url.searchParams.get('target_type') === 'categorical' ? [] : [metric] },
      '/experiments/provenance': { protocol_sha256: 'fixture', source_artifacts: [], limitations: [] },
    }
    if (path.endsWith('/observations')) {
      const year = Number(url.searchParams.get('start')?.slice(0, 4))
      return route.fulfill({ json: { status: 'verified', next_offset: null,
        observations: Array.from({ length: 12 }, (_, index) => ({
          observation_date: year + '-' + String(index + 1).padStart(2, '0') + '-01', value: '1',
          realtime_start: '2020-12-31', realtime_end: '2020-12-31',
        })) } })
    }
    if (path.startsWith('/indicators/') && !(path in answers)) {
      const indicator = series.find(item => item.series_id === path.split('/').at(-1))
      if (indicator) return route.fulfill({ json: { status: 'verified', indicator, historical_availability: 'not_assessed',
        vintage_coverage: { status: 'verified', first: '2002-01-01', last: '2020-12-01', count: 30 } } })
    }
    return route.fulfill({ status: 200, json: answers[path] ?? {} })
  })
})

const destinations = [
  ['/', 'Overview', 'Build more reliable time-series models.'],
  ['/audit', 'Model Risk Audit', 'Model Risk Audit'],
  ['/data', 'Data Explorer', 'Data Explorer'],
  ['/experiments', 'Experiment Lab', 'Experiment Lab'],
  ['/methodology', 'Methodology', 'Methodology'],
] as const

test('uses the five primary routes and reports the actual evidence cohorts', async ({ page }) => {
  const errors: string[] = []
  const external: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()) })
  page.on('request', request => {
    if (/^https?:/.test(request.url()) && new URL(request.url()).hostname !== '127.0.0.1') external.push(request.url())
  })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Detect Temporal Data Risks' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Research evidence' })).toHaveCount(0)
  await page.getByRole('link', { name: 'Start an Investigation' }).click()
  await expect(page).toHaveURL(/\/audit$/)
  await expect(page.getByRole('heading', { name: 'What would you like to investigate?' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Investigation mode' })).toHaveCount(0)
  const nav = page.getByRole('navigation', { name: 'Primary navigation' })
  await expect(nav.getByRole('link')).toHaveCount(5)
  for (const [route, label, heading] of destinations) {
    await nav.getByRole('link', { name: label, exact: true }).click()
    expect(new URL(page.url()).pathname).toBe(route)
    await expect(page.getByRole('heading', { level: 1, name: heading })).toBeVisible()
    await expect(nav.getByRole('link', { name: label, exact: true })).toHaveAttribute('aria-current', 'page')
  }
  expect(errors).toEqual([])
  expect(external).toEqual([])
})

test('updates the real comparison chart, metric and 2026 coverage', async ({ page }) => {
  await page.goto('/experiments')
  await expect(page.locator('.research-chart canvas').first()).toBeVisible()
  await expect(page.getByRole('cell', { name: '1.055837' })).toBeVisible()
  await page.getByRole('button', { name: 'Held-out R²', exact: true }).click()
  await expect(page.getByRole('img', { name: /Held-out R² in unitless/ })).toBeVisible()
  await expect(page.getByRole('cell', { name: '-0.217131' })).toBeVisible()
  await page.getByRole('button', { name: '2026 out-of-time', exact: true }).click()
  await expect(page.getByText('0.41% higher RMSE')).toBeVisible()
  await expect(page.getByRole('cell', { name: '0.945647' })).toBeVisible()
  await page.getByRole('tab', { name: 'Out-of-time Validation' }).click()
  await expect(page.getByRole('row', { name: /2026 Q4.*incomplete/ })).toBeVisible()
  await page.getByRole('tab', { name: 'Forecast Performance' }).click()
  await page.getByRole('button', { name: 'Errors', exact: true }).click()
  await expect(page.getByRole('img', { name: /Forecast errors in percentage points/ })).toBeVisible()
  await page.getByRole('tab', { name: 'Forecast Performance' }).press('ArrowRight')
  await expect(page.getByRole('tab', { name: 'Feature Diagnostics' })).toHaveAttribute('aria-selected', 'true')
})

const stage = (page: import('@playwright/test').Page, name: string) =>
  page.getByRole('navigation', { name: 'Configuration stages' }).getByRole('button', { name, exact: true })

async function fillAudit(page: import('@playwright/test').Page) {
  await page.getByLabel('Forecast cutoff', { exact: true }).fill('2020-06-30')
  const cpi = await chooseIndicator(page, 'CPIAUCSL')
  await selectObservation(page, 'CPIAUCSL', '2020-04-01', 'Month')
  await cpi.getByLabel('How are you using this feature?').selectOption('reported')
  await cpi.getByRole('textbox', { name: 'Reported observation date', exact: true }).fill('2020-04-01')
  await cpi.getByLabel('Reported value').fill('256.4')
  await cpi.getByRole('textbox', { name: 'Reported vintage (optional)', exact: true }).fill('2020-05-15')
  const unrate = await chooseIndicator(page, 'UNRATE')
  await selectObservation(page, 'UNRATE', '2020-05-01', 'Month')
  await unrate.getByLabel('How are you using this feature?').selectOption('proposed')
  await unrate.getByText('Series details and vintages', { exact: true }).click()
  await unrate.getByRole('textbox', { name: 'Comparison vintage (optional)', exact: true }).fill('2020-06-26')
}

test('retains independent features and evaluation settings in one full request', async ({ page }) => {
  await page.goto('/audit?mode=full')
  await fillAudit(page)
  await stage(page, 'Model & Evaluation').click()
  await page.getByLabel('Prediction task').selectOption('classification')
  await expect(page.getByLabel('Classification subtype')).toHaveValue('binary')
  await page.getByLabel('Classification subtype').selectOption({ label: 'Multiclass' })
  await expect(page.getByLabel('Primary metric')).toBeDisabled()
  await page.getByLabel('Prediction task').selectOption('regression')
  await page.getByLabel('Prediction target').fill('Next-quarter Treasury yield')
  await page.getByLabel('Primary metric').selectOption('rmse')
  await page.getByRole('checkbox', { name: 'Include remediation recommendations' }).check()
  await stage(page, 'Data & Risk').click()
  const cpi = indicatorCard(page, 'CPIAUCSL')
  const unrate = indicatorCard(page, 'UNRATE')
  await expect(cpi.getByLabel('Reported value')).toHaveValue('256.4')
  await expect(cpi.getByRole('textbox', { name: 'Reported vintage (optional)', exact: true })).toHaveValue('2020-05-15')
  await unrate.getByText('Series details and vintages', { exact: true }).click()
  await expect(unrate.getByLabel('Reported value')).toHaveCount(0)
  await expect(unrate.getByRole('textbox', { name: 'Comparison vintage (optional)', exact: true })).toHaveValue('2020-06-26')
  await stage(page, 'Review & Run').click()
  await expect(page.getByText('Draft passes local checks.', { exact: false })).toBeVisible()
  await expect(page.getByText('Next-quarter Treasury yield', { exact: false })).toBeVisible()
  await expect(page.getByText('Recommended Next Actions', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Run Investigation' })).toBeDisabled()
})

test('handles feature-only schedule validation with a direct correction link', async ({ page }) => {
  await page.goto('/audit?mode=full')
  await page.getByRole('button', { name: /Feature Risk Audit/ }).click()
  await expect(stage(page, 'Model & Evaluation')).toHaveCount(0)
  await page.getByRole('radio', { name: 'Historical schedule' }).check()
  await page.getByRole('textbox', { name: 'Start period', exact: true }).fill('2000-01-01')
  await page.getByRole('textbox', { name: 'End period', exact: true }).fill('2020-06-01')
  const cpi = await chooseIndicator(page, 'CPIAUCSL')
  await expect(cpi.getByText('From the historical schedule')).toBeVisible()
  await expect(cpi.getByLabel('Observation year')).toHaveCount(0)
  await page.getByText('Advanced options', { exact: true }).click()
  await page.getByRole('checkbox', { name: 'Add model information as context' }).check()
  await page.getByLabel('Custom model name').fill('Research model')
  await stage(page, 'Review & Run').click()
  const issues = page.getByRole('list', { name: 'Missing or invalid inputs' })
  await expect(issues.getByText('The schedule frequency must match every selected indicator’s native frequency.')).toBeVisible()
  await expect(page.getByRole('list', { name: 'Planned roles' })).not.toContainText('Model Impact Analyst')
  await expect(page.getByText('Proposed Model Evaluation Plan', { exact: true })).toHaveCount(0)
  await issues.getByRole('button', { name: 'Edit Data & Risk' }).first().click()
  await page.getByLabel('Schedule frequency').selectOption('monthly')
  await stage(page, 'Review & Run').click()
  await expect(issues.getByText('Shorten the schedule to at most 60 cutoffs.')).toBeVisible()
  await stage(page, 'Data & Risk').click()
  await page.getByRole('textbox', { name: 'Start period', exact: true }).fill('2020-01-01')
  await stage(page, 'Review & Run').click()
  await expect(page.getByText('Draft passes local checks.', { exact: false })).toBeVisible()
  await expect(page.getByText('Research model', { exact: false })).toBeVisible()
})

test('retains the legacy standalone link and keeps prediction evaluation independent of FRED', async ({ page }) => {
  await page.goto('/models')
  await expect(page).toHaveURL(/\/audit\?mode=evaluation$/)
  await expect(stage(page, 'Data & Risk')).toHaveCount(0)
  await page.getByRole('button', { name: /Evaluate existing predictions/ }).click()
  await expect(page.getByRole('heading', { name: 'Prediction CSV' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Choose CSV file' })).toBeVisible()
  await page.getByRole('button', { name: /Compare model outputs/ }).click()
  await expect(page.getByRole('heading', { name: 'Matched prediction datasets' })).toBeVisible()
  await stage(page, 'Review & Run').click()
  await expect(page.getByRole('list', { name: 'Prediction validation' }).getByText(/Upload two or three matched CSV datasets/)).toBeVisible()
  await expect(page.getByText('Forecast configuration')).toHaveCount(0)
  await expect(page.getByText('Data Risk Diagnosis')).toHaveCount(0)
  await expect(page.getByRole('list', { name: 'Planned roles' })).not.toContainText('Availability Auditor')
})

test('transfers saved indicators from Data Explorer without replacing an existing draft', async ({ page }) => {
  await page.goto('/audit?mode=full')
  await page.getByLabel('Forecast cutoff', { exact: true }).fill('2019-06-30')
  await chooseIndicator(page, 'CPIAUCSL')
  await selectObservation(page, 'CPIAUCSL', '2019-05-01', 'Month')
  const nav = page.getByRole('navigation', { name: 'Primary navigation' })
  await nav.getByRole('link', { name: 'Data Explorer' }).click()
  await page.getByRole('searchbox', { name: 'Search economic indicators' }).fill('GS10')
  await expect(page.getByText('1 of 5 curated series')).toBeVisible()
  await expect(page.getByText('Recorded vintage range')).toBeVisible()
  await page.getByRole('searchbox', { name: 'Search economic indicators' }).fill('nothing matches')
  await expect(page.getByText('No matching series')).toBeVisible()
  await page.getByRole('searchbox', { name: 'Search economic indicators' }).fill('GS10')
  await page.getByRole('button', { name: 'Add to Audit' }).click()
  await expect(indicatorCard(page, 'GS10').getByRole('heading')).toBeFocused()
  await expect(page.getByLabel('Forecast cutoff', { exact: true })).toHaveValue('2019-06-30')
  await expect(indicatorCard(page, 'CPIAUCSL').getByRole('combobox', { name: 'Month', exact: true })).toHaveValue('2019-05-01')
  await nav.getByRole('link', { name: 'Data Explorer' }).click()
  await page.getByRole('searchbox', { name: 'Search economic indicators' }).fill('GS10')
  await page.getByRole('button', { name: 'View in Audit' }).click()
  await expect(indicatorCard(page, 'GS10')).toHaveCount(1)
})

for (const [locale, timezoneId] of [['en-US', 'America/New_York'], ['zh-CN', 'Asia/Shanghai']]) {
  test.describe(`dates in ${locale}`, () => {
    test.use({ locale, timezoneId })
    test('types and selects English ISO dates without timezone shifts', async ({ page }) => {
      await page.goto('/audit?mode=full')
      expect(await page.evaluate(() => navigator.language)).toBe(locale)
      const date = page.getByRole('textbox', { name: 'Forecast cutoff', exact: true })
      await date.fill('2023-02-29')
      await date.blur()
      await expect(date).toHaveAttribute('aria-invalid', 'true')
      await expect(page.getByText('Enter a valid date in YYYY-MM-DD.')).toBeVisible()
      await date.fill('2024')
      await expect(date).not.toHaveAttribute('aria-invalid', 'true')
      await expect(page.getByText('Enter a valid date in YYYY-MM-DD.')).toHaveCount(0)
      await date.blur()
      await expect(date).toHaveAttribute('aria-invalid', 'true')
      await date.fill('2024-02-28')
      const trigger = page.getByRole('button', { name: 'Open forecast cutoff calendar' })
      await trigger.click()
      const calendar = page.getByRole('dialog', { name: 'Forecast cutoff calendar' })
      await expect(calendar.getByText('February 2024')).toBeVisible()
      await expect(calendar.getByRole('columnheader', { name: 'Thursday' })).toBeVisible()
      const output = process.env.CHRONOGUARD_SCREENSHOTS
      if (output && locale === 'zh-CN') {
        await mkdir(output, { recursive: true })
        await page.screenshot({ path: join(output, 'english-calendar-zh-CN.png'), animations: 'disabled' })
      }
      await expect(calendar.getByRole('button', { name: 'Wednesday, February 28, 2024' })).toBeFocused()
      await page.keyboard.press('ArrowRight')
      await expect(calendar.getByRole('button', { name: 'Thursday, February 29, 2024' })).toBeFocused()
      await page.keyboard.press('Enter')
      await expect(trigger).toBeFocused()
      await expect(date).toHaveValue('2024-02-29')
      await trigger.click()
      await calendar.getByRole('button', { name: 'Next month' }).click()
      await calendar.getByRole('button', { name: 'Friday, March 1, 2024' }).click()
      await expect(date).toHaveValue('2024-03-01')
      await stage(page, 'Review & Run').click()
      await expect(page.locator('.review-details').getByText('2024-03-01', { exact: true })).toBeVisible()
      await stage(page, 'Data & Risk').click()
      await expect(date).toHaveValue('2024-03-01')
      await date.fill('')
      await expect(date).toHaveValue('')
    })
  })
}

for (const width of [1440, 1280, 1024, 768, 390]) {
  test(`keeps all research routes inside the ${width}px viewport`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 })
    const errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    for (const [route] of destinations) {
      await page.goto(route)
      await page.locator('h1').waitFor()
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1)
    }
    if (width < 980) {
      await page.getByRole('button', { name: 'Open navigation' }).click()
      const menu = page.getByRole('dialog', { name: 'Navigation menu' })
      await expect(menu).toBeVisible()
      await menu.getByRole('link', { name: 'Experiment Lab' }).click()
      await expect(page).toHaveURL(/\/experiments$/)
      await expect(menu).not.toBeVisible()
      await page.getByRole('button', { name: 'Open navigation' }).click()
      await page.keyboard.press('Escape')
      await expect(page.getByRole('button', { name: 'Open navigation' })).toBeFocused()
    }
    expect(errors).toEqual([])
  })
}

test('has no detected WCAG A and AA violations on the five main views', async ({ page }) => {
  for (const [route] of destinations) {
    await page.goto(route)
    await page.locator('h1').waitFor()
    await page.evaluate(() => document.fonts.ready)
    const audit = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze()
    expect(audit.violations.map(violation => ({ code: violation.id, targets: violation.nodes.flatMap(node => node.target) })), route).toEqual([])
  }
})

test('captures the primary workspaces on desktop and mobile', async ({ page }) => {
  const output = process.env.CHRONOGUARD_SCREENSHOTS
  test.skip(!output, 'Set CHRONOGUARD_SCREENSHOTS to save screenshots.')
  if (!output) return
  await mkdir(output, { recursive: true })
  async function capture(name: string) {
    await page.locator('h1').waitFor()
    await page.evaluate(() => { window.scrollTo(0, 0); return document.fonts.ready })
    await page.screenshot({ path: join(output!, name + '.png'), fullPage: true, animations: 'disabled' })
  }
  await page.goto('/')
  await capture('overview-1440')
  await page.goto('/audit?mode=full')
  await page.getByRole('link', { name: 'Back to conversation' }).click()
  await capture('conversation-1440')
  await page.getByRole('link', { name: 'Configure Manually' }).click()
  await capture('audit-modes-1440')
  await fillAudit(page)
  await capture('data-risk-1440')
  await page.getByRole('button', { name: 'Open forecast cutoff calendar' }).click()
  await expect(page.getByRole('dialog', { name: 'Forecast cutoff calendar' })).toBeVisible()
  await capture('english-calendar-1440')
  await page.keyboard.press('Escape')
  await stage(page, 'Model & Evaluation').click()
  await page.getByLabel('Prediction target').fill('Next-quarter Treasury yield')
  await page.getByLabel('Primary metric').selectOption('rmse')
  await page.getByRole('checkbox', { name: 'Include remediation recommendations' }).check()
  await capture('model-evaluation-1440')
  await stage(page, 'Review & Run').click()
  await capture('review-run-1440')
  const nav = page.getByRole('navigation', { name: 'Primary navigation' })
  await nav.getByRole('link', { name: 'Data Explorer' }).click()
  await capture('data-explorer-1440')
  await nav.getByRole('link', { name: 'Experiment Lab' }).click()
  await expect(page.locator('.research-chart canvas').first()).toBeVisible()
  await capture('experiment-lab-1440')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/audit?mode=full')
  await page.getByRole('link', { name: 'Back to conversation' }).click()
  await capture('conversation-390')
})
