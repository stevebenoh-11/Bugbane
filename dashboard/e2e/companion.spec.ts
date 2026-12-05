// Flutter companion (D-086) in a real browser: loads under its CSP with no console errors and no
// request leaving its origin, signs in, lists incidents, opens one (PDSA tags), shows approvals
// and health. Target: SENTINEL_COMPANION_URL (default http://127.0.0.1:3001, compose `companion`,
// which redirects to /companion/; in the cloud https://<domain>/companion/, D-088).
//   python scripts/run_e2e.py e2e/companion.spec.ts
import { expect, test, type Page } from '@playwright/test'

const URL = process.env.SENTINEL_COMPANION_URL ?? 'http://127.0.0.1:3001'
const USER = process.env.SENTINEL_E2E_USER
const PASSWORD = process.env.SENTINEL_E2E_PASSWORD

function watch(page: Page) {
  const problems: string[] = []
  const origin = new globalThis.URL(URL).origin
  page.on('console', (m) => {
    if (m.type() === 'error') problems.push(`console: ${m.text()}`)
  })
  page.on('pageerror', (e) => problems.push(`exception: ${e.message}`))
  page.on('request', (r) => {
    const u = r.url()
    if (!u.startsWith(origin) && !u.startsWith('data:') && !u.startsWith('blob:')) problems.push(`external request: ${u}`)
  })
  page.on('response', (r) => {
    if (r.status() >= 400 && !r.url().includes('/api/auth/login')) problems.push(`HTTP ${r.status()} ${r.url()}`)
  })
  return problems
}

test('companion: loads clean, signs in, incidents -> detail with PDSA tags, approvals, health', async ({ page }) => {
  test.skip(!USER || !PASSWORD, 'credentials missing')
  test.setTimeout(120_000)
  await page.setViewportSize({ width: 412, height: 915 }) // a phone
  const problems = watch(page)

  await page.goto(URL)
  await expect(page).toHaveURL(/\/companion\/$/) // the app lives under /companion/ (D-088)
  const username = page.getByRole('textbox', { name: 'Username' })
  await expect(username).toBeVisible({ timeout: 30_000 })
  await page.screenshot({ path: 'e2e/.results/companion-login.png' })

  // Click, then type, as a person does: Flutter attaches its real <input> on focus, so a
  // programmatic fill() into the semantics node, or keys sent before the focus lands, are lost.
  const typeInto = async (name: string, text: string) => {
    await page.getByRole('textbox', { name }).click()
    await page.waitForTimeout(400)
    await page.keyboard.type(text, { delay: 15 })
  }
  await typeInto('Username', USER!)
  await typeInto('Password', PASSWORD!)
  await page.getByRole('button', { name: 'Sign in' }).click()

  // Each incident card is one button announced as "INC-0015, critical, escalated, …".
  const firstIncident = page.getByRole('button', { name: /^INC-\d{4,},/ }).first()
  await expect(firstIncident).toBeVisible({ timeout: 20_000 })
  await page.screenshot({ path: 'e2e/.results/companion-incidents.png' })

  // Each section has a heading; each timeline step is announced on its own, led by its PDSA stage.
  await firstIncident.click()
  await expect(page.getByRole('heading', { name: 'TIMELINE' })).toBeVisible({ timeout: 20_000 })
  await expect(page.getByText(/^(Plan|Do|Study|Act): /).first()).toBeVisible()
  await page.screenshot({ path: 'e2e/.results/companion-incident.png' })

  // Bottom navigation destinations: a tab or a button depending on the Flutter version.
  const destination = (name: string) =>
    page.getByRole('tab', { name: new RegExp(name) }).or(page.getByRole('button', { name: new RegExp(`^${name}`) })).first()
  await page.getByRole('button', { name: 'Back' }).click()
  await destination('Approvals').click()
  await expect(page.getByText(/Nothing waits for a decision|APR-\d+/).first()).toBeVisible({ timeout: 20_000 })
  await page.screenshot({ path: 'e2e/.results/companion-approvals.png' })

  await destination('Health').click()
  await expect(page.getByText(/^Overall: /)).toBeVisible({ timeout: 20_000 })
  await page.screenshot({ path: 'e2e/.results/companion-health.png' })

  expect(problems, problems.join('\n')).toEqual([])
})
