import { expect } from '@playwright/test'
import type { Page } from '@playwright/test'

export function indicatorCard(page: Page, id: string) {
  return page.getByRole('article').filter({ has: page.getByRole('heading').getByText(id, { exact: true }) })
}

export async function chooseIndicator(page: Page, id: string, search = false) {
  await page.getByRole('button', { name: 'Find an indicator' }).click()
  if (search) {
    await page.getByRole('searchbox', { name: 'Search indicators by name or ID' }).fill(id)
    await page.getByRole('button', { name: 'Search FRED', exact: true }).click()
  }
  await page.locator('.indicator-options').getByRole('button').filter({ has: page.getByText(id, { exact: true }) }).click({ timeout: 25_000 })
  const card = indicatorCard(page, id)
  await expect(card).toBeVisible()
  return card
}

export async function selectObservation(page: Page, id: string, day: string, period: 'Month' | 'Quarter') {
  const card = indicatorCard(page, id)
  await card.getByLabel('Observation year').fill(day.slice(0, 4))
  await card.getByRole('combobox', { name: period, exact: true }).selectOption(day, { timeout: 20_000 })
}
