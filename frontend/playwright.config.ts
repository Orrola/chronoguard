import { defineConfig } from '@playwright/test'

const baseURL = process.env.CHRONOGUARD_PREVIEW_URL ?? 'http://127.0.0.1:5173'
const executablePath = process.env.CHRONOGUARD_CHROME_PATH
export default defineConfig({
  testDir: './tests',
  fullyParallel: true,
  workers: 2,
  use: {
    baseURL,
    browserName: 'chromium',
    viewport: { width: 1440, height: 1000 },
    launchOptions: executablePath ? { executablePath } : undefined,
  },
  webServer: process.env.CHRONOGUARD_PREVIEW_URL ? undefined : {
    command: 'npm run dev',
    url: baseURL,
    reuseExistingServer: true,
  },
})
