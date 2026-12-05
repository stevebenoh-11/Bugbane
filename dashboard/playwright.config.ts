// Playwright smoke test against a running dashboard (Vite dev/preview or the cloud URL).
//   SENTINEL_UI_URL=http://127.0.0.1:5173 SENTINEL_E2E_USER=admin SENTINEL_E2E_PASSWORD=... npx playwright test
// Nothing is started here: point SENTINEL_UI_URL at a dashboard that is already up.
import { defineConfig, devices } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  testMatch: '**/*.spec.ts',
  outputDir: './e2e/.results',
  timeout: 60_000,
  expect: { timeout: 15_000 },
  retries: process.env.CI ? 1 : 0,
  reporter: [['list'], ['html', { outputFolder: './e2e/.report', open: 'never' }]],
  use: {
    baseURL: process.env.SENTINEL_UI_URL ?? 'http://127.0.0.1:5173',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    ignoreHTTPSErrors: true,
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
