"""Gmail SMTP notifier (app-password auth)."""
from __future__ import annotations

import logging
import smtplib
from abc import ABC, abstractmethod
from email.message import EmailMessage

from flightfinder.config import Secrets
from flightfinder.notifiers.formatting import Message
from flightfinder.tls import ssl_context

log = logging.getLogger(__name__)

# Added to every subject so alerts are easy to filter in Gmail.
SUBJECT_PREFIX = "FlightFinder: "


def with_prefix(subject: str) -> str:
    return subject if subject.startswith(SUBJECT_PREFIX) else SUBJECT_PREFIX + subject


class Notifier(ABC):
    @abstractmethod
    def send(self, message: Message) -> None:
        """Deliver a message; raise on failure."""


class GmailNotifier(Notifier):
    HOST = "smtp.gmail.com"
    PORT = 465

    def __init__(self, secrets: Secrets, smtp_factory=None) -> None:
        secrets.require_email()
        self.sender = secrets.gmail_address or ""
        self.password = secrets.gmail_app_password or ""
        self.recipients = list(secrets.recipients)
        self._smtp_factory = smtp_factory

    def build(self, message: Message) -> EmailMessage:
        msg = EmailMessage()
        msg["Subject"] = with_prefix(message.subject)
        msg["From"] = self.sender
        msg["To"] = ", ".join(self.recipients)
        msg.set_content(message.text)
        msg.add_alternative(message.html, subtype="html")
        return msg

    def send(self, message: Message) -> None:
        msg = self.build(message)
        if self._smtp_factory:
            server = self._smtp_factory()
        else:
            server = smtplib.SMTP_SSL(self.HOST, self.PORT, context=ssl_context(), timeout=30)
        try:
            server.login(self.sender, self.password)
            server.send_message(msg)
        finally:
            try:
                server.quit()
            except Exception:  # noqa: BLE001
                pass
        log.info("sent email: %s", msg["Subject"])
