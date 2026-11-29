"""SMTP proxy: Mailonix ka darwaza (WP1, SRS FR-1.1). `aiosmtpd` par.

    python -m mailonix.gateway.smtp_server        (settings .env se; Ctrl+C se band)

Ek email ka safar yahan:
1. Sender connect karta hai (laptop par replay script, VPS par asli internet).
2. RCPT: sirf ACCEPT_DOMAINS ke recipients (khaali = sab). Ghair domain = 550 (open relay nahi).
3. DATA: email_id + received_at lagta hai, kachi email `data/raw/<email_id>.eml` mein save (FR-1.4),
   parse (`ParsedEmail`), phir `process(parsed)`.
4. **Hold:** sender ko "250" tab milta hai jab `process` khatam ho. Is dauran sender ka connection khula
   rehta hai, is liye koi email bina jaanch inbox tak nahi jati.
5. **Fail-open (FR-8.9):** andar kuch bhi toote, email phir bhi qubool ("250") aur log mein ERROR.
   Email kabhi gum nahi hoti.

`process` = `ScanPipeline` (G1.3): checks, fusion + policy, DB mein save, delivery ya quarantine.
Tests apna `process` de sakte hain; `log_only` sirf parse ka log (pipeline ke baghair).

XCLIENT (sirf lab): replay script asli bhejne wale ka IP/HELO bata sakti hai, taake SPF ko sahi IP mile.
Proxy isay tabhi maanta hai jab LAB_TRUST_XCLIENT=true ho AUR connection 127.0.0.1/::1 se ho.
"""

from __future__ import annotations

import asyncio
import logging
import logging.handlers
import queue
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from aiosmtpd.controller import Controller
from aiosmtpd.smtp import SMTP, Envelope, Session, syntax

from mailonix.addresses import domain_of
from mailonix.config import Settings, get_settings
from mailonix.contracts import ParsedEmail
from mailonix.gateway.parser import parse_email

log = logging.getLogger("mailonix.gateway")

ProcessFn = Callable[[ParsedEmail], Awaitable[None]]
_LOCAL_PEERS = {"127.0.0.1", "::1"}


async def log_only(parsed: ParsedEmail) -> None:
    """Sirf parse ka log, bina faisle ke (pipeline ke baghair proxy chalana ho to)."""
    log.info(
        "parsed id=%s from=%s to=%s subject=%r status=%s defects=%d links=%d attachments=%d ip=%s",
        parsed.email_id, parsed.from_addr, list(parsed.envelope_to), parsed.subject[:60],
        parsed.parse_status.value, len(parsed.parse_defects), len(parsed.links),
        len(parsed.attachments), parsed.connecting_ip,
    )


def _peer_host(session: Session) -> str | None:
    peer = session.peer
    if isinstance(peer, tuple) and peer:
        return str(peer[0])
    return str(peer) if peer else None


class MailonixSMTP(SMTP):
    """aiosmtpd ka SMTP, saath mein XCLIENT command (sirf lab ke liye)."""

    def __init__(self, handler: "GatewayHandler", **kwargs) -> None:
        super().__init__(handler, **kwargs)
        self.mailonix_handler = handler

    @syntax("XCLIENT ADDR=<ip> [HELO=<name>]")
    async def smtp_XCLIENT(self, arg: str) -> None:
        settings = self.mailonix_handler.settings
        peer = _peer_host(self.session)
        if not settings.lab_trust_xclient or peer not in _LOCAL_PEERS:
            await self.push("550 5.7.0 XCLIENT not allowed")
            return
        attrs = {}
        for item in (arg or "").split():
            key, _, value = item.partition("=")
            if value and value.upper() not in ("[UNAVAILABLE]", "[TEMPUNAVAIL]"):
                attrs[key.upper()] = value
        self.session.xclient_addr = attrs.get("ADDR")     # type: ignore[attr-defined]
        self.session.xclient_helo = attrs.get("HELO")     # type: ignore[attr-defined]
        await self.push("250 2.0.0 XCLIENT OK")


