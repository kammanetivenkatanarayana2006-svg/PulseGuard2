import { describe, expect, it } from 'vitest'
import { buildNotificationSettingsPayload } from './notificationPayload'

const baseForm = {
  email_enabled: true,
  telegram_enabled: true,
  webhook_enabled: true,
  telegram_chat_id: '',
  telegram_bot_token: '',
  webhook_url: '',
}
const noClears = {
  telegram: false,
  telegramToken: false,
  webhook: false,
}

describe('buildNotificationSettingsPayload', () => {
  it('sends the supported channel flags and preserves explicit false values', () => {
    const payload = buildNotificationSettingsPayload({
      form: { ...baseForm, email_enabled: false, telegram_enabled: false, webhook_enabled: false },
      clears: noClears,
    })
    expect(payload).toEqual({
      email_enabled: false,
      telegram_enabled: false,
      webhook_enabled: false,
    })
  })

  it('never sends per-user SMTP fields (legacy/ignored for delivery)', () => {
    const form = {
      ...baseForm,
      smtp_host: 'smtp.example.com',
      smtp_port: '587',
      smtp_username: 'smtp-user',
      smtp_from: 'no-reply@example.com',
      smtp_use_tls: false,
      smtp_password: 'smtp-secret',
    }
    const payload = buildNotificationSettingsPayload({
      form,
      clears: { ...noClears, smtp: true, smtpPassword: true },
    })
    expect(payload).not.toHaveProperty('smtp')
  })

  it('keeps the telegram chat id and only sends a bot token when one is entered', () => {
    const payload = buildNotificationSettingsPayload({
      form: { ...baseForm, telegram_chat_id: '123', telegram_bot_token: '1234567890' },
      clears: noClears,
    })
    expect(payload.telegram).toEqual({ chat_id: '123', bot_token: '1234567890' })
  })

  it('does not submit a blank bot token', () => {
    const payload = buildNotificationSettingsPayload({
      form: { ...baseForm, telegram_chat_id: '123' },
      clears: noClears,
    })
    expect(payload.telegram).toEqual({ chat_id: '123' })
    expect(payload.telegram).not.toHaveProperty('bot_token')
  })

  it('sends an explicit null bot token when clearing the stored token', () => {
    const payload = buildNotificationSettingsPayload({
      form: { ...baseForm, telegram_chat_id: '123' },
      clears: { ...noClears, telegramToken: true },
    })
    expect(payload.telegram).toEqual({ chat_id: '123', bot_token: null })
  })

  it('clears the whole telegram config with null', () => {
    const payload = buildNotificationSettingsPayload({
      form: baseForm,
      clears: { ...noClears, telegram: true },
    })
    expect(payload.telegram).toBeNull()
  })

  it('sends the webhook url only when entered', () => {
    const withUrl = buildNotificationSettingsPayload({
      form: { ...baseForm, webhook_url: 'https://hooks.example.com/path' },
      clears: noClears,
    })
    expect(withUrl.webhook).toEqual({ url: 'https://hooks.example.com/path' })
    const withoutUrl = buildNotificationSettingsPayload({ form: baseForm, clears: noClears })
    expect(withoutUrl).not.toHaveProperty('webhook')
  })

  it('clears the webhook config with null', () => {
    const payload = buildNotificationSettingsPayload({
      form: baseForm,
      clears: { ...noClears, webhook: true },
    })
    expect(payload.webhook).toBeNull()
  })
})
