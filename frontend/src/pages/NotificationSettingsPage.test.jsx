import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

const getNotificationSettings = vi.fn()
const updateNotificationSettings = vi.fn()

vi.mock('../api/endpoints', () => ({
  calls: {
    getNotificationSettings: (...args) => getNotificationSettings(...args),
    updateNotificationSettings: (...args) => updateNotificationSettings(...args),
  },
}))

import NotificationSettingsPage from './NotificationSettingsPage'

const defaultSettings = {
  email_enabled: true,
  telegram_enabled: true,
  webhook_enabled: true,
  system_email_configured: false,
  smtp: null,
  telegram: null,
  webhook: null,
}

const configuredSettings = {
  email_enabled: false,
  telegram_enabled: true,
  webhook_enabled: false,
  system_email_configured: true,
  smtp: {
    configured: false,
    host: null,
    port: null,
    username: null,
    from: null,
    use_tls: true,
    password_configured: false,
  },
  telegram: { configured: true, chat_id: '987654321' },
  webhook: { configured: true },
}

const legacySmtpSettings = {
  email_enabled: true,
  telegram_enabled: true,
  webhook_enabled: true,
  system_email_configured: true,
  smtp: {
    configured: true,
    host: 'smtp.example.com',
    port: 587,
    username: 'smtp-user',
    from: 'no-reply@example.com',
    use_tls: true,
    password_configured: true,
  },
  telegram: null,
  webhook: null,
}

function wrap(ui) {
  return render(<MemoryRouter>{ui}</MemoryRouter>)
}

