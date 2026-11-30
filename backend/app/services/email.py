"""Outbound email. Delivery is real only when SMTP is configured.

Without SMTP the application does not pretend to send mail: ``deliver`` returns
False, the API reports ``email_delivery: "not_configured"`` and email-dependent
workflows (password reset, verification) cannot complete. Message bodies and
tokens are never logged.

Development only: ``COURIER_DEV_OUTBOX_DIR`` writes each message as an ``.eml``
file into a local folder instead of sending it, so invitation, password-reset,
verification and notification flows can be exercised with no mail provider.
The API reports ``email_delivery: "dev_outbox"`` (never "sent") and settings
refuse the variable outside ``APP_ENV=development``.
"""
from __future__ import annotations

import logging
import smtplib
import ssl
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Protocol

from ..core.settings import SmtpSettings

log = logging.getLogger("courier.email")


@dataclass(frozen=True)
class OutboundEmail:
    to: str
    subject: str
    body: str


class Mailer(Protocol):
    configured: bool
    delivery_label: str          # reported after a successful deliver()

    def deliver(self, message: OutboundEmail) -> bool: ...


class UnconfiguredMailer:
    configured = False
    delivery_label = "not_configured"

    def deliver(self, message: OutboundEmail) -> bool:
        log.warning("Email delivery is not configured; a '%s' message was not sent", message.subject)
        return False


class SmtpMailer:
    configured = True
    delivery_label = "sent"

    def __init__(self, settings: SmtpSettings) -> None:
        self._settings = settings

    def deliver(self, message: OutboundEmail) -> bool:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self._settings.sender, message.to, message.subject
        msg.set_content(message.body)
        try:
            with smtplib.SMTP(self._settings.host, self._settings.port, timeout=10) as smtp:
                if self._settings.use_tls:
                    smtp.starttls(context=ssl.create_default_context())
                if self._settings.username:
                    smtp.login(self._settings.username, self._settings.password or "")
                smtp.send_message(msg)
            return True
        except (OSError, smtplib.SMTPException) as exc:
            log.error("SMTP delivery failed (%s)", type(exc).__name__)
            return False


class CapturingMailer:
    """Test double: records messages in memory. Never used outside tests."""
    configured = True
    delivery_label = "sent"

    def __init__(self) -> None:
        self.outbox: list[OutboundEmail] = []

    def deliver(self, message: OutboundEmail) -> bool:
        self.outbox.append(message)
        return True


class DevOutboxMailer:
    """Development-only stand-in for SMTP: one ``.eml`` file per message in a local folder.

    Nothing leaves the machine. The folder holds live one-time links (that is its
    purpose), so it must stay local and git-ignored; bodies are never logged.
    """
    configured = True
    delivery_label = "dev_outbox"

    def __init__(self, directory: "str | Path") -> None:
        self.directory = Path(directory)

    def deliver(self, message: OutboundEmail) -> bool:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = "no-reply@localhost", message.to, message.subject
        msg["X-Mini-Courier"] = "development outbox - not delivered"
        msg.set_content(message.body, cte="8bit")        # readable when the file is opened in an editor
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            name = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}-{uuid.uuid4().hex[:8]}.eml"
            (self.directory / name).write_bytes(bytes(msg))
        except OSError as exc:
            log.error("Development outbox write failed (%s)", type(exc).__name__)
            return False
        log.info("Email captured in the development outbox (not delivered): '%s'", message.subject)
        return True


def build_mailer(smtp: SmtpSettings | None, *, dev_outbox_dir: str | None = None) -> Mailer:
    if smtp:
        return SmtpMailer(smtp)
    if dev_outbox_dir:
        return DevOutboxMailer(dev_outbox_dir)
    return UnconfiguredMailer()


def email_status(mailer: Mailer) -> str:
    """Capability reported by the API: configured | dev_outbox | not_configured."""
    if not mailer.configured:
        return "not_configured"
    return "dev_outbox" if getattr(mailer, "delivery_label", "sent") == "dev_outbox" else "configured"


def delivery_result(mailer: Mailer, delivered: bool) -> str:
    """Outcome reported for one message: sent | dev_outbox | failed | not_configured."""
    if not mailer.configured:
        return "not_configured"
    return getattr(mailer, "delivery_label", "sent") if delivered else "failed"
