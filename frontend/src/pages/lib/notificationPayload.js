export function buildNotificationSettingsPayload({ form, clears }) {
  const payload = {
    email_enabled: form.email_enabled,
    telegram_enabled: form.telegram_enabled,
    webhook_enabled: form.webhook_enabled,
  }

  // Per-user SMTP settings are legacy/optional compatibility data: the
  // backend schema still accepts them for API compatibility, but they are
  // never used for incident email delivery. The UI therefore never sends
  // SMTP fields; delivery email uses the centralized system SMTP.
  if (clears.telegram) {
    payload.telegram = null
  } else {
    const telegram = {}
    if (form.telegram_chat_id) telegram.chat_id = form.telegram_chat_id
    if (clears.telegramToken) telegram.bot_token = null
    else if (form.telegram_bot_token) telegram.bot_token = form.telegram_bot_token
    if (Object.keys(telegram).length) payload.telegram = telegram
  }

  if (clears.webhook) {
    payload.webhook = null
  } else if (form.webhook_url) {
    payload.webhook = { url: form.webhook_url }
  }

  return payload
}