function renderPage(initialEntries) {
  return render(
    <MemoryRouter initialEntries={initialEntries ? [initialEntries] : undefined}>
      <Routes>
        <Route path="/settings/notifications" element={<NotificationSettingsPage />} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('NotificationSettingsPage', () => {
  const user = userEvent.setup()

  beforeEach(() => {
    vi.clearAllMocks()
    getNotificationSettings.mockResolvedValue({ data: defaultSettings })
    updateNotificationSettings.mockResolvedValue({ data: defaultSettings })
  })

  it('does not present per-user SMTP controls and explains the system SMTP source', async () => {
    getNotificationSettings.mockResolvedValue({ data: defaultSettings })
    wrap(<NotificationSettingsPage />)
    expect(await screen.findByText('Channel enablement')).toBeInTheDocument()
    // Settings form cards use the restrained flat hover response (no lift).
    for (const heading of ['Channel enablement', 'Email', 'Telegram', 'Webhook']) {
      const section = screen.getByRole('heading', { name: heading }).closest('section')
      expect(section).toHaveClass('card', 'pg-hover-card', 'pg-hover-card--flat')
    }
    expect(screen.getByText(/centralized system SMTP configuration/)).toBeInTheDocument()
    expect(screen.getByText(/SYSTEM_SMTP_\*/)).toBeInTheDocument()
    expect(screen.getByText(/previously saved per-user SMTP values are legacy compatibility data, are ignored/i)).toBeInTheDocument()
    expect(screen.getByText('System email configured: no')).toBeInTheDocument()
    expect(screen.queryByLabelText(/SMTP host/i)).toBeNull()
    expect(screen.queryByLabelText(/SMTP port/i)).toBeNull()
    expect(screen.queryByLabelText(/SMTP username/i)).toBeNull()
    expect(screen.queryByLabelText(/SMTP password/i)).toBeNull()
    expect(screen.queryByLabelText(/Sender address/i)).toBeNull()
    expect(screen.queryByText(/Clear SMTP configuration/)).toBeNull()
    expect(screen.queryByText(/Clear stored SMTP password/)).toBeNull()
  })

  it('loads supported preferences and never populates secret inputs from the response', async () => {
    getNotificationSettings.mockResolvedValue({ data: configuredSettings })
    wrap(<NotificationSettingsPage />)
    await screen.findByText('Channel enablement')
    expect(screen.getByRole('checkbox', { name: 'Email notifications' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Telegram notifications' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Webhook notifications' })).not.toBeChecked()
    expect(screen.getByLabelText('Chat ID')).toHaveValue('987654321')
    expect(screen.getByLabelText('Bot token')).toHaveValue('')
    expect(screen.getByLabelText('Bot token')).toHaveAttribute('type', 'password')
    expect(screen.getByLabelText('Webhook URL')).toHaveValue('')
    expect(screen.getByLabelText('Webhook URL')).toHaveAttribute('type', 'password')
    expect(screen.getByText('Bot token configured: yes')).toBeInTheDocument()
    expect(screen.getByText('System email configured: yes')).toBeInTheDocument()
  })

  it('sends only supported fields in the update payload', async () => {
    getNotificationSettings.mockResolvedValue({ data: defaultSettings })
    updateNotificationSettings.mockResolvedValue({ data: defaultSettings })
    wrap(<NotificationSettingsPage />)
    await screen.findByText('Channel enablement')
    await user.type(screen.getByLabelText('Webhook URL'), 'https://hooks.example.com/path')
    await user.click(screen.getByRole('checkbox', { name: 'Email notifications' }))
    await user.click(screen.getByRole('button', { name: /Save settings/ }))
    await waitFor(() => expect(updateNotificationSettings).toHaveBeenCalledTimes(1))
    const payload = updateNotificationSettings.mock.calls[0][0]
    expect(payload).toEqual({
      email_enabled: false,
      telegram_enabled: true,
      webhook_enabled: true,
      webhook: { url: 'https://hooks.example.com/path' },
    })
    expect(payload).not.toHaveProperty('smtp')
  })

  it('preserves explicit false channel flags', async () => {
    getNotificationSettings.mockResolvedValue({ data: defaultSettings })
    updateNotificationSettings.mockResolvedValue({ data: defaultSettings })
    wrap(<NotificationSettingsPage />)
    await screen.findByText('Channel enablement')
    await user.click(screen.getByRole('checkbox', { name: 'Email notifications' }))
    await user.click(screen.getByRole('button', { name: /Save settings/ }))
    await waitFor(() => expect(updateNotificationSettings).toHaveBeenCalledTimes(1))
    const payload = updateNotificationSettings.mock.calls[0][0]
    expect(payload.email_enabled).toBe(false)
    expect(payload.telegram_enabled).toBe(true)
  })

  it('does not submit a blank bot token', async () => {
    getNotificationSettings.mockResolvedValue({ data: defaultSettings })
    updateNotificationSettings.mockResolvedValue({ data: defaultSettings })
    wrap(<NotificationSettingsPage />)
    await screen.findByText('Channel enablement')
    await user.type(screen.getByLabelText('Chat ID'), '123')
    await user.click(screen.getByRole('button', { name: /Save settings/ }))
    await waitFor(() => expect(updateNotificationSettings).toHaveBeenCalledTimes(1))
    const payload = updateNotificationSettings.mock.calls[0][0]
    expect(payload.telegram).toEqual({ chat_id: '123' })
    expect(payload.telegram).not.toHaveProperty('bot_token')
  })

  it('shows a confirmation only for successful saves', async () => {
    getNotificationSettings.mockResolvedValue({ data: defaultSettings })
    updateNotificationSettings.mockResolvedValue({ data: defaultSettings })
    wrap(<NotificationSettingsPage />)
    await screen.findByText('Channel enablement')
    await user.click(screen.getByRole('button', { name: /Save settings/ }))
    expect(await screen.findByText('Notification settings saved.')).toBeInTheDocument()
  })

  it('preserves unsaved changes when the save fails', async () => {
    getNotificationSettings.mockResolvedValue({ data: defaultSettings })
    updateNotificationSettings.mockRejectedValue({
      response: { status: 500, data: { error: { code: 'internal_error', message: 'Save failed' } } },
    })
    wrap(<NotificationSettingsPage />)
    await screen.findByText('Channel enablement')
    await user.type(screen.getByLabelText('Bot token'), 'test-bot-token')
    await user.type(screen.getByLabelText('Webhook URL'), 'https://hooks.example.com/path')
    await user.click(screen.getByRole('button', { name: /Save settings/ }))
    expect(await screen.findByText('Save failed')).toBeInTheDocument()
    expect(screen.getByLabelText('Bot token')).toHaveValue('test-bot-token')
    expect(screen.getByLabelText('Webhook URL')).toHaveValue('https://hooks.example.com/path')
  })

  it('handles a legacy settings fixture without exposing legacy smtp values in the form', async () => {
    getNotificationSettings.mockResolvedValue({ data: legacySmtpSettings })
    wrap(<NotificationSettingsPage />)
    await screen.findByText('Channel enablement')
    expect(screen.queryByLabelText(/SMTP host/i)).toBeNull()
    expect(screen.queryByDisplayValue('smtp.example.com')).toBeNull()
    expect(screen.queryByDisplayValue('smtp-user')).toBeNull()
    expect(screen.getByText('System email configured: yes')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /Save settings/ }))
    await waitFor(() => expect(updateNotificationSettings).toHaveBeenCalledTimes(1))
    expect(updateNotificationSettings.mock.calls[0][0]).not.toHaveProperty('smtp')
  })

  it('shows unknown system email availability for older API fixtures', async () => {
    const { system_email_configured: _omit, ...legacyFixture } = legacySmtpSettings
    getNotificationSettings.mockResolvedValue({ data: legacyFixture })
    wrap(<NotificationSettingsPage />)
    await screen.findByText('Channel enablement')
    expect(screen.getByText('System email configured: unknown')).toBeInTheDocument()
  })

  it('clears telegram and webhook secrets immediately after a successful save', async () => {
    getNotificationSettings.mockResolvedValue({ data: defaultSettings })
    updateNotificationSettings.mockResolvedValue({ data: defaultSettings })
    wrap(<NotificationSettingsPage />)
    await screen.findByText('Channel enablement')
    await user.type(screen.getByLabelText('Bot token'), 'test-bot-token')
    await user.type(screen.getByLabelText('Webhook URL'), 'https://hooks.example.com/path')
    await user.click(screen.getByRole('button', { name: /Save settings/ }))
    expect(await screen.findByText('Notification settings saved.')).toBeInTheDocument()
    expect(screen.getByLabelText('Bot token')).toHaveValue('')
    expect(screen.getByLabelText('Webhook URL')).toHaveValue('')

    await user.click(screen.getByRole('button', { name: /Save settings/ }))
    await waitFor(() => expect(updateNotificationSettings).toHaveBeenCalledTimes(2))
    expect(updateNotificationSettings.mock.calls[1][0]).not.toHaveProperty('telegram')
    expect(updateNotificationSettings.mock.calls[1][0]).not.toHaveProperty('webhook')
  })

  it('refresh failure after a successful save keeps confirmed settings and warns honestly', async () => {
    const refreshed = { ...defaultSettings, email_enabled: false, system_email_configured: true }
    getNotificationSettings.mockResolvedValueOnce({ data: defaultSettings })
    getNotificationSettings.mockRejectedValue({
      response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } } },
    })
    updateNotificationSettings.mockResolvedValue({ data: refreshed })
    wrap(<NotificationSettingsPage />)
    await screen.findByText('Channel enablement')
    await user.click(screen.getByRole('checkbox', { name: 'Email notifications' }))
    await user.click(screen.getByRole('button', { name: /Save settings/ }))
    expect(await screen.findByText(/Notification settings saved, but refreshing the latest state failed/)).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Email notifications' })).not.toBeChecked()
    expect(screen.getByText('System email configured: yes')).toBeInTheDocument()
    expect(screen.queryByText('Notification settings saved.')).toBeNull()
  })

  it('a conflict reload failure preserves current edits instead of fabricating settings', async () => {
    getNotificationSettings.mockResolvedValueOnce({ data: defaultSettings })
    getNotificationSettings.mockRejectedValue({
      response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } } },
    })
    updateNotificationSettings.mockRejectedValue({
      response: { status: 409, data: { error: { code: 'conflict', message: 'Notification settings were modified concurrently.' } } },
    })
    wrap(<NotificationSettingsPage />)
    await screen.findByText('Channel enablement')
    await user.type(screen.getByLabelText('Webhook URL'), 'https://hooks.example.com/path')
    await user.click(screen.getByRole('button', { name: /Save settings/ }))
    expect(await screen.findByText(/Reloading the latest settings failed; your current edits are preserved/)).toBeInTheDocument()
    expect(screen.getByLabelText('Webhook URL')).toHaveValue('https://hooks.example.com/path')
  })

  it('renders the settings route', async () => {
    getNotificationSettings.mockResolvedValue({ data: defaultSettings })
    renderPage('/settings/notifications')
    expect(await screen.findByRole('heading', { name: 'Notification settings' })).toBeInTheDocument()
  })

  it('shows a loading state while settings load', async () => {
    getNotificationSettings.mockReturnValue(new Promise(() => {}))
    wrap(<NotificationSettingsPage />)
    expect(await screen.findByText(/Loading notification settings…/)).toBeInTheDocument()
  })

  it('ignores a settings response that arrives after unmount', async () => {
    let resolveGet
    getNotificationSettings.mockImplementation(() => new Promise((resolve) => { resolveGet = resolve }))
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      const { unmount } = wrap(<NotificationSettingsPage />)
      await waitFor(() => expect(getNotificationSettings).toHaveBeenCalledTimes(1))
      unmount()
      resolveGet({ data: configuredSettings })
      await Promise.resolve()
      expect(screen.queryByText('Channel enablement')).toBeNull()
      expect(errorSpy.mock.calls.some((args) => String(args[0]).includes('unmounted'))).toBe(false)
    } finally {
      errorSpy.mockRestore()
    }
  })

  it('shows an error state when loading settings fails', async () => {
    getNotificationSettings.mockRejectedValue({
      response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } } },
    })
    wrap(<NotificationSettingsPage />)
    expect(await screen.findByText('Database is unavailable.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
  })
})
