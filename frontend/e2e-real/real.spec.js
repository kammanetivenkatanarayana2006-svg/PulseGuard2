import { expect, test } from '@playwright/test'

const password = 'password123'
let sequence = 0

function uniqueUsername(prefix = 'e2e') {
  sequence += 1
  return `${prefix}_${Date.now()}_${sequence}`
}

async function registerAndLogin(page, username) {
  await page.goto('/register')
  await page.getByLabel('Username').fill(username)
  await page.getByLabel('Email').fill(`${username}@example.com`)
  await page.getByLabel('Password', { exact: true }).fill(password)
  await page.getByRole('button', { name: 'Create account' }).click()
  await expect(page).toHaveURL(/\/login$/)

  await page.getByLabel('Username or email').fill(username)
  await page.getByLabel('Password', { exact: true }).fill(password)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page).toHaveURL(/\/dashboard$/)
  await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible()
}

async function logout(page) {
  await page.getByRole('button', { name: 'Log out' }).first().click()
  await expect(page).toHaveURL(/\/login$/)
}

test('Journey A: real backend registration, login, reload, logout', async ({ page }) => {
  const username = uniqueUsername()
  await registerAndLogin(page, username)

  await page.reload()
  await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible()

  await logout(page)
})

test('Journey B/C: monitor lifecycle and unauthenticated public status', async ({ page }) => {
  const username = uniqueUsername()
  const monitorName = `Monitor ${Date.now()}`
  await registerAndLogin(page, username)

  await page.goto('/monitors/new')
  await page.getByLabel('Monitor name').fill(monitorName)
  await page.getByLabel('Alert email').fill(`${username}@example.com`)
  await page.getByLabel('URL', { exact: true }).fill('https://example.com/')
  await page.getByRole('button', { name: 'Create monitor' }).click()

  await expect(page.getByRole('heading', { name: monitorName })).toBeVisible()
  const monitorUrl = new URL(page.url()).pathname

  // Exact match: the detail page also has an "Edit assertion" link.
  await page.getByRole('link', { name: 'Edit', exact: true }).click()
  const updatedName = `${monitorName} Updated`
  await page.getByLabel('Monitor name').fill(updatedName)
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page.getByRole('heading', { name: updatedName })).toBeVisible()

  await page.getByRole('button', { name: 'Pause' }).click()
  await expect(page.getByRole('button', { name: 'Resume' })).toBeVisible()
  await page.getByRole('button', { name: 'Resume' }).click()
  await expect(page.getByRole('button', { name: 'Pause' })).toBeVisible()

  await page.goto('/monitors')
  await expect(page.getByText(updatedName)).toBeVisible()

  await page.goto(`${monitorUrl}/edit`)
  await page.getByRole('button', { name: 'Delete monitor' }).click()
  await page.getByRole('alertdialog').getByRole('button', { name: 'Delete monitor' }).click()
  await expect(page).toHaveURL(/\/monitors$/)

  await logout(page)
  await page.goto(`/status/${username}`)
  await expect(page.getByText('No public monitors are currently shared')).toBeVisible()
  await expect(page.getByText(`${username}@example.com`)).toHaveCount(0)
})

test('Journey D: second user cannot access the first user monitor', async ({ page }) => {
  const firstUser = uniqueUsername()
  const monitorName = `Private ${Date.now()}`
  await registerAndLogin(page, firstUser)

  await page.goto('/monitors/new')
  await page.getByLabel('Monitor name').fill(monitorName)
  await page.getByLabel('Alert email').fill(`${firstUser}@example.com`)
  await page.getByLabel('URL', { exact: true }).fill('https://example.com/')
  await page.getByRole('button', { name: 'Create monitor' }).click()
  await expect(page.getByRole('heading', { name: monitorName })).toBeVisible()
  const monitorPath = new URL(page.url()).pathname
  await logout(page)

  const secondUser = uniqueUsername()
  await registerAndLogin(page, secondUser)
  await page.goto(monitorPath)

  await expect(page.getByText('Monitor not found.')).toBeVisible()
  await expect(page.getByText(monitorName)).toHaveCount(0)
})
