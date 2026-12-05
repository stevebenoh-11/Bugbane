// Phase 7 acceptance, end to end: a full S1 run followed from the UI alone. Opt-in (it injects a
// real fault and takes ~5-8 min): SENTINEL_E2E_S1=1 plus the smoke test's credentials.
//   Chaos Lab -> Run S1 -> the incident appears -> its page walks detected -> ... -> Resolved.
// Screenshots of each stage land in e2e/.results/s1-*.png.
import { expect, test, type Page } from '@playwright/test'

const USER = process.env.SENTINEL_E2E_USER
const PASSWORD = process.env.SENTINEL_E2E_PASSWORD
const ENABLED = process.env.SENTINEL_E2E_S1 === '1'

const MINUTE = 60_000

async function login(page: Page): Promise<void> {
  await page.goto('/login')
  const form = page.getByRole('form', { name: 'Sign in' })
  await form.getByLabel('Username').fill(USER!)
  await form.getByLabel('Password').fill(PASSWORD!)
  await form.getByRole('button', { name: 'Sign in' }).click()
  await expect(form).toBeHidden()
}

async function newestIncidentNumber(page: Page): Promise<number> {
  const ids = await page.locator('a[href*="/incidents/INC-"]').allTextContents()
  return Math.max(0, ...ids.map((t) => Number(/INC-(\d+)/.exec(t)?.[1] ?? 0)))
}

test('S1 from the Chaos Lab to Resolved, followed in the UI', async ({ page }) => {
  test.skip(!ENABLED || !USER || !PASSWORD, 'Set SENTINEL_E2E_S1=1 and the e2e credentials.')
  test.setTimeout(25 * MINUTE)
  const shot = (name: string) =>
    page.screenshot({ path: test.info().outputPath(`s1-${name}.png`), fullPage: true })

  await login(page)

  // The detectors need a learned baseline; the layout shows a banner until then.
  await page.goto('/')
  await expect(page.getByText('LEARNING BASELINE')).toBeHidden({ timeout: 15 * MINUTE })
  await shot('0-overview')

  await page.goto('/incidents')
  await page.waitForLoadState('networkidle')
  const before = await newestIncidentNumber(page)

  // Inject S1 from the UI.
  await page.goto('/chaos')
  await page.getByRole('button', { name: /^Run S1:/ }).click()
  await shot('1-chaos-lab')

  // The incident shows up in the list (live updates, no reload needed).
  await page.goto('/incidents')
  await expect
    .poll(async () => newestIncidentNumber(page), { timeout: 6 * MINUTE, intervals: [5000] })
    .toBeGreaterThan(before)
  await shot('2-incidents')
  // The list is sorted by priority, so open the new incident by its id, not by position.
  const id = `INC-${String(await newestIncidentNumber(page)).padStart(4, '0')}`
  await page.locator(`a[href$="/incidents/${id}"]`).first().click()

  // The incident page follows it through to Resolved by itself.
  await expect(page).toHaveURL(new RegExp(`/incidents/${id}$`))
  const header = page.getByTestId('incident-header')
  await expect(header).toContainText(/Root service\s*orders/i, { timeout: 2 * MINUTE })
  await expect(page.getByTestId('incident-timeline')).toBeVisible()
  await expect(header).toContainText(/Verifying|Resolved/i, { timeout: 8 * MINUTE })
  await shot('3-verifying')
  await expect(header).toContainText(/Resolved/i, { timeout: 8 * MINUTE })
  await expect(page.locator('[data-testid^="verification-"]').first()).toBeVisible()
  await shot('4-resolved')
})
