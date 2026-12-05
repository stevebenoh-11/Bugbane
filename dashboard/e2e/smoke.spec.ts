// Smoke (BUILD_PLAN Phase 7 acceptance): log in through the UI, open the incidents list, open the
// first incident and see its timeline. Credentials come from the environment, never from the repo.
import { expect, test } from '@playwright/test'

const USER = process.env.SENTINEL_E2E_USER
const PASSWORD = process.env.SENTINEL_E2E_PASSWORD

test('log in, open the first incident, see the timeline', async ({ page }) => {
  test.skip(
    !USER || !PASSWORD,
    'Set SENTINEL_E2E_USER and SENTINEL_E2E_PASSWORD (and SENTINEL_UI_URL if not http://127.0.0.1:5173) to run the smoke test.',
  )

  // Log in through the UI (an unauthenticated visit redirects to /login).
  await page.goto('/incidents')
  const form = page.getByRole('form', { name: 'Sign in' })
  await expect(form).toBeVisible()
  await form.getByLabel('Username').fill(USER!)
  await form.getByLabel('Password').fill(PASSWORD!)
  await form.getByRole('button', { name: 'Sign in' }).click()
  await expect(form).toBeHidden()

  // Incidents list.
  await page.goto('/incidents')
  await expect(page).toHaveURL(/\/incidents$/)
  const firstLink = page.locator('a[href*="/incidents/INC-"]').first()
  const firstId = page.getByText(/^INC-\d{4,}$/).first()
  // Wait for the list to render a row; an empty list (fresh stack) skips rather than fails.
  await firstLink
    .or(firstId)
    .first()
    .waitFor({ state: 'visible', timeout: 15_000 })
    .catch(() => undefined)
  if ((await firstLink.count()) > 0) {
    await firstLink.click()
  } else {
    test.skip(
      (await firstId.count()) === 0,
      'No incidents yet: run a chaos scenario (e.g. S4) first, then re-run the smoke test.',
    )
    await firstId.click()
  }

  // Incident detail: the timeline is the anchor of the money screen.
  await expect(page).toHaveURL(/\/incidents\/INC-\d+/)
  const timeline = page.getByTestId('incident-timeline')
  await expect(timeline).toBeVisible()
  await expect(timeline.getByLabel('Incident progress')).toBeVisible()
})
