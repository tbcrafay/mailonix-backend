"""Delivery adapter: faisle ke baad email aage bhejna (SRS FR-8.8). `DELIVERY` setting se chuna jata hai.

- `mailpit`: laptop par nakli inbox (http://localhost:8025). G1.4 mein asli mail server ka adapter yahan judega.
- Email ke upar do headers lagte hain (FR-8.7): `X-Mailonix-Score`, `X-Mailonix-Verdict`. Upar lagne wale headers
  DKIM signature nahi todte.
- Email ka andar ka hissa abhi BILKUL nahi badalta. Banner, links hatana, attachment alag karna WP5 ka kaam hai
  (ScanResult.remediations mein likha hota hai ke kya lagana hai).
- Sirf `action = deliver` par bheji jati hai. `quarantine`/`block` par yeh adapter bulaya hi nahi jata.
"""

from __future__ import annotations

import logging
import smtplib
from typing import Protocol

from mailonix.config import Settings
from mailonix.contracts import ParsedEmail, ScanResult

log = logging.getLogger("mailonix.delivery")


class Delivery(Protocol):
    def deliver(self, raw: bytes, parsed: ParsedEmail, result: ScanResult) -> None: ...


def with_verdict_headers(raw: bytes, result: ScanResult) -> bytes:
    score = "none" if result.score is None else f"{result.score:.1f}"
    top = (
        f"X-Mailonix-Score: {score}\r\n"
        f"X-Mailonix-Verdict: {result.verdict.value}\r\n"
        f"X-Mailonix-Scan-Id: {result.email_id}\r\n"
    ).encode("ascii")
    return top + raw


class MailpitDelivery:
    def __init__(self, host: str, port: int, helo_name: str) -> None:
        self.host, self.port, self.helo_name = host, port, helo_name

    def deliver(self, raw: bytes, parsed: ParsedEmail, result: ScanResult) -> None:
        recipients = list(parsed.envelope_to)
        if not recipients:
            raise ValueError("deliver ke liye koi recipient nahi")
        with smtplib.SMTP(self.host, self.port, local_hostname=self.helo_name, timeout=30) as smtp:
            smtp.sendmail(parsed.envelope_from or "", recipients, with_verdict_headers(raw, result))


def make_delivery(settings: Settings) -> Delivery:
    if settings.delivery == "mailpit":
        return MailpitDelivery(settings.mailpit_smtp_host, settings.mailpit_smtp_port, settings.smtp_hostname)
    raise NotImplementedError(f"DELIVERY={settings.delivery} abhi bana nahi (G1.4/S5). Abhi sirf 'mailpit'.")
