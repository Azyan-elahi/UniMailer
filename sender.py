"""SMTP delivery with per-recipient messages and retry handling."""
from __future__ import annotations
import random
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Callable
from templating import RenderedEmail

class MailSender:
    def __init__(self, config: dict[str, str]):
        self.config = config

    def message(self, rendered: RenderedEmail, recipient_override: str | None = None) -> EmailMessage:
        cfg = self.config
        msg = EmailMessage()
        msg["To"] = recipient_override or rendered.recipient.email
        msg["From"] = f'{cfg.get("FROM_NAME", "")} <{cfg.get("FROM_EMAIL", cfg.get("SMTP_USER", ""))}>'
        msg["Subject"] = rendered.subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid()
        if cfg.get("REPLY_TO"):
            msg["Reply-To"] = cfg["REPLY_TO"]
        msg.set_content(rendered.text)
        msg.add_alternative(rendered.html, subtype="html")
        for raw in filter(None, (x.strip() for x in cfg.get("ATTACHMENTS", "").split(","))):
            path = Path(raw).expanduser()
            if not path.is_file():
                raise FileNotFoundError(f"Attachment not found: {path}")
            data = path.read_bytes()
            maintype, subtype = ("application", "octet-stream")
            if path.suffix.lower() == ".pdf":
                maintype, subtype = "application", "pdf"
            msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=path.name)
        return msg

    def _connect(self):
        host = self.config.get("SMTP_HOST", "smtp.gmail.com")
        port = int(self.config.get("SMTP_PORT", "587"))
        timeout = int(self.config.get("SMTP_TIMEOUT", "30"))
        security = self.config.get("SMTP_SECURITY", "starttls").lower()
        if security == "ssl":
            client = smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl.create_default_context())
        else:
            client = smtplib.SMTP(host, port, timeout=timeout)
            if security == "starttls":
                client.starttls(context=ssl.create_default_context())
        user, password = self.config.get("SMTP_USER"), self.config.get("SMTP_PASSWORD")
        if user and password:
            client.login(user, password)
        return client

    def send(self, rendered: RenderedEmail, recipient_override: str | None = None, attempts: int = 3) -> None:
        msg = self.message(rendered, recipient_override)
        for attempt in range(attempts):
            try:
                with self._connect() as client:
                    client.send_message(msg)
                return
            except (smtplib.SMTPServerDisconnected, TimeoutError, OSError, smtplib.SMTPException) as exc:
                code = getattr(exc, "smtp_code", None)
                permanent = isinstance(code, int) and code >= 500
                if permanent or attempt + 1 >= attempts:
                    raise
                time.sleep(2 ** attempt)

def deliver_batch(emails: list[RenderedEmail], sender: MailSender, storage, daily_cap: int, min_delay: float, max_delay: float, pause_requested: Callable[[], bool] = lambda: False) -> tuple[int, int]:
    sent = failed = 0
    for index, rendered in enumerate(emails):
        if pause_requested():
            break
        if storage.sent_today() >= daily_cap:
            break
        storage.record(rendered.recipient.email, rendered.recipient.university_name, "sending")
        try:
            sender.send(rendered)
            storage.record(rendered.recipient.email, rendered.recipient.university_name, "sent")
            sent += 1
        except (KeyboardInterrupt, SystemExit):
            storage.record(rendered.recipient.email, rendered.recipient.university_name, "pending", "Interrupted before completion; confirm before resuming")
            raise
        except Exception as exc:
            storage.record(rendered.recipient.email, rendered.recipient.university_name, "failed", str(exc))
            failed += 1
        if index + 1 < len(emails) and min_delay >= 0 and max_delay >= min_delay:
            time.sleep(random.uniform(min_delay, max_delay))
    return sent, failed
