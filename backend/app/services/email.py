"""Outbound email. Delivery is real only when SMTP is configured.

Without SMTP the application does not pretend to send mail: ``deliver`` returns
False, the API reports ``email_delivery: "not_configured"`` and email-dependent
workflows (password reset, verification) cannot complete. Message bodies and
tokens are never logged.
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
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

    def deliver(self, message: OutboundEmail) -> bool: ...


class UnconfiguredMailer:
    configured = False

    def deliver(self, message: OutboundEmail) -> bool:
        log.warning("Email delivery is not configured; a '%s' message was not sent", message.subject)
        return False


class SmtpMailer:
    configured = True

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

    def __init__(self) -> None:
        self.outbox: list[OutboundEmail] = []

    def deliver(self, message: OutboundEmail) -> bool:
        self.outbox.append(message)
        return True


def build_mailer(smtp: SmtpSettings | None) -> Mailer:
    return SmtpMailer(smtp) if smtp else UnconfiguredMailer()
