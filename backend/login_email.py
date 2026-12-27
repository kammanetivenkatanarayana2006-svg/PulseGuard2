"""Post-authentication login notification emails (welcome / welcome back).

Every successful authentication (password login or verified email OTP)
schedules :func:`schedule_login_notification` as a FastAPI background
task. The task never raises into the request path and never changes the
authentication response: delivery failures are logged with a safe code
only (no recipient, body, token, code or exception text).

First-login detection is a single-document atomic claim on the user
record: ``first_login_at`` is set only when it is currently null or
missing (``{"first_login_at": None}`` matches both). Exactly one
concurrent authentication request can win that claim and send the
welcome email; every later successful login sends the welcome-back
email. The state lives in MongoDB, so it survives restarts and is never
derived from frontend state or process-local variables.

Delivery is additionally recorded in the ``login_notifications``
collection under a deterministic ``_id`` (``welcome:<user_id>`` or
``login:<user_id>:<event_id>``). A retried or duplicated task for the
same login event cannot claim that record again, so it cannot send
a second message.

Definitive SMTP failures (``smtp_error``: connection, STARTTLS,
authentication or server refusal before acceptance) are retried by a
bounded background worker registered on the existing scheduler:
persistent state, a fenced claim lease, at most four total attempts and
exponential backoff (60s, 240s, 960s, capped). Ambiguous outcomes
(``delivery_outcome_unknown`` or a timeout) are never retried
automatically because the server may already have accepted the message.
No retry can block or fail login.

Templates contain only public project facts and link to
``Settings.app_base_url`` (validated; local/private/loopback addresses
and plaintext HTTP are refused in production). No credentials, OTP
codes, tokens, IP addresses or login locations are ever included.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid, parseaddr
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit, urlunsplit

from fastapi import BackgroundTasks
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from backend.config import is_local_or_private_hostname
from backend.database import get_collection
from backend.mailer import MailDeliveryError, get_system_mailer

logger = logging.getLogger(__name__)

WELCOME_SUBJECT = "Welcome to PulseGuard — Your Monitoring Platform Starts Here!"
WELCOME_BACK_SUBJECT = "Welcome Back to PulseGuard!"
LOGIN_EMAIL_TIMEOUT_SECONDS = 12.0
LOGIN_NOTIFICATIONS_COLLECTION = "login_notifications"

# Bounded persistent retry for definitive (non-accepted) SMTP failures.
LOGIN_EMAIL_MAX_ATTEMPTS = 4
LOGIN_EMAIL_RETRY_BASE_SECONDS = 60
LOGIN_EMAIL_RETRY_MAX_SECONDS = 3600
LOGIN_EMAIL_RETRY_LEASE_SECONDS = 60
LOGIN_EMAIL_RETRY_POLL_SECONDS = 60
LOGIN_EMAIL_RETRY_BATCH_SIZE = 10
LOGIN_EMAIL_RETRY_JOB_ID = "login_email_retry"

KIND_WELCOME = "welcome"
KIND_WELCOME_BACK = "welcome_back"

_RETRYABLE_ERROR_CODE = "smtp_error"
_RECIPIENT_PATTERN = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)

# Only implemented PulseGuard capabilities are described here. Guarded
# remediation is worded as dry-run-first and approval-gated; predictive or
# AIOps copy stays statistical/explainable rather than claiming root cause.
_WELCOME_FEATURES: tuple[tuple[str, str], ...] = (
    (
        "Real-time monitoring",
        "Watch service availability, response times, status codes and content "
        "assertions on the check schedules you choose.",
    ),
    (
        "Incidents & notifications",
        "Failed checks open and track incidents automatically, with email, "
        "Telegram and webhook alerts plus a delivery history.",
    ),
    (
        "Dashboard & analytics",
        "Review uptime, latency trends, endpoint health and daily uptime "
        "history for every monitor in one workspace.",
    ),
    (
        "AIOps insights",
        "Explainable, statistics-based anomaly detection, baselines and "
        "correlations highlight unusual behaviour early.",
    ),
    (
        "SLA & remediation",
        "Track uptime targets, error budgets, Apdex and MTTR, and automate "
        "approval-gated recovery steps that stay in dry-run until enabled.",
    ),
    (
        "Agent telemetry & security",
        "Ingest CPU, memory, disk and network samples from the PulseGuard "
        "agent, and review SSL and security-audit history per monitor.",
    ),
)

_WELCOME_STEPS: tuple[tuple[str, str], ...] = (
    (
        "Add your first monitor",
        "Register an endpoint, choose its check interval and define what a "
        "healthy response looks like.",
    ),
    (
        "Connect notifications",
        "Enable email, Telegram or webhook delivery so the right people hear "
        "about downtime and recovery.",
    ),
    (
        "Explore your insights",
        "Open the dashboard for uptime and latency, then visit AIOps and SLA "
        "views for deeper trends.",
    ),
    (
        "Review your account",
        "Keep your profile and password current and decide whether your "
        "status page is public.",
    ),
)

_WELCOME_BACK_FEATURES: tuple[tuple[str, str], ...] = (
    (
        "Monitor services",
        "Keep an eye on availability, latency and endpoint health across "
        "every service you track.",
    ),
    (
        "Investigate incidents",
        "Follow open and resolved incidents from the first failed check to "
        "recovery, with the context you need to act.",
    ),
    (
        "Explore AIOps insights",
        "Review anomalies, baselines, correlations and SLA trends to spot "
        "issues before they grow.",
    ),
)

_SECURITY_REMINDER = (
    "PulseGuard will never ask for your password or a verification code by "
    "email. This message was sent because someone signed in to your account. "
    "If that wasn't you, change your password right away and review your "
    "account settings."
)


def _safe_display_name(username: Any) -> str:
    """Return a single-line, length-bounded display name safe for greetings."""
    if not isinstance(username, str):
        return "there"
    cleaned = "".join(
        ch for ch in username if ch.isprintable() and ch not in "\r\n"
    ).strip()
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return "there"
    return cleaned[:80]


def _safe_recipient(email: Any) -> Optional[str]:
    """Validate the authenticated account's stored email address.

    Only the value from the user document is used; request bodies or
    headers can never choose the recipient. Addresses with control
    characters, whitespace, multiple addresses or header separators are
    rejected so header injection is impossible.
    """
    if not isinstance(email, str):
        return None
    candidate = email.strip().lower()
    if not candidate or len(candidate) > 254:
        return None
    if any(ch.isspace() or not ch.isprintable() for ch in candidate):
        return None
    if "\r" in candidate or "\n" in candidate or "," in candidate or ";" in candidate:
        return None
    if _RECIPIENT_PATTERN.fullmatch(candidate) is None:
        return None
    return candidate


def _safe_header_value(value: Any) -> Optional[str]:
    """Return a header-safe single-line value, or ``None``."""
    if not isinstance(value, str):
        return None
    if any(ch in "\r\n" for ch in value) or not value.strip():
        return None
    if any(not ch.isprintable() for ch in value):
        return None
    return value.strip()


def resolve_app_base_url(settings: Any) -> Optional[str]:
    """Return the validated application base URL, or ``None`` to fail safe.

    The URL comes only from ``Settings.app_base_url``. Blank, relative,
    non-HTTP(S), credential-bearing, query/fragment-bearing or malformed
    values are refused; loopback hosts are refused in production so no
    development URL can leak into a production email.
    """
    raw = getattr(settings, "app_base_url", None)
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if not value or len(value) > 2048:
        return None
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return None
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return None
    del port  # accessing .port above validates that any port is numeric
    if parsed.scheme not in {"http", "https"}:
        return None
    if not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.query or parsed.fragment:
        return None
    hostname = parsed.hostname.lower()
    if getattr(settings, "app_env", None) == "production":
        if parsed.scheme != "https" or is_local_or_private_hostname(hostname):
            return None
    normalized_path = parsed.path.rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc, normalized_path, "", ""))


def _features_html(features: Iterable[tuple[str, str]]) -> str:
    items = list(features)
    rows: list[str] = []
    for index in range(0, len(items), 2):
        pair = items[index : index + 2]
        cells: list[str] = []
        for title, body in pair:
            cells.append(
                '<td class="pg-col" width="50%" valign="top" '
                'style="width:50%;padding:0 0 12px 0;">'
                '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
                'border="0" style="background-color:#0f1b2d;border:1px solid #1e3a4f;'
                'border-radius:12px;">'
                '<tr><td style="padding:15px 16px 14px 16px;">'
                '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;'
                'line-height:20px;font-weight:700;color:#e6f6fb;padding:0 0 5px 0;">'
                f"{html.escape(title)}</div>"
                '<div style="font-family:Arial,Helvetica,sans-serif;font-size:13px;'
                'line-height:20px;color:#a9bfd0;">'
                f"{html.escape(body)}</div>"
                "</td></tr></table></td>"
            )
        if len(cells) == 1:
            cells.append(
                '<td class="pg-col" width="50%" valign="top" style="width:50%;'
                'padding:0 0 12px 0;">&nbsp;</td>'
            )
        rows.append(
            "<tr>"
            + cells[0]
            + '<td class="pg-gap" width="12" style="width:12px;font-size:0;'
            'line-height:0;">&nbsp;</td>'
            + cells[1]
            + "</tr>"
        )
    return "".join(rows)


def _steps_html(steps: Iterable[tuple[str, str]]) -> str:
    rows: list[str] = []
    for number, (title, body) in enumerate(steps, start=1):
        rows.append(
            "<tr>"
            '<td valign="top" width="30" style="width:30px;padding:0 0 12px 0;">'
            '<div style="width:24px;height:24px;line-height:24px;text-align:center;'
            "border-radius:12px;background-color:#0e3a4a;color:#67e8f9;"
            'font-family:Arial,Helvetica,sans-serif;font-size:12px;font-weight:700;">'
            f"{number}</div></td>"
            '<td valign="top" style="padding:0 0 12px 0;">'
            '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;'
            'line-height:20px;font-weight:700;color:#e6f6fb;padding:1px 0 3px 0;">'
            f"{html.escape(title)}</div>"
            '<div style="font-family:Arial,Helvetica,sans-serif;font-size:13px;'
            'line-height:20px;color:#a9bfd0;">'
            f"{html.escape(body)}</div>"
            "</td></tr>"
        )
    return "".join(rows)


def _render_html(
    *,
    subject: str,
    preheader: str,
    heading: str,
    display_name: str,
    lead: str,
    intro: str,
    features: Iterable[tuple[str, str]],
    features_label: str,
    steps: Optional[Iterable[tuple[str, str]]] = None,
    cta_label: str,
    cta_url: str,
    year: int,
) -> str:
    escaped_name = html.escape(display_name)
    escaped_url = html.escape(cta_url, quote=True)
    steps_section = ""
    if steps is not None:
        steps_section = (
            '<tr><td class="pg-body" style="padding:6px 30px 0 30px;">'
            '<div style="font-family:Arial,Helvetica,sans-serif;font-size:12px;'
            'line-height:18px;letter-spacing:1.2px;text-transform:uppercase;'
            'font-weight:700;color:#67e8f9;padding:0 0 10px 0;">Getting started</div>'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            'border="0">'
            f"{_steps_html(steps)}"
            "</table></td></tr>"
        )
    return (
        "<!DOCTYPE html>"
        '<html lang="en">'
        "<head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="dark light">'
        '<meta name="supported-color-schemes" content="dark light">'
        f"<title>{html.escape(subject)}</title>"
        "<style>"
        "@media only screen and (max-width:480px){"
        ".pg-col{display:block!important;width:100%!important;}"
        ".pg-gap{display:none!important;width:0!important;}"
        ".pg-body{padding-left:18px!important;padding-right:18px!important;}"
        ".pg-header{padding:18px!important;}"
        ".pg-h1{font-size:24px!important;line-height:30px!important;}"
        ".pg-btn a{display:block!important;text-align:center!important;}"
        "}"
        "</style>"
        "</head>"
        '<body style="margin:0;padding:0;width:100%;background-color:#04060a;'
        '-webkit-text-size-adjust:100%;-ms-text-size-adjust:100%;">'
        '<div style="display:none;font-size:1px;line-height:1px;max-height:0;'
        'max-width:0;opacity:0;overflow:hidden;mso-hide:all;">'
        f"{html.escape(preheader)}</div>"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'border="0" style="background-color:#04060a;background-image:linear-gradient('
        '160deg,#04060a 0%,#071722 55%,#062633 100%);">'
        '<tr><td align="center" style="padding:26px 12px;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'border="0" style="max-width:600px;width:100%;background-color:#0b1220;'
        'border:1px solid #1e293b;border-radius:18px;">'
        # Brand header
        "<tr><td class=\"pg-header\" style=\"padding:22px 28px;background-color:#0e7490;"
        "background-image:linear-gradient(135deg,#0e7490 0%,#155e75 45%,#1d4ed8 100%);"
        "border-radius:17px 17px 0 0;\">"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
        "<tr>"
        '<td width="46" valign="middle" style="width:46px;">'
        '<div style="width:38px;height:38px;line-height:38px;text-align:center;'
        "border-radius:11px;background-color:#04060a;background-image:linear-gradient("
        "135deg,#0b1220 0%,#083344 100%);border:1px solid rgba(103,232,249,0.55);"
        "font-family:Arial,Helvetica,sans-serif;font-size:17px;font-weight:800;"
        'color:#67e8f9;">P</div></td>'
        '<td valign="middle" style="padding-left:12px;">'
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:20px;'
        'line-height:24px;font-weight:800;letter-spacing:0.2px;color:#04060a;">'
        "PulseGuard</div>"
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:11px;'
        'line-height:16px;letter-spacing:1.1px;text-transform:uppercase;'
        'color:#cffafe;padding-top:2px;">Monitor &middot; Detect &middot; Alert &middot; Recover</div>'
        "</td></tr></table></td></tr>"
        # Heading + intro
        '<tr><td class="pg-body" style="padding:30px 30px 4px 30px;">'
        '<h1 class="pg-h1" style="margin:0;font-family:Arial,Helvetica,sans-serif;'
        'font-size:28px;line-height:34px;font-weight:800;color:#f8fafc;">'
        f"{html.escape(heading)}</h1>"
        '<p style="margin:18px 0 0 0;font-family:Arial,Helvetica,sans-serif;'
        'font-size:15px;line-height:24px;color:#e2e8f0;">'
        f"Hi {escaped_name},</p>"
        '<p style="margin:12px 0 0 0;font-family:Arial,Helvetica,sans-serif;'
        'font-size:15px;line-height:24px;font-weight:700;color:#f1f5f9;">'
        f"{html.escape(lead)}</p>"
        '<p style="margin:10px 0 0 0;font-family:Arial,Helvetica,sans-serif;'
        'font-size:14px;line-height:23px;color:#b6c7d6;">'
        f"{html.escape(intro)}</p>"
        "</td></tr>"
        # Feature highlights
        '<tr><td class="pg-body" style="padding:24px 30px 0 30px;">'
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:12px;'
        'line-height:18px;letter-spacing:1.2px;text-transform:uppercase;'
        'font-weight:700;color:#67e8f9;padding:0 0 12px 0;">'
        f"{html.escape(features_label)}</div>"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'border="0">'
        f"{_features_html(features)}"
        "</table></td></tr>"
        f"{steps_section}"
        # CTA
        '<tr><td class="pg-body" align="center" style="padding:16px 30px 6px 30px;">'
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        'class="pg-btn" style="margin:0 auto;">'
        "<tr><td align=\"center\" style=\"border-radius:10px;background-color:#0891b2;"
        'background-image:linear-gradient(135deg,#0891b2 0%,#2563eb 100%);">'
        '<a href="' + escaped_url + '" target="_blank" rel="noopener noreferrer" '
        'style="display:inline-block;padding:13px 28px;font-family:Arial,Helvetica,'
        "sans-serif;font-size:15px;line-height:20px;font-weight:700;color:#ffffff;"
        'text-decoration:none;border-radius:10px;">'
        f"{html.escape(cta_label)}</a></td></tr></table>"
        '<p style="margin:14px 0 0 0;font-family:Arial,Helvetica,sans-serif;'
        'font-size:12px;line-height:18px;color:#8ea3b5;">'
        "Or open this link in your browser:<br>"
        f'<a href="{escaped_url}" target="_blank" rel="noopener noreferrer" '
        'style="color:#67e8f9;text-decoration:underline;word-break:break-all;">'
        f"{escaped_url}</a></p>"
        "</td></tr>"
        # Security reminder
        '<tr><td class="pg-body" style="padding:22px 30px 28px 30px;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'border="0" style="background-color:#0f1b2d;border-left:3px solid #22d3ee;'
        'border-radius:8px;">'
        '<tr><td style="padding:13px 15px;">'
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:12px;'
        'line-height:18px;font-weight:700;letter-spacing:0.6px;text-transform:uppercase;'
        'color:#a5f3fc;padding:0 0 4px 0;">Security reminder</div>'
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:12px;'
        'line-height:19px;color:#b6c7d6;">'
        f"{html.escape(_SECURITY_REMINDER)}</div>"
        "</td></tr></table></td></tr>"
        # Footer
        "<tr><td style=\"padding:18px 30px 22px 30px;border-top:1px solid #1e293b;"
        'border-radius:0 0 17px 17px;background-color:#080f1a;">'
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:12px;'
        'line-height:19px;color:#8ea3b5;text-align:center;">'
        "You received this email because you signed in to your PulseGuard account.<br>"
        f"&copy; {year} PulseGuard. All rights reserved.</div>"
        "</td></tr>"
        "</table></td></tr></table></body></html>"
    )


def _render_text(
    *,
    heading: str,
    display_name: str,
    lead: str,
    intro: str,
    features: Iterable[tuple[str, str]],
    features_label: str,
    steps: Optional[Iterable[tuple[str, str]]],
    cta_label: str,
    cta_url: str,
    year: int,
) -> str:
    lines: list[str] = [
        "PULSEGUARD",
        "Monitor · Detect · Alert · Recover",
        "",
        heading,
        "",
        f"Hi {display_name},",
        "",
        lead,
        "",
        intro,
        "",
        features_label.upper(),
    ]
    for title, body in features:
        lines.append(f"- {title}: {body}")
    if steps is not None:
        lines.extend(["", "GETTING STARTED"])
        for number, (title, body) in enumerate(steps, start=1):
            lines.append(f"{number}. {title}: {body}")
    lines.extend(
        [
            "",
            f"{cta_label}: {cta_url}",
            "",
            "SECURITY REMINDER",
            _SECURITY_REMINDER,
            "",
            "--",
            "You received this email because you signed in to your PulseGuard account.",
            f"© {year} PulseGuard. All rights reserved.",
        ]
    )
    return "\n".join(lines) + "\n"


def _year_for(now: Optional[datetime]) -> int:
    moment = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).year


def render_welcome_email(
    username: Any, base_url: str, *, now: Optional[datetime] = None
) -> tuple[str, str, str]:
    """Return ``(subject, html_body, text_body)`` for the first-login email."""
    display_name = _safe_display_name(username)
    year = _year_for(now)
    cta_url = f"{base_url.rstrip('/')}/dashboard"
    lead = "Welcome to PulseGuard!"
    intro = (
        "PulseGuard is your workspace for keeping services reliable and "
        "visible. It watches your endpoints and agents, turns what it finds "
        "into clear incidents and insights, and helps you respond with "
        "confidence."
    )
    return (
        WELCOME_SUBJECT,
        _render_html(
            subject=WELCOME_SUBJECT,
            preheader="Your PulseGuard monitoring workspace is ready — here is what you can do next.",
            heading="Welcome to PulseGuard!",
            display_name=display_name,
            lead=lead,
            intro=intro,
            features=_WELCOME_FEATURES,
            features_label="What PulseGuard helps you do",
            steps=_WELCOME_STEPS,
            cta_label="Open PulseGuard",
            cta_url=cta_url,
            year=year,
        ),
        _render_text(
            heading="Welcome to PulseGuard!",
            display_name=display_name,
            lead=lead,
            intro=intro,
            features=_WELCOME_FEATURES,
            features_label="What PulseGuard helps you do",
            steps=_WELCOME_STEPS,
            cta_label="Open PulseGuard",
            cta_url=cta_url,
            year=year,
        ),
    )


def render_welcome_back_email(
    username: Any, base_url: str, *, now: Optional[datetime] = None
) -> tuple[str, str, str]:
    """Return ``(subject, html_body, text_body)`` for a returning login."""
    display_name = _safe_display_name(username)
    year = _year_for(now)
    cta_url = f"{base_url.rstrip('/')}/dashboard"
    lead = "Welcome back to PulseGuard!"
    intro = (
        "Your monitoring workspace is ready whenever you are. Here is a quick "
        "reminder of what you can do today: monitor your services, investigate "
        "incidents, and explore AIOps insights."
    )
    return (
        WELCOME_BACK_SUBJECT,
        _render_html(
            subject=WELCOME_BACK_SUBJECT,
            preheader="You are back in PulseGuard — monitor services, investigate incidents and explore AIOps insights.",
            heading="Welcome back!",
            display_name=display_name,
            lead=lead,
            intro=intro,
            features=_WELCOME_BACK_FEATURES,
            features_label="Pick up where you left off",
            steps=None,
            cta_label="Open your dashboard",
            cta_url=cta_url,
            year=year,
        ),
        _render_text(
            heading="Welcome back!",
            display_name=display_name,
            lead=lead,
            intro=intro,
            features=_WELCOME_BACK_FEATURES,
            features_label="Pick up where you left off",
            steps=None,
            cta_label="Open your dashboard",
            cta_url=cta_url,
            year=year,
        ),
    )


def _message_id_domain(sender: str) -> Optional[str]:
    """Extract a safe ASCII domain for Message-ID from the sender header."""
    address = parseaddr(sender)[1]
    if "@" not in address:
        return None
    domain = address.rsplit("@", 1)[1].strip().lower()
    if not domain or len(domain) > 253:
        return None
    if re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", domain) is None:
        return None
    return domain


def _build_message(
    *,
    sender: str,
    recipient: str,
    subject: str,
    html_body: str,
    text_body: str,
    now: Optional[datetime] = None,
) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient
    # Deliverability headers: RFC 5322 Date and a unique Message-ID help
    # receiving providers classify the message as legitimate transactional
    # mail and prevent threading/deduplication surprises.
    moment = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    message["Date"] = format_datetime(moment)
    message["Message-ID"] = make_msgid(domain=_message_id_domain(sender))
    message["Auto-Submitted"] = "auto-generated"
    message["X-Auto-Response-Suppress"] = "All"
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    return message


def _resolve_mailer_and_sender(settings: Any, mailer: Any) -> tuple[Optional[Any], Optional[str]]:
    """Return an active delivery mailer and validated sender, or ``(None, None)``.

    Unavailable/console fallbacks are treated as "not configured" so login
    emails are neither logged to stdout nor recorded as retryable SMTP
    failures. The sender value is checked to be a single header-safe line.
    """
    try:
        active_mailer = mailer if mailer is not None else get_system_mailer(settings)
    except Exception:
        return None, None
    if active_mailer is None or getattr(active_mailer, "name", None) in {
        "unavailable",
        "console",
    }:
        return None, None
    if not callable(getattr(active_mailer, "send_message", None)):
        return None, None
    sender = _safe_header_value(getattr(active_mailer, "sender", None)) or _safe_header_value(
        getattr(settings, "system_smtp_from", None)
    )
    if sender is None:
        return None, None
    return active_mailer, sender


def retry_delay_seconds(attempts: int) -> int:
    """Bounded exponential backoff after a failed attempt count (>= 1)."""
    exponent = max(int(attempts) - 1, 0)
    delay = LOGIN_EMAIL_RETRY_BASE_SECONDS * (4**exponent)
    return int(min(delay, LOGIN_EMAIL_RETRY_MAX_SECONDS))


async def _deliver_login_notification(
    *,
    user_id: Any,
    settings: Any,
    users: Any,
    deliveries: Any,
    mailer: Any,
    event_id: Optional[str],
    now: Optional[datetime],
    timeout_seconds: float,
) -> Optional[str]:
    """Run one notification attempt; returns the claimed delivery key or None."""
    try:
        user = await users.find_one({"_id": user_id})
    except PyMongoError:
        logger.warning("Login notification skipped: account lookup unavailable.")
        return None
    if not isinstance(user, dict):
        # Account was deleted or no longer exists: nothing to notify.
        return None

    moment = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)

    # Validate recipient, application URL and mailer BEFORE claiming the
    # first-login marker. A misconfigured deployment must not silently burn
    # the account's only welcome email: the marker is only consumed once we
    # actually have everything needed to attempt delivery.
    try:
        recipient = _safe_recipient(user.get("email"))
    except Exception:
        recipient = None
    if recipient is None:
        logger.warning("Login notification skipped: no valid account email.")
        return None

    base_url = resolve_app_base_url(settings)
    if base_url is None:
        logger.warning("Login notification skipped: application base URL is not configured.")
        return None

    active_mailer, sender = _resolve_mailer_and_sender(settings, mailer)
    if active_mailer is None or sender is None:
        logger.warning("Login notification skipped: mailer is not configured.")
        return None

    # First-login detection: a single-document atomic claim. Missing and
    # explicit-null ``first_login_at`` both match, so legacy accounts are
    # handled safely and only one concurrent login can win the welcome.
    try:
        claim = await users.find_one_and_update(
            {"_id": user_id, "first_login_at": None},
            {"$set": {"first_login_at": moment}},
            return_document=ReturnDocument.AFTER,
        )
    except PyMongoError:
        logger.warning("Login notification skipped: first-login state unavailable.")
        return None
    kind = KIND_WELCOME if isinstance(claim, dict) else KIND_WELCOME_BACK

    render = render_welcome_email if kind == KIND_WELCOME else render_welcome_back_email
    subject, html_body, text_body = render(
        user.get("username"), base_url, now=moment
    )
    message = _build_message(
        sender=sender,
        recipient=recipient,
        subject=subject,
        html_body=html_body,
        text_body=text_body,
        now=moment,
    )

    suffix = event_id or secrets.token_hex(12)
    if kind == KIND_WELCOME:
        # Deterministic per account: concurrent first logins collapse to one.
        delivery_key = f"{KIND_WELCOME}:{user_id}"
    else:
        # Keyed only by the login event (not by kind) so a retried task for
        # the same login maps to the same record even if the account's
        # first-login state changed between attempts.
        delivery_key = f"login:{user_id}:{suffix}"
    # A retry for the same login event must be recognized even if the
    # first attempt was the welcome branch (different deterministic key).
    try:
        existing_event = await deliveries.find_one(
            {"user_id": user_id, "event_id": suffix}
        )
    except PyMongoError:
        logger.warning("Login notification skipped: delivery tracking unavailable; kind=%s", kind)
        return None
    if existing_event is not None:
        return None
    record = {
        "_id": delivery_key,
        "user_id": user_id,
        "event_id": suffix,
        "kind": kind,
        "status": "pending",
        "attempts": 1,
        "error": None,
        "created_at": moment,
        "sent_at": None,
        "completed_at": None,
        "last_attempt_at": None,
        "next_attempt_at": None,
        "lease_until": None,
    }
    try:
        claimed = await deliveries.update_one(
            {"_id": delivery_key},
            {"$setOnInsert": record},
            upsert=True,
        )
    except DuplicateKeyError:
        # Another attempt for the same notification won the race.
        return None
    except PyMongoError:
        # Without a delivery record we cannot guarantee deduplication, so
        # fail closed and do not send.
        logger.warning("Login notification skipped: delivery tracking unavailable; kind=%s", kind)
        return None
    if getattr(claimed, "upserted_id", None) is None:
        # Already claimed or delivered by a previous/duplicate attempt.
        return None

    status = "sent"
    error_code: Optional[str] = None
    sent_at: Optional[datetime] = None
    retryable = False
    try:
        await asyncio.wait_for(
            active_mailer.send_message(message), timeout=timeout_seconds
        )
        sent_at = datetime.now(timezone.utc)
        logger.info("Login notification email delivered; kind=%s", kind)
    except MailDeliveryError as exc:
        status = "failed"
        error_code = getattr(exc, "code", "email_delivery_failed") or "email_delivery_failed"
        retryable = error_code == _RETRYABLE_ERROR_CODE
        logger.warning("Login notification email delivery failed; kind=%s mailer_code=%s", kind, error_code)
    except asyncio.TimeoutError:
        status = "failed"
        error_code = "timeout"
        logger.warning("Login notification email delivery timed out; kind=%s", kind)
    except asyncio.CancelledError:
        # Ambiguous: the SMTP thread may still be dispatching. Record it as
        # unknown and never auto-retry so the user cannot get a duplicate.
        try:
            await deliveries.update_one(
                {"_id": delivery_key, "status": "pending"},
                {
                    "$set": {
                        "status": "failed",
                        "error": "delivery_outcome_unknown",
                        "sent_at": None,
                        "completed_at": datetime.now(timezone.utc),
                        "last_attempt_at": moment,
                        "next_attempt_at": None,
                        "lease_until": None,
                    }
                },
            )
        except PyMongoError:
            pass
        raise
    except Exception:
        status = "failed"
        error_code = "delivery_error"
        logger.warning("Login notification email delivery failed; kind=%s mailer_code=delivery_error", kind)

    finished_at = datetime.now(timezone.utc)
    next_attempt_at: Optional[datetime] = None
    if (
        status == "failed"
        and retryable
        and 1 < LOGIN_EMAIL_MAX_ATTEMPTS
    ):
        next_attempt_at = finished_at + timedelta(
            seconds=retry_delay_seconds(1)
        )
    try:
        await deliveries.update_one(
            {"_id": delivery_key, "status": "pending"},
            {
                "$set": {
                    "status": status,
                    "error": error_code,
                    "sent_at": sent_at,
                    "completed_at": finished_at,
                    "last_attempt_at": finished_at,
                    "next_attempt_at": next_attempt_at,
                    "lease_until": None,
                }
            },
        )
    except PyMongoError:
        # The message outcome is already known and must not be retried just
        # because bookkeeping failed; the claimed record still blocks duplicates.
        logger.warning("Login notification delivery state could not be recorded; kind=%s", kind)
    return delivery_key


async def _finalize_retry(
    deliveries: Any,
    record: dict[str, Any],
    *,
    status: str,
    error_code: Optional[str],
    sent_at: Optional[datetime],
    attempts: int,
    now: datetime,
    retryable: bool,
) -> None:
    next_attempt_at: Optional[datetime] = None
    if status == "failed" and retryable and attempts < LOGIN_EMAIL_MAX_ATTEMPTS:
        next_attempt_at = now + timedelta(seconds=retry_delay_seconds(attempts))
    try:
        await deliveries.update_one(
            {"_id": record.get("_id"), "status": "sending"},
            {
                "$set": {
                    "status": status,
                    "error": error_code,
                    "sent_at": sent_at,
                    "completed_at": now if next_attempt_at is None else None,
                    "last_attempt_at": now,
                    "next_attempt_at": next_attempt_at,
                    "lease_until": None,
                }
            },
        )
    except PyMongoError:
        logger.warning(
            "Login notification retry state could not be recorded; kind=%s",
            record.get("kind"),
        )


async def _retry_one(
    record: dict[str, Any],
    *,
    settings: Any,
    users: Any,
    deliveries: Any,
    mailer: Any,
    timeout_seconds: float,
    now: datetime,
) -> None:
    kind = KIND_WELCOME if record.get("kind") == KIND_WELCOME else KIND_WELCOME_BACK
    raw_attempts = record.get("attempts")
    attempts = raw_attempts if type(raw_attempts) is int and raw_attempts > 0 else 1

    try:
        user = await users.find_one({"_id": record.get("user_id")})
    except PyMongoError:
        await _finalize_retry(
            deliveries,
            record,
            status="failed",
            error_code="database_error",
            sent_at=None,
            attempts=attempts,
            now=now,
            retryable=True,
        )
        logger.warning("Login notification retry skipped: account lookup unavailable; kind=%s", kind)
        return
    if not isinstance(user, dict):
        await _finalize_retry(
            deliveries,
            record,
            status="failed",
            error_code="account_unavailable",
            sent_at=None,
            attempts=attempts,
            now=now,
            retryable=False,
        )
        return

    try:
        recipient = _safe_recipient(user.get("email"))
    except Exception:
        recipient = None
    if recipient is None:
        await _finalize_retry(
            deliveries,
            record,
            status="failed",
            error_code="recipient_unavailable",
            sent_at=None,
            attempts=attempts,
            now=now,
            retryable=False,
        )
        logger.warning("Login notification retry skipped: no valid account email; kind=%s", kind)
        return

    base_url = resolve_app_base_url(settings)
    if base_url is None:
        await _finalize_retry(
            deliveries,
            record,
            status="failed",
            error_code="app_base_url_unavailable",
            sent_at=None,
            attempts=attempts,
            now=now,
            retryable=True,
        )
        logger.warning(
            "Login notification retry skipped: application base URL is not configured; kind=%s",
            kind,
        )
        return

    active_mailer, sender = _resolve_mailer_and_sender(settings, mailer)
    if active_mailer is None or sender is None:
        await _finalize_retry(
            deliveries,
            record,
            status="failed",
            error_code="mailer_unavailable",
            sent_at=None,
            attempts=attempts,
            now=now,
            retryable=True,
        )
        logger.warning("Login notification retry skipped: mailer is not configured; kind=%s", kind)
        return

    render = render_welcome_email if kind == KIND_WELCOME else render_welcome_back_email
    subject, html_body, text_body = render(user.get("username"), base_url, now=now)
    message = _build_message(
        sender=sender,
        recipient=recipient,
        subject=subject,
        html_body=html_body,
        text_body=text_body,
        now=now,
    )

    status = "sent"
    error_code: Optional[str] = None
    sent_at: Optional[datetime] = None
    retryable = False
    try:
        await asyncio.wait_for(
            active_mailer.send_message(message), timeout=timeout_seconds
        )
        sent_at = datetime.now(timezone.utc)
        logger.info(
            "Login notification retry delivered; kind=%s attempts=%s", kind, attempts
        )
    except MailDeliveryError as exc:
        status = "failed"
        error_code = getattr(exc, "code", "email_delivery_failed") or "email_delivery_failed"
        retryable = error_code == _RETRYABLE_ERROR_CODE
        logger.warning(
            "Login notification retry delivery failed; kind=%s attempts=%s mailer_code=%s",
            kind,
            attempts,
            error_code,
        )
    except asyncio.TimeoutError:
        status = "failed"
        error_code = "timeout"
        logger.warning(
            "Login notification retry delivery timed out; kind=%s attempts=%s",
            kind,
            attempts,
        )
    except asyncio.CancelledError:
        # Cancellation during send is an ambiguous outcome; never retry.
        await _finalize_retry(
            deliveries,
            record,
            status="failed",
            error_code="delivery_outcome_unknown",
            sent_at=None,
            attempts=attempts,
            now=datetime.now(timezone.utc),
            retryable=False,
        )
        raise
    except Exception:
        status = "failed"
        error_code = "delivery_error"
        logger.warning(
            "Login notification retry delivery failed; kind=%s attempts=%s mailer_code=delivery_error",
            kind,
            attempts,
        )

    await _finalize_retry(
        deliveries,
        record,
        status=status,
        error_code=error_code,
        sent_at=sent_at,
        attempts=attempts,
        now=now,
        retryable=retryable,
    )


async def retry_failed_login_notifications(
    settings: Any,
    *,
    now: Optional[datetime] = None,
    mailer: Optional[Any] = None,
    users: Optional[Any] = None,
    deliveries: Optional[Any] = None,
    limit: int = LOGIN_EMAIL_RETRY_BATCH_SIZE,
    timeout_seconds: float = LOGIN_EMAIL_TIMEOUT_SECONDS,
) -> int:
    """Process due retryable login notifications; returns attempts made.

    Bounded persistent retries for definitive SMTP failures only. Each due
    record is claimed atomically with a lease so concurrent workers cannot
    deliver the same notification. Ambiguous outcomes (timeout / unknown)
    and stale in-flight claims are marked failed without resending. Never
    raises for operational failures and never touches authentication.
    """
    attempted = 0
    try:
        users_collection = users if users is not None else get_collection("users")
        deliveries_collection = (
            deliveries
            if deliveries is not None
            else get_collection(LOGIN_NOTIFICATIONS_COLLECTION)
        )
        base_now = now if isinstance(now, datetime) else datetime.now(timezone.utc)
        if base_now.tzinfo is None:
            base_now = base_now.replace(tzinfo=timezone.utc)

        # A crashed/cancelled worker leaves status="sending" with a lease.
        # Its SMTP outcome is unknown, so mark it terminal without resending.
        try:
            await deliveries_collection.update_many(
                {
                    "status": "sending",
                    "lease_until": {"$lte": base_now},
                },
                {
                    "$set": {
                        "status": "failed",
                        "error": "delivery_outcome_unknown",
                        "sent_at": None,
                        "completed_at": base_now,
                        "next_attempt_at": None,
                        "lease_until": None,
                    }
                },
            )
        except PyMongoError:
            logger.warning("Login notification retry cleanup unavailable.")
            return attempted

        for _ in range(max(int(limit), 0)):
            claim_now = (
                base_now
                if now is not None
                else datetime.now(timezone.utc)
            )
            try:
                record = await deliveries_collection.find_one_and_update(
                    {
                        "status": "failed",
                        "next_attempt_at": {"$lte": claim_now},
                        "attempts": {"$lt": LOGIN_EMAIL_MAX_ATTEMPTS},
                    },
                    {
                        "$set": {
                            "status": "sending",
                            "lease_until": claim_now
                            + timedelta(seconds=LOGIN_EMAIL_RETRY_LEASE_SECONDS),
                            "last_attempt_at": claim_now,
                        },
                        "$inc": {"attempts": 1},
                    },
                    sort=[("next_attempt_at", 1)],
                    return_document=ReturnDocument.AFTER,
                )
            except PyMongoError:
                logger.warning("Login notification retry claim unavailable.")
                break
            if not isinstance(record, dict):
                break
            attempted += 1
            await _retry_one(
                record,
                settings=settings,
                users=users_collection,
                deliveries=deliveries_collection,
                mailer=mailer,
                timeout_seconds=timeout_seconds,
                now=claim_now,
            )
        return attempted
    except asyncio.CancelledError:
        raise
    except Exception:
        # Safe log line only; no recipient, body, token or exception text.
        logger.warning("Login notification retry worker failed safely.")
        return attempted


async def register_login_email_retry_job(scheduler: Any, settings: Any) -> None:
    """Idempotently register the bounded retry poll on the scheduler."""
    if scheduler is None or not hasattr(scheduler, "add_job"):
        return
    job = scheduler.get_job(LOGIN_EMAIL_RETRY_JOB_ID) if hasattr(scheduler, "get_job") else None
    if job is None:
        scheduler.add_job(
            retry_failed_login_notifications,
            "interval",
            seconds=LOGIN_EMAIL_RETRY_POLL_SECONDS,
            id=LOGIN_EMAIL_RETRY_JOB_ID,
            args=[settings],
            replace_existing=False,
            max_instances=1,
            coalesce=True,
        )
        return
    trigger = getattr(job, "trigger", None)
    interval = getattr(trigger, "interval", None)
    if interval is not None and interval.total_seconds() != LOGIN_EMAIL_RETRY_POLL_SECONDS:
        scheduler.reschedule_job(
            LOGIN_EMAIL_RETRY_JOB_ID,
            trigger="interval",
            seconds=LOGIN_EMAIL_RETRY_POLL_SECONDS,
        )


async def send_login_notification(
    *,
    user_id: Any,
    settings: Any,
    users: Optional[Any] = None,
    deliveries: Optional[Any] = None,
    mailer: Optional[Any] = None,
    event_id: Optional[str] = None,
    now: Optional[datetime] = None,
    timeout_seconds: float = LOGIN_EMAIL_TIMEOUT_SECONDS,
) -> Optional[str]:
    """Send the first-login welcome or subsequent welcome-back email.

    This coroutine never raises for delivery, database or configuration
    problems: it returns the claimed delivery key on a delivery attempt, or
    ``None`` when skipped, deduplicated, or failed. Authentication callers
    run it as a background task after the token response is produced.
    """
    try:
        users_collection = users
        deliveries_collection = deliveries
        if users_collection is None or deliveries_collection is None:
            users_collection = users_collection or get_collection("users")
            deliveries_collection = deliveries_collection or get_collection(LOGIN_NOTIFICATIONS_COLLECTION)
        return await _deliver_login_notification(
            user_id=user_id,
            settings=settings,
            users=users_collection,
            deliveries=deliveries_collection,
            mailer=mailer,
            event_id=event_id,
            now=now,
            timeout_seconds=timeout_seconds,
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        # Strictly safe log line: no recipient, token, code or exception text.
        logger.warning("Login notification task failed safely.")
        return None


def schedule_login_notification(
    background_tasks: BackgroundTasks,
    *,
    user_id: Any,
    settings: Any,
    users: Any,
    deliveries: Any,
    event_id: Optional[str] = None,
) -> None:
    """Queue the login notification after the authentication response.

    Authentication routes call this only after credentials (or the OTP
    code) have been fully verified and the access token has been created.
    A fresh ``event_id`` identifies one successful login so an accidental
    re-run of that same task cannot send the welcome-back email twice.
    """
    background_tasks.add_task(
        send_login_notification,
        user_id=user_id,
        settings=settings,
        users=users,
        deliveries=deliveries,
        event_id=event_id or secrets.token_hex(16),
    )


__all__ = [
    "KIND_WELCOME",
    "KIND_WELCOME_BACK",
    "LOGIN_EMAIL_MAX_ATTEMPTS",
    "LOGIN_EMAIL_RETRY_BASE_SECONDS",
    "LOGIN_EMAIL_RETRY_JOB_ID",
    "LOGIN_EMAIL_RETRY_MAX_SECONDS",
    "LOGIN_EMAIL_RETRY_POLL_SECONDS",
    "LOGIN_EMAIL_TIMEOUT_SECONDS",
    "LOGIN_NOTIFICATIONS_COLLECTION",
    "WELCOME_BACK_SUBJECT",
    "WELCOME_SUBJECT",
    "register_login_email_retry_job",
    "render_welcome_back_email",
    "render_welcome_email",
    "resolve_app_base_url",
    "retry_delay_seconds",
    "retry_failed_login_notifications",
    "schedule_login_notification",
    "send_login_notification",
]
