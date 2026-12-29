"""Delivery: faisle ke baad email SMTP par aage bhejna (SRS FR-8.8). B4 se ek hi aam class: `SmtpDelivery`.

Kahan bhejna hai, yeh settings batati hain, code nahi:
    DELIVERY=mailpit   laptop ka nakli inbox (MAILPIT_SMTP_HOST/PORT), TLS nahi
    DELIVERY=smtp      SMTP_RELAY_* (maslan company ka Postfix :10026; TLS none/starttls/ssl; login ikhtiyari)
    smtp_routes        company ka apna raasta (gateway/tenants.py RouteBook); ho to `.env` wale se pehle

Email ke upar headers lagte hain (FR-8.7), andar ka hissa nahi badalta (banner/links WP5 mein):
    Received: from <helo> ([ip]) by <SMTP_HOSTNAME> (Mailonix) with ESMTP id <scan id>; <waqt>
    X-Mailonix-Score, X-Mailonix-Verdict, X-Mailonix-Scan-Id
Upar lagne wale headers DKIM signature nahi todte. `Received:` se email ka safar saaf rehta hai (aur loop pakra jata hai).
Sirf `action = deliver` par bheji jati hai (RelayAction faisla karta hai).
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from datetime import datetime, timezone
from email.utils import format_datetime
from typing import Protocol

from mailonix.config import Settings
from mailonix.contracts import ParsedEmail, ScanResult

log = logging.getLogger("mailonix.delivery")


class Delivery(Protocol):
    def deliver(self, raw: bytes, parsed: ParsedEmail, result: ScanResult) -> None: ...


def received_header(parsed: ParsedEmail, result: ScanResult, by_host: str, now: datetime | None = None) -> str:
    helo = parsed.helo or "unknown"
    ip = f" ([{parsed.connecting_ip}])" if parsed.connecting_ip else ""
    when = format_datetime(now or datetime.now(timezone.utc))
    return f"Received: from {helo}{ip}\r\n\tby {by_host} (Mailonix) with ESMTP id {result.email_id};\r\n\t{when}\r\n"


def with_verdict_headers(raw: bytes, result: ScanResult) -> bytes:
    score = "none" if result.score is None else f"{result.score:.1f}"
    top = (
        f"X-Mailonix-Score: {score}\r\n"
        f"X-Mailonix-Verdict: {result.verdict.value}\r\n"
        f"X-Mailonix-Scan-Id: {result.email_id}\r\n"
    ).encode("ascii")
    return top + raw


class SmtpDelivery:
    def __init__(self, host: str, port: int, helo_name: str, tls: str = "none",
                 username: str | None = None, password: str | None = None, timeout: float = 30.0) -> None:
        if tls not in ("none", "starttls", "ssl"):
            raise ValueError(f"tls '{tls}' ghalat (none / starttls / ssl)")
        self.host, self.port, self.helo_name, self.tls = host, port, helo_name, tls
        self.username, self.password, self.timeout = username or None, password or None, timeout

    def __repr__(self) -> str:   # password kabhi log mein nahi
        return f"SmtpDelivery({self.host}:{self.port}, tls={self.tls}, login={'haan' if self.username else 'nahi'})"

    def message_bytes(self, raw: bytes, parsed: ParsedEmail, result: ScanResult) -> bytes:
        received = received_header(parsed, result, self.helo_name).encode("ascii", errors="replace")
        return received + with_verdict_headers(raw, result)

    def deliver(self, raw: bytes, parsed: ParsedEmail, result: ScanResult) -> None:
        recipients = list(parsed.envelope_to)
        if not recipients:
            raise ValueError("deliver ke liye koi recipient nahi")
        cls = smtplib.SMTP_SSL if self.tls == "ssl" else smtplib.SMTP
        kwargs = {"context": ssl.create_default_context()} if self.tls == "ssl" else {}
        with cls(self.host, self.port, local_hostname=self.helo_name, timeout=self.timeout, **kwargs) as smtp:
            if self.tls == "starttls":
                smtp.starttls(context=ssl.create_default_context())
            if self.username:
                smtp.login(self.username, self.password or "")
            smtp.sendmail(parsed.envelope_from or "", recipients, self.message_bytes(raw, parsed, result))


class MailpitDelivery(SmtpDelivery):
    """Purana naam (G1.3). Ab bas SmtpDelivery, TLS ke baghair."""

    def __init__(self, host: str, port: int, helo_name: str) -> None:
        super().__init__(host, port, helo_name)


def make_delivery(settings: Settings) -> SmtpDelivery:
    if settings.delivery == "mailpit":
        return SmtpDelivery(settings.mailpit_smtp_host, settings.mailpit_smtp_port, settings.smtp_hostname)
    return SmtpDelivery(settings.smtp_relay_host, settings.smtp_relay_port, settings.smtp_hostname,
                        settings.smtp_relay_tls, settings.smtp_relay_username, settings.smtp_relay_password)
