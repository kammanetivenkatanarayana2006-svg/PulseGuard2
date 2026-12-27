// Stage 8.1 - authentication and account management against the real isolated
// backend (WSL, pulseguard_docker_e2e_test) through the real React UI.
// No network interception: every request reaches the running backend.
import { execFileSync } from 'node:child_process'
import { expect, test } from '@playwright/test'

const RUN = String(Date.now())
const PASSWORD = `E2e-${RUN}-Aa1!`
const NEW_PASSWORD = `E2e-${RUN}-Bb2!`
const BACKEND_LOG = '/tmp/pulseguard-linux-e2e.log'
const OTP_INVALID_TEXT = 'That code is invalid or expired. Check the code, or request a new one.'
const EMAIL_INVALID_TEXT = 'That code is invalid or expired. Check the code, or request a new one.'

const OTP_ACCOUNT = { username: `s81otp_${RUN}`, email: `s81otp_${RUN}@example.com` }
const LIMIT_ACCOUNT = { username: `s81lim_${RUN}`, email: `s81lim_${RUN}@example.com` }
const PROFILE_ACCOUNT = { username: `s81prof_${RUN}`, email: `s81prof_${RUN}@example.com` }
const DELETE_ACCOUNT = { username: `s81del_${RUN}`, email: `s81del_${RUN}@example.com` }
const PROFILE_USERNAME_UPDATED = `${PROFILE_ACCOUNT.username}_upd`
const PROFILE_EMAIL_UPDATED = `s81prof_${RUN}_new@example.com`

function readLog() {
  return execFileSync('wsl.exe', ['-d', 'Ubuntu', 'cat', BACKEND_LOG], { encoding: 'utf8' })
}

async function waitForOtp(recipient, { afterCount = 0, timeoutMs = 30000 } = {}) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    const lines = readLog()
      .split(/\r?\n/)
      .filter((line) => line.includes('OTP console fallback:') && line.includes(`to=${recipient}`))
    const last = lines.length > afterCount ? lines[lines.length - 1] : null
    const match = last ? last.match(/code=(\d{6})/) : null
    if (match) return match[1]
    await new Promise((resolve) => setTimeout(resolve, 1000))
  }
  throw new Error(`OTP for ${recipient} not found in the isolated backend log`)
}

function otpLineCount(recipient) {
  return readLog()
    .split(/\r?\n/)
    .filter((line) => line.includes('OTP console fallback:') && line.includes(`to=${recipient}`)).length
}

function otpBoxes(page) {
  return page.getByRole('group', { name: 'One-time verification code' }).locator('input')
}

async function fillOtp(page, code) {
  const boxes = otpBoxes(page)
  await expect(boxes).toHaveCount(6)
  for (let index = 0; index < 6; index += 1) {
    await boxes.nth(index).fill(code[index])
  }
}

function wrongVariant(code) {
  return (code[0] === '9' ? '8' : '9') + code.slice(1)
}

// The isolated backend enforces a shared auth bucket (10 requests / 60 s per
// client). Pace auth-triggering actions so the suite stays below it instead of
// depending on retry timing.
const authEvents = []
async function paceAuth(page) {
  for (;;) {
    const now = Date.now()
    while (authEvents.length && now - authEvents[0] > 60_000) authEvents.shift()
    if (authEvents.length < 8) break
    await page.waitForTimeout(60_000 - (now - authEvents[0]) + 1_000)
  }
  authEvents.push(Date.now())
}

async function registerAccount(page, { username, email }) {
  await paceAuth(page)
  await page.goto('/register')
  await page.getByLabel('Username').fill(username)
  await page.getByLabel('Email').fill(email)
  await page.getByLabel('Password', { exact: true }).fill(PASSWORD)
  await page.getByRole('button', { name: 'Create account' }).click()
  await expect(page).toHaveURL(/\/login$/)
}

async function loginWithPassword(page, identifier, password) {
  await paceAuth(page)
  await page.goto('/login')
  await page.getByLabel('Username or email').fill(identifier)
  await page.getByLabel('Password', { exact: true }).fill(password)
  await page.getByRole('button', { name: 'Sign in' }).click()
}

