import { expect, test } from '@playwright/test'

const user = {
  id: '66a1b2c3d4e5f6a7b8c9d0e1',
  username: 'alice',
  email: 'alice@example.com',
  role: 'user',
  status_page_public: false,
}

const dashboard = {
  total_monitors: 1,
  operational_monitors: 1,
  down_monitors: 0,
  paused_monitors: 0,
  average_response_latency_ms: 12.5,
  overall_uptime_percentage: 100,
  recent_incidents: [],
  monitors: [
    {
      id: '66a1b2c3d4e5f6a7b8c9d1234',
      name: 'Primary API',
      url: 'https://api.example.com/health',
      status: 'UP',
      last_checked_at: new Date().toISOString(),
      last_status_code: 200,
      last_latency_ms: 12.5,
    },
  ],
  latency_chart: Array.from({ length: 24 }, (_, index) => ({
    bucket: new Date(Date.now() - (23 - index) * 3600_000).toISOString(),
    avg_latency_ms: index === 23 ? 12.5 : null,
    min_latency_ms: index === 23 ? 12.5 : null,
    max_latency_ms: index === 23 ? 12.5 : null,
    p95_latency_ms: index === 23 ? 12.5 : null,
  })),
}

async function mockAuthenticatedApi(page) {
  await page.route('**/api/auth/login', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ access_token: 'test-token', token_type: 'Bearer', expires_in: 900 }),
    }),
  )
  await page.route('**/api/auth/logout', (route) =>
    route.fulfill({ status: 204, body: '' }),
  )
  await page.route(/\/api\/me$/, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(user) }),
  )
  await page.route(/\/api\/me\/dashboard$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(dashboard),
    }),
  )
}

test('Journey A: register, login, refresh session, logout', async ({ page }) => {
  await page.route('**/api/auth/register', (route) =>
    route.fulfill({
      status: 201,
      contentType: 'application/json',
      body: JSON.stringify(user),
    }),
  )
  await mockAuthenticatedApi(page)

  await page.goto('/register')
  await page.getByLabel('Username').fill('alice')
  await page.getByLabel('Email').fill('alice@example.com')
  await page.getByLabel('Password', { exact: true }).fill('password123')
  await page.getByRole('button', { name: 'Create account' }).click()

  await expect(page).toHaveURL(/\/login$/)
  await expect(page.getByText('Account created')).toBeVisible()

  await page.getByLabel('Username or email').fill('alice')
  await page.getByLabel('Password', { exact: true }).fill('password123')
  await page.getByRole('button', { name: 'Sign in' }).click()

  await expect(page).toHaveURL(/\/dashboard$/)
  await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible()
  await expect(page.getByText('Total monitors')).toBeVisible()

  await page.reload()
  await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible()

  await page.getByRole('button', { name: 'Log out' }).first().click()
  await expect(page).toHaveURL((url) => url.pathname === '/')
})

test('account settings render profile, password, and danger zone in dark mobile layout', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await mockAuthenticatedApi(page)
  await page.goto('/login')
  await page.getByLabel('Username or email').fill('alice')
  await page.getByLabel('Password', { exact: true }).fill('password123')
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page).toHaveURL(/\/dashboard$/)

  await page.goto('/settings')
  await expect(page.getByRole('heading', { name: 'User settings' })).toBeVisible()
  await expect(page.locator('html')).toHaveClass(/dark/)
  await expect(page.getByRole('heading', { name: 'Profile details' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Password security' })).toBeVisible()
  await expect(page.getByRole('heading', { name: /Danger zone/ })).toBeVisible()
  await expect(page.getByRole('button', { name: /Delete my account permanently/ })).toBeDisabled()
  await page.screenshot({ path: 'test-results/settings-mobile-dark.png', fullPage: true })
})

test('responsive shell, dark theme persistence, and mobile navigation keyboard', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await mockAuthenticatedApi(page)
  await page.goto('/login')
  await page.getByLabel('Username or email').fill('alice')
  await page.getByLabel('Password', { exact: true }).fill('password123')
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page).toHaveURL(/\/dashboard$/)

  // Prompt 3: Dark Obsidian is the default; toggle to light then back
  // to dark to prove switching + persistence still work.
  const darkToggle = page.getByRole('button', { name: 'Switch to dark theme' })
  if (await darkToggle.count()) {
    await darkToggle.click()
    await expect(page.locator('html')).toHaveClass(/dark/)
  } else {
    await expect(page.locator('html')).toHaveClass(/dark/)
    await page.getByRole('button', { name: 'Switch to light theme' }).click()
    await expect(page.locator('html')).not.toHaveClass(/dark/)
    await page.getByRole('button', { name: 'Switch to dark theme' }).click()
  }
  await page.reload()
  await expect(page.locator('html')).toHaveClass(/dark/)
  await page.screenshot({ path: 'test-results/dashboard-mobile-dark.png', fullPage: true })

  await page.getByRole('button', { name: 'Open navigation' }).click()
  const drawer = page.getByRole('dialog', { name: 'Primary navigation' })
  await expect(drawer).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(drawer).toBeHidden()
})