class GatewayHandler:
    def __init__(self, settings: Settings, process: ProcessFn = log_only) -> None:
        self.settings = settings
        self.process = process

    async def handle_RCPT(self, server, session: Session, envelope: Envelope, address: str, rcpt_options) -> str:
        allowed = self.settings.accept_domain_names
        if allowed and domain_of(address) not in allowed:
            log.warning("rcpt rejected (domain hamara nahi): %s", address)
            return "550 5.7.1 Relaying denied"
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server, session: Session, envelope: Envelope) -> str:
        started = time.perf_counter()
        email_id = uuid4()
        received_at = datetime.now(timezone.utc)
        raw = envelope.original_content or (
            envelope.content if isinstance(envelope.content, bytes) else str(envelope.content or "").encode()
        )
        try:
            raw_path = self._save_raw(email_id, raw)
            parsed = parse_email(
                raw,
                raw_path=str(raw_path),
                attachments_dir=self.settings.attachments_dir,
                email_id=email_id,
                received_at=received_at,
                connecting_ip=getattr(session, "xclient_addr", None) or _peer_host(session),
                helo=getattr(session, "xclient_helo", None) or session.host_name,
                envelope_from=(envelope.mail_from or "").strip("<>") or None,
                envelope_to=tuple(envelope.rcpt_tos),
            )
            await self.process(parsed)
        except Exception:
            # Fail-open: email qubool, masla log mein. (G1.3+: UNSCANNED banner + incident, FR-8.9)
            log.exception("email %s par kaam toota; fail-open, email qubool", email_id)
        hold_ms = (time.perf_counter() - started) * 1000
        log.info("accepted id=%s bytes=%d hold_ms=%.1f", email_id, len(raw), hold_ms)
        return f"250 2.0.0 OK id={email_id}"

    def _save_raw(self, email_id, raw: bytes) -> Path:
        raw_dir = self.settings.raw_dir
        raw_dir.mkdir(parents=True, exist_ok=True)
        path = raw_dir / f"{email_id}.eml"
        path.write_bytes(raw)
        return path


class GatewayController(Controller):
    """aiosmtpd Controller jo hamara MailonixSMTP banata hai. Alag thread mein chalta hai."""

    def __init__(self, handler: GatewayHandler, settings: Settings) -> None:
        super().__init__(
            handler,
            hostname=settings.smtp_listen_host,
            port=settings.smtp_listen_port,
            server_hostname=settings.smtp_hostname,   # warna har connection par getfqdn() (DNS, Windows par ~2 s)
            data_size_limit=settings.max_message_bytes,
        )

    def factory(self) -> SMTP:
        return MailonixSMTP(self.handler, **self.SMTP_kwargs)


def _setup_logging() -> logging.handlers.QueueListener:
    """Log ek qatar (queue) mein jata hai aur alag thread usay console par likhta hai.
    Is tarah console atak jaye (maslan Windows window par click) to bhi email ka hold nahi rukta."""
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log_queue: queue.Queue = queue.Queue(-1)
    root = logging.getLogger()
    root.handlers[:] = [logging.handlers.QueueHandler(log_queue)]
    root.setLevel(logging.INFO)
    listener = logging.handlers.QueueListener(log_queue, console, respect_handler_level=True)
    listener.start()
    return listener


def main() -> None:
    listener = _setup_logging()
    # aiosmtpd har SMTP command log karta hai; sirf masle dikhao taake hamari lines saaf parhi jayen
    logging.getLogger("mail.log").setLevel(logging.WARNING)
    settings = get_settings()
    from mailonix.gateway.pipeline import build_pipeline   # yahan import: config ghalat ho to saaf error yahin
    pipeline = build_pipeline(settings)
    log.info(
        "checks: %s | config: checks-%s.fusion-%s | check timeout %.1f s, scan timeout %.1f s",
        ", ".join(c.name for c in pipeline.orchestrator.checks), pipeline.checks_fingerprint,
        pipeline.fusion.fingerprint,
        settings.check_timeout_seconds, settings.scan_timeout_seconds,
    )
    controller = GatewayController(GatewayHandler(settings, process=pipeline), settings)
    controller.start()
    log.info(
        "Mailonix SMTP proxy chal raha hai: %s:%s (%s) | raw: %s | xclient: %s | accept_domains: %s | delivery: %s",
        settings.smtp_listen_host, settings.smtp_listen_port, settings.smtp_hostname, settings.raw_dir,
        "on" if settings.lab_trust_xclient else "off",
        ",".join(sorted(settings.accept_domain_names)) or "sab (laptop)", settings.delivery,
    )
    try:
        asyncio.run(_wait_forever())
    except KeyboardInterrupt:
        pass
    finally:
        controller.stop()
        log.info("band")
        listener.stop()


async def _wait_forever() -> None:
    while True:
        await asyncio.sleep(3600)


if __name__ == "__main__":
    main()