async function logout(page) {
  await page.getByRole('button', { name: 'Log out' }).first().click()
  await expect(page).toHaveURL(/\/login$/)
}

test.describe.configure({ mode: 'serial' })

test.describe('Stage 8.1 real E2E - authentication and account management', () => {
  test('OTP login via console fallback: send, verify, session persists, logout', async ({ page }) => {
    await registerAccount(page, OTP_ACCOUNT)
    await page.goto('/login/otp')
    await page.locator('#otp-email').fill(OTP_ACCOUNT.email)
    await paceAuth(page)
    await page.getByRole('button', { name: 'Send verification code' }).click()
    await expect(page.getByRole('button', { name: /Resend in \d+s/ })).toBeVisible()
    const code = await waitForOtp(OTP_ACCOUNT.email)
    await fillOtp(page, code)
    await paceAuth(page)
    await page.getByRole('button', { name: 'Verify and sign in' }).click()
    await expect(page).toHaveURL(/\/dashboard$/)
    await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible()
    await page.reload()
    await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible()
    await logout(page)
  })

  test('OTP attempt limit: three wrong codes lock the pending code', async ({ page }) => {
    await registerAccount(page, LIMIT_ACCOUNT)
    await page.goto('/login/otp')
    await page.locator('#otp-email').fill(LIMIT_ACCOUNT.email)
    await paceAuth(page)
    await page.getByRole('button', { name: 'Send verification code' }).click()
    const code = await waitForOtp(LIMIT_ACCOUNT.email)
    for (let attempt = 1; attempt <= 3; attempt += 1) {
      await fillOtp(page, wrongVariant(code))
      await paceAuth(page)
      await page.getByRole('button', { name: 'Verify and sign in' }).click()
      await expect(page.getByText(OTP_INVALID_TEXT)).toBeVisible()
      await expect(page).not.toHaveURL(/\/dashboard$/)
    }
    await fillOtp(page, code)
    await paceAuth(page)
    await page.getByRole('button', { name: 'Verify and sign in' }).click()
    await expect(page.getByText(OTP_INVALID_TEXT)).toBeVisible()
    await expect(page).not.toHaveURL(/\/dashboard$/)
  })

  test('profile and status-page settings persist across reload', async ({ page }) => {
    await registerAccount(page, PROFILE_ACCOUNT)
    await loginWithPassword(page, PROFILE_ACCOUNT.username, PASSWORD)
    await expect(page).toHaveURL(/\/dashboard$/)
    await page.goto('/settings')
    await page.locator('#profile-username').fill(PROFILE_USERNAME_UPDATED)
    await page.getByRole('button', { name: 'Save profile' }).click()
    await expect(page.getByText('Profile updated.')).toBeVisible()
    // Controlled checkbox updated by an async PUT: click once and wait for the
    // resulting state instead of check()'s click-until-checked retry loop.
    await page.getByRole('checkbox').click()
    await expect(page.getByRole('checkbox')).toBeChecked()
    await expect(page.getByText('Public status page enabled')).toBeVisible()
    await page.reload()
    await expect(page.locator('#profile-username')).toHaveValue(PROFILE_USERNAME_UPDATED)
    await expect(page.getByRole('checkbox')).toBeChecked()
  })

  test('password change signs out the current and the other session', async ({ page, browser }) => {
    await loginWithPassword(page, PROFILE_USERNAME_UPDATED, PASSWORD)
    await expect(page).toHaveURL(/\/dashboard$/)
    const secondContext = await browser.newContext({ baseURL: 'http://127.0.0.1:5174' })
    const secondPage = await secondContext.newPage()
    await loginWithPassword(secondPage, PROFILE_USERNAME_UPDATED, PASSWORD)
    await expect(secondPage).toHaveURL(/\/dashboard$/)

    await page.goto('/settings')
    await page.locator('#current-password').fill(PASSWORD)
    await page.locator('#new-password').fill(NEW_PASSWORD)
    await page.locator('#confirm-password').fill(NEW_PASSWORD)
    await paceAuth(page)
    await page.getByRole('button', { name: 'Change password' }).click()
    await expect(page).toHaveURL(/\/login$/)

    await secondPage.reload()
    await expect(secondPage).toHaveURL(/\/login$/)
    await secondContext.close()

    await loginWithPassword(page, PROFILE_USERNAME_UPDATED, PASSWORD)
    await expect(page).toHaveURL(/\/login$/)
    await expect(page.getByText(/invalid|incorrect|credentials/i)).toBeVisible()

    await loginWithPassword(page, PROFILE_USERNAME_UPDATED, NEW_PASSWORD)
    await expect(page).toHaveURL(/\/dashboard$/)
  })

  test('email change: wrong code rejected, verified code changes the login email', async ({ page }) => {
    await loginWithPassword(page, PROFILE_ACCOUNT.email, NEW_PASSWORD)
    await expect(page).toHaveURL(/\/dashboard$/)
    await page.goto('/settings')
    await page.locator('#new-email').fill(PROFILE_EMAIL_UPDATED)
    await paceAuth(page)
    await page.getByRole('button', { name: 'Send verification code' }).click()
    await expect(otpBoxes(page)).toHaveCount(6)
    const code = await waitForOtp(PROFILE_EMAIL_UPDATED)

    await fillOtp(page, wrongVariant(code))
    await paceAuth(page)
    await page.getByRole('button', { name: 'Verify and change email' }).click()
    await expect(page.getByText(EMAIL_INVALID_TEXT)).toBeVisible()
    await expect(page.getByText(PROFILE_ACCOUNT.email).first()).toBeVisible()

    await fillOtp(page, code)
    await paceAuth(page)
    await page.getByRole('button', { name: 'Verify and change email' }).click()
    await expect(page).toHaveURL(/\/login$/)

    await loginWithPassword(page, PROFILE_ACCOUNT.email, NEW_PASSWORD)
    await expect(page).toHaveURL(/\/login$/)
    await loginWithPassword(page, PROFILE_EMAIL_UPDATED, NEW_PASSWORD)
    await expect(page).toHaveURL(/\/dashboard$/)
  })

  test('disposable account deletion: confirmation flow removes the account', async ({ page }) => {
    await registerAccount(page, DELETE_ACCOUNT)
    await loginWithPassword(page, DELETE_ACCOUNT.username, PASSWORD)
    await expect(page).toHaveURL(/\/dashboard$/)
    await page.goto('/settings')
    await page.locator('#delete-password').fill(PASSWORD)
    await page.locator('#delete-confirmation').fill('DELETE')
    await paceAuth(page)
    await page.getByRole('button', { name: 'Delete my account permanently' }).click()
    await expect(page).toHaveURL(/\/login$/)

    await loginWithPassword(page, DELETE_ACCOUNT.email, PASSWORD)
    await expect(page).toHaveURL(/\/login$/)
    await expect(page.getByText(/invalid|incorrect|credentials/i)).toBeVisible()
  })

  test('expired email-change code is rejected and the email is unchanged', async ({ page }) => {
    test.setTimeout(420_000)
    const account = { username: `s81exp_${RUN}`, email: `s81exp_${RUN}@example.com` }
    await registerAccount(page, account)
    await loginWithPassword(page, account.username, PASSWORD)
    await expect(page).toHaveURL(/\/dashboard$/)
    await page.goto('/settings')
    const expiredEmail = `s81exp_${RUN}_new@example.com`
    const before = otpLineCount(expiredEmail)
    await page.locator('#new-email').fill(expiredEmail)
    await paceAuth(page)
    await page.getByRole('button', { name: 'Send verification code' }).click()
    const code = await waitForOtp(expiredEmail, { afterCount: before })
    await page.waitForTimeout(305_000)
    await fillOtp(page, code)
    await paceAuth(page)
    await page.getByRole('button', { name: 'Verify and change email' }).click()
    await expect(page.getByText(EMAIL_INVALID_TEXT)).toBeVisible()
    await expect(page.getByText(account.email).first()).toBeVisible()
  })
})
