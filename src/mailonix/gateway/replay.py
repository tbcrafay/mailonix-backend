"""Replay client: kachi .eml ko SMTP se proxy tak bhejna, jaise bahar ka koi server bhejta (FR-1.2).

`scripts/replay_eml.py` isi ko chalata hai; aage WP10 ka evaluation runner bhi isi ko istemal karega.
"""

from __future__ import annotations

import smtplib
import ssl
import time
from dataclasses import dataclass
from email.parser import BytesHeaderParser
from email.utils import getaddresses, parseaddr


@dataclass(frozen=True)
class ReplayResult:
    ok: bool
    code: int | None        # proxy ka aakhri jawab (250 = qubool)
    message: str
    hold_ms: float          # DATA bhejne se "250" milne tak (proxy ne kitni der roka)
    mail_from: str
    rcpt_to: tuple[str, ...]


def envelope_from_headers(raw: bytes) -> tuple[str, tuple[str, ...]]:
    """Envelope na diya ho to email ke headers se: From -> MAIL FROM, To + Cc -> RCPT TO."""
    headers = BytesHeaderParser().parsebytes(raw)
    _, sender = parseaddr(str(headers.get("From", "")))
    rcpts = [a for _, a in getaddresses([str(v) for v in (headers.get_all("To", []) + headers.get_all("Cc", []))]) if a]
    return sender, tuple(dict.fromkeys(rcpts))


def send_eml(
    raw: bytes,
    *,
    host: str,
    port: int,
    mail_from: str | None = None,
    rcpt_to: tuple[str, ...] = (),
    client_ip: str | None = None,
    helo: str | None = None,
    timeout: float = 60.0,
    starttls: bool = False,
    tls_verify: bool = False,
) -> ReplayResult:
    """`starttls`: pehle TLS (B5, Tareeqa 1 ki rehearsal). `tls_verify` band = self-signed lab cert bhi chalega."""
    header_from, header_rcpts = envelope_from_headers(raw)
    sender = mail_from if mail_from is not None else header_from
    rcpts = tuple(rcpt_to) or header_rcpts
    if not rcpts:
        return ReplayResult(False, None, "koi recipient nahi (--to do)", 0.0, sender, ())

    try:
        # local_hostname dena zaroori: warna smtplib har dafa getfqdn() (DNS) karta hai, Windows par ~2 s
        with smtplib.SMTP(host, port, local_hostname=helo or "replay.mailonix.test", timeout=timeout) as smtp:
            smtp.ehlo()
            if starttls:
                ctx = ssl.create_default_context()
                if not tls_verify:
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                smtp.starttls(context=ctx)
                smtp.ehlo()
            if client_ip or helo:
                attrs = " ".join(f"{k}={v}" for k, v in (("ADDR", client_ip), ("HELO", helo)) if v)
                code, msg = smtp.docmd("XCLIENT", attrs)
                if code == 220:          # Postfix (B4 lab): XCLIENT ke baad naya greeting, dobara EHLO
                    smtp.ehlo()
                elif code != 250:
                    return ReplayResult(False, code, f"XCLIENT mana: {msg.decode(errors='replace')}", 0.0, sender, rcpts)
            smtp.mail(sender)
            replies = {r: smtp.rcpt(r) for r in rcpts}
            refused = {r: rep for r, rep in replies.items() if rep[0] not in (250, 251)}
            if len(refused) == len(rcpts):
                code, msg = next(iter(refused.values()))       # server ka asal jawab (maslan 550, 530)
                return ReplayResult(False, code, f"saare recipients mana ({msg.decode(errors='replace')}): "
                                    f"{list(refused)}", 0.0, sender, rcpts)
            start = time.perf_counter()
            code, msg = smtp.data(raw)
            hold_ms = (time.perf_counter() - start) * 1000
            return ReplayResult(code == 250, code, msg.decode(errors="replace"), hold_ms, sender, rcpts)
    except (OSError, smtplib.SMTPException) as exc:
        return ReplayResult(False, None, f"{type(exc).__name__}: {exc}", 0.0, sender, rcpts)
