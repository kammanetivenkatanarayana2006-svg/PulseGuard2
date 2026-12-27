import { expect, test } from '@playwright/test'

test('public status renders a visible monitor without private data', async ({ page }) => {
  await page.route(/\/status\/alice/, (route) => {
    if (route.request().resourceType() === 'document') return route.continue()
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        username: 'alice',
        window: '24h',
        monitors: [
          {
            id: '66a1b2c3d4e5f6a7b8c9d1234',
            name: 'Primary API',
            url: 'https://api.example.com/health',
            status: 'UP',
            uptime_percentage: 99.9,
            active_incidents: [],
            latest_recovery: null,
          },
        ],
      }),
    })
  })

  await page.goto('/status/alice')

  await expect(page.getByRole('heading', { name: 'alice' })).toBeVisible()
  await expect(page.getByText('All systems operational')).toBeVisible()
  await expect(page.getByText('Primary API')).toBeVisible()
  await expect(page.getByText('99.9%').first()).toBeVisible()
  await expect(page.getByText('alice@example.com')).toHaveCount(0)
  await expect(page.getByText('secret-token')).toHaveCount(0)
})

test('public status empty state does not disclose private configuration', async ({ page }) => {
  await page.route(/\/status\/alice/, (route) => {
    if (route.request().resourceType() === 'document') return route.continue()
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ username: 'alice', window: '24h', monitors: [] }),
    })
  })

  await page.goto('/status/alice')

  await expect(page.getByText('No public monitors are currently shared')).toBeVisible()
  await expect(page.getByText('Quiet on the public front')).toBeVisible()
})
