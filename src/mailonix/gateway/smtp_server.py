"""SMTP proxy: Mailonix ka darwaza (WP1, SRS FR-1.1). `aiosmtpd` par.

    python -m mailonix.gateway.smtp_server        (settings .env se; Ctrl+C se band)

Ek email ka safar yahan:
1. Sender connect karta hai: laptop par replay script, Tareeqa 2 mein company ka Postfix (content_filter),
   Tareeqa 1 mein asli internet.
2. RCPT: sirf ACCEPT_DOMAINS ke recipients (khaali = sab). Live mode mein recipient ka domain kisi company ka
   (`org_domains`, tasdeeq shuda) hona lazmi. Ghair domain = 550 (open relay nahi).
3. DATA: recipients companies mein baante jate hain (TenantResolver, gateway/tenants.py). Har company ka
   alag `IngestRequest` (alag email_id, alag scan, alag delivery) core ke darwaze (`IngestService`) ko.
4. **Hold:** sender ko jawab tab milta hai jab kaam khatam ho; koi email bina jaanch inbox tak nahi jati.
5. **Jawab** (B4, B5): 250 = qubool. 451 = aage nahi bhej sake ya andar kuch toota (SMTP_TEMPFAIL_ON_DELIVERY_ERROR):
   bhejne wala (Postfix) email apni qatar mein rakh kar baad mein dobara bhejta hai, gum nahi hoti.
   550 = block: SMTP_REJECT_MODE=auto mein jab email seedha internet se aaye (Tareeqa 1; company ke Postfix se
   aayi ho to quarantine, backscatter se bachao), ya reject mode mein hamesha.
   Tempfail band ho to pehle wala fail-open: andar kuch toote, phir bhi 250 aur log mein ERROR.

`process` = `ScanPipeline.run` (Processed: faisla + amal). Tests apna `process` de sakte hain.

TLS (B5, Tareeqa 1): cert diya ho (SMTP_TLS_CERT_FILE/KEY_FILE) to STARTTLS. SMTP_REQUIRE_STARTTLS = TLS ke
baghair RCPT par 530 (bharosemand relay par lagu nahi).

Asli bhejne wale ka IP/HELO (SPF ke liye zaroori), teen tareeqon se, is tarteeb mein:
- XCLIENT (sirf lab): replay script. Tabhi maana jata hai jab LAB_TRUST_XCLIENT=true AUR connection 127.0.0.1/::1 se.
- XFORWARD (Tareeqa 2): company ka Postfix batata hai email kis se aayi. Sirf XFORWARD_TRUSTED_IPS se maana
  jata hai, aur EHLO mein bhi sirf unhi ko bataya jata hai.
- Warna connection ka apna IP.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import logging.handlers
import queue
import re
import time
from datetime import datetime, timezone
from uuid import uuid4

from aiosmtpd.controller import Controller
from aiosmtpd.smtp import SMTP, Envelope, Session, syntax

from mailonix.addresses import domain_of
from mailonix.config import Settings, get_settings
from mailonix.contracts import ActionOutcome, Channel, ParsedEmail
from mailonix.gateway.actions import SMTP_NO_REJECT_REASON, SMTP_REJECT_ALLOWED, ActionRecord
from mailonix.gateway.ingest import IngestRequest, IngestService, ProcessFn, SeenFn
from mailonix.gateway.tenants import TenantResolver
from mailonix.gateway.tls import server_tls_context

log = logging.getLogger("mailonix.gateway")
_LOCAL_PEERS = {"127.0.0.1", "::1"}
_UNAVAILABLE = ("[UNAVAILABLE]", "[TEMPUNAVAIL]")
XFORWARD_ATTRS = ("NAME", "ADDR", "PROTO", "HELO", "SOURCE")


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


def _xtext_decode(value: str) -> str:
    """XFORWARD ki values xtext mein hoti hain (RFC 3461): +XX = hex byte."""
    return re.sub(r"\+([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), value)


def count_scan_headers(raw: bytes) -> int:
    """Headers (pehli khaali line tak) mein kitni dafa Mailonix scan kar chuka."""
    head = raw.split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0]
    return len(re.findall(rb"(?im)^x-mailonix-scan-id:", head))


def is_trusted(ip: str | None, networks: tuple) -> bool:
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    return any(addr in net for net in networks)


class MailonixSMTP(SMTP):
    """aiosmtpd ka SMTP, saath mein XCLIENT (sirf lab) aur XFORWARD (company ka Postfix) commands."""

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
            if value and value.upper() not in _UNAVAILABLE:
                attrs[key.upper()] = value
        self.session.xclient_addr = attrs.get("ADDR")     # type: ignore[attr-defined]
        self.session.xclient_helo = attrs.get("HELO")     # type: ignore[attr-defined]
        await self.push("250 2.0.0 XCLIENT OK")

    @syntax("XFORWARD attr=value [attr=value ...]")
    async def smtp_XFORWARD(self, arg: str) -> None:
        # Postfix har email (MAIL se pehle) yeh bhejta hai, kabhi kai lines mein. Sirf bharosemand IPs se.
        if not is_trusted(_peer_host(self.session), self.mailonix_handler.trusted_networks):
            await self.push("550 5.7.0 XFORWARD not allowed")
            return
        if self.envelope is not None and self.envelope.mail_from:
            await self.push("503 5.5.1 XFORWARD MAIL se pehle")
            return
        fields = getattr(self.session, "xforward", None) or {}
        for item in (arg or "").split():
            key, _, value = item.partition("=")
            key = key.upper()
            if key not in XFORWARD_ATTRS + ("PORT", "IDENT"):
                await self.push(f"501 5.5.4 XFORWARD: anjaan attribute {key}")
                return
            value = _xtext_decode(value)
            if value.upper() in _UNAVAILABLE:
                fields.pop(key, None)
                continue
            if key == "ADDR" and value.upper().startswith("IPV6:"):
                value = value[5:]
            fields[key] = value
        self.session.xforward = fields                    # type: ignore[attr-defined]
        await self.push("250 2.0.0 Ok")


class GatewayHandler:
    """`tenants` na diya jaye to sab email `SMTP_DEFAULT_ORG_ID` company ki (DB ke baghair; tests aur laptop).
    Asli chalne (`main`) mein DB wala TenantResolver."""

    def __init__(self, settings: Settings, process: ProcessFn = log_only, seen: SeenFn | None = None,
                 tenants: TenantResolver | None = None) -> None:
        self.settings = settings
        self.process = process
        self.ingest = IngestService(settings, process, seen)
        self.tenants = tenants or TenantResolver(settings, loader=lambda verified_only: {})
        self.trusted_networks = settings.xforward_trusted_networks

    async def handle_EHLO(self, server, session: Session, envelope: Envelope, hostname: str, responses: list[str]):
        session.host_name = hostname     # naya-style hook mein yeh hamein khud karna hota hai
        session.xforward = {}            # type: ignore[attr-defined]  naya EHLO = purani maloomat khatam
        if is_trusted(_peer_host(session), self.trusted_networks):
            responses.insert(len(responses) - 1, "250-XFORWARD " + " ".join(XFORWARD_ATTRS))
        return responses

    def via_relay(self, session: Session) -> bool:
        """Email company ke Postfix (bharosemand relay, Tareeqa 2) se aa rahi hai? Pehchaan connection ke IP se,
        XFORWARD aane se nahi (Postfix XFORWARD bhool jaye to bhi mehfooz taraf). Lab replay (XCLIENT) internet
        ka kirdar ada karta hai, is liye relay nahi."""
        if getattr(session, "xclient_addr", None):
            return False
        return is_trusted(_peer_host(session), self.trusted_networks)

    async def handle_RCPT(self, server, session: Session, envelope: Envelope, address: str, rcpt_options) -> str:
        if self.settings.smtp_require_starttls and session.ssl is None and not self.via_relay(session):
            log.warning("rcpt rejected (TLS ke baghair, SMTP_REQUIRE_STARTTLS): %s", _peer_host(session))
            return "530 5.7.0 Must issue a STARTTLS command first"
        allowed = self.settings.accept_domain_names
        if allowed and domain_of(address) not in allowed:
            log.warning("rcpt rejected (domain hamara nahi): %s", address)
            return "550 5.7.1 Relaying denied"
        if await asyncio.to_thread(self.tenants.org_for, address) is None:
            log.warning("rcpt rejected (domain kisi company ka nahi, live): %s", address)
            return "550 5.7.1 Relaying denied"
        envelope.rcpt_tos.append(address)
        return "250 OK"

    def _sender(self, session: Session) -> tuple[str | None, str | None, str]:
        """(ip, helo, kahan se pata chala) asli bhejne wale ka."""
        if getattr(session, "xclient_addr", None):
            return session.xclient_addr, getattr(session, "xclient_helo", None) or session.host_name, "xclient"
        xf = getattr(session, "xforward", None) or {}
        if xf.get("ADDR"):
            return xf["ADDR"], xf.get("HELO") or session.host_name, "xforward"
        return _peer_host(session), session.host_name, "peer"

    def _reject_decision(self, session: Session, companies: int) -> tuple[bool, str]:
        """Block par 550 de sakte hain? (haan/nahi, nahi ki wajah). D3 ka `auto` qaida."""
        mode = self.settings.smtp_reject_mode
        if mode == "quarantine":
            return False, "SMTP_REJECT_MODE=quarantine"
        if companies != 1:
            return False, "recipients kai companies ke: ek 550 sab ke liye nahi de sakte"
        if mode == "auto" and self.via_relay(session):
            return False, "company ke Postfix se aayi (after-queue): 550 = backscatter"
        return True, ""

    async def handle_DATA(self, server, session: Session, envelope: Envelope) -> str:
        started = time.perf_counter()
        received_at = datetime.now(timezone.utc)
        raw = envelope.original_content or (
            envelope.content if isinstance(envelope.content, bytes) else str(envelope.content or "").encode()
        )
        ip, helo, source = self._sender(session)
        session.xforward = {}            # type: ignore[attr-defined]  Postfix agli email par dobara bhejta hai

        hops = count_scan_headers(raw)
        if hops >= self.settings.smtp_max_hops:
            log.error("loop: email mein %d X-Mailonix-Scan-Id, chakkar laga hua hai (ip=%s). Postfix ka 10026 "
                      "raasta dekho (wahan content_filter band hona chahiye)", hops, ip)
            return "554 5.4.6 Mailonix: mail loop detected"

        groups, unknown = await asyncio.to_thread(self.tenants.split, envelope.rcpt_tos)
        if unknown:                      # RCPT par hi rok chuke; yahan sirf hifazat
            log.warning("recipients ki company nahi mili, chhod diye: %s", unknown)
        allowed, why = self._reject_decision(session, len(groups))
        SMTP_REJECT_ALLOWED.set(allowed)
        SMTP_NO_REJECT_REASON.set(why)

        ids, broke, failed, rejected = [], False, False, False
        for org_id, rcpts in groups.items():
            email_id = uuid4()
            ids.append(str(email_id))
            try:
                out = await self.ingest.ingest(IngestRequest(
                    raw=raw, org_id=org_id, channel=Channel.SMTP,
                    envelope_from=(envelope.mail_from or "").strip("<>") or None,
                    envelope_to=tuple(rcpts), connecting_ip=ip, helo=helo,
                    email_id=email_id, received_at=received_at,
                ))
            except Exception:
                broke = True
                log.exception("email %s (company %s) par kaam toota, kachi copy data/raw/ mein", email_id, org_id)
                continue
            action = getattr(out.result, "action", None)      # Processed (pipeline.run) mein amal ka record
            if isinstance(action, ActionRecord):
                failed |= action.outcome is ActionOutcome.FAILED
                rejected |= action.detail.get("smtp_reply") == 550

        hold_ms = (time.perf_counter() - started) * 1000
        idtext = ",".join(ids)
        if (broke or failed) and self.settings.smtp_tempfail_on_delivery_error:
            log.warning("tempfail id=%s ip=%s (%s) hold_ms=%.1f: bhejne wala dobara bhejega",
                        idtext, ip, source, hold_ms)
            return f"451 4.3.0 Mailonix: abhi aage nahi bhej sake, baad mein dobara bhejein id={idtext}"
        if broke:
            log.error("fail-open: email qubool lekin kaam poora nahi hua id=%s", idtext)
        if rejected:
            log.info("rejected id=%s ip=%s (%s) hold_ms=%.1f", idtext, ip, source, hold_ms)
            return f"550 5.7.1 Mailonix: message rejected as unsafe id={idtext}"
        log.info("accepted id=%s bytes=%d companies=%d ip=%s (%s) %s hold_ms=%.1f",
                 idtext, len(raw), len(groups), ip, source, "tls" if session.ssl is not None else "plain", hold_ms)
        return f"250 2.0.0 OK id={idtext}"


class GatewayController(Controller):
    """aiosmtpd Controller jo hamara MailonixSMTP banata hai. Alag thread mein chalta hai."""

    def __init__(self, handler: GatewayHandler, settings: Settings) -> None:
        tls = server_tls_context(settings)          # cert na ho to None: STARTTLS bataya hi nahi jata
        self.tls_enabled = tls is not None
        super().__init__(
            handler,
            hostname=settings.smtp_listen_host,
            port=settings.smtp_listen_port,
            server_hostname=settings.smtp_hostname,   # warna har connection par getfqdn() (DNS, Windows par ~2 s)
            data_size_limit=settings.max_message_bytes,
            tls_context=tls,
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


def check_live_ready(settings: Settings, tenants: TenantResolver, routes=None) -> list[str]:
    """SMTP_MODE=live mein chalne se pehle hifazati jaanch (D2, D3). Khaali list = theek."""
    problems = []
    if not settings.smtp_tls_cert_file.strip() or not settings.smtp_tls_key_file.strip():
        problems.append("SMTP_TLS_CERT_FILE / SMTP_TLS_KEY_FILE nahi (internet par TLS lazmi) -> company ka cert do")
    if settings.lab_trust_xclient:
        problems.append("LAB_TRUST_XCLIENT=true hai (live mein koi bhi apna IP jhoota bata sakta hai) -> false karo")
    if not settings.xforward_trusted_networks:
        problems.append("XFORWARD_TRUSTED_IPS khaali hai -> company ke Postfix ka IP do")
    if tenants.domain_count() == 0:
        problems.append("koi tasdeeq shuda domain nahi (org_domains, verified) -> scripts/tenants.py se jodo")
    if settings.delivery == "mailpit":
        orgs = set(tenants.verified_orgs())
        missing = [o for o in orgs if routes is None or not routes.has_own_route(o)]
        if missing:
            problems.append(f"DELIVERY=mailpit (laptop ka nakli inbox) aur {len(missing)} company ka apna raasta nahi "
                            "-> tenants.py --route ya DELIVERY=smtp + SMTP_RELAY_*")
    return problems


def main() -> None:
    listener = _setup_logging()
    # aiosmtpd har SMTP command log karta hai; sirf masle dikhao taake hamari lines saaf parhi jayen
    logging.getLogger("mail.log").setLevel(logging.WARNING)
    settings = get_settings()
    from mailonix.gateway.pipeline import build_pipeline   # yahan import: config ghalat ho to saaf error yahin
    from mailonix.gateway.tenants import RouteBook
    from mailonix.vault import FernetVault

    tenants = TenantResolver(settings)
    if settings.smtp_mode == "live":
        problems = check_live_ready(settings, tenants, RouteBook(settings))
        if problems:
            for p in problems:
                log.error("SMTP_MODE=live, lekin: %s", p)
            listener.stop()
            raise SystemExit("live mode ki shartein poori nahi (upar dekho). Laptop par SMTP_MODE=rehearsal rakho.")
    vault = FernetVault(settings.encryption_key) if settings.encryption_key else None
    routes = RouteBook(settings, vault=vault)
    pipeline = build_pipeline(settings, routes=routes)
    log.info(
        "checks: %s | config: checks-%s.fusion-%s | check timeout %.1f s, scan timeout %.1f s",
        ", ".join(c.name for c in pipeline.orchestrator.checks), pipeline.checks_fingerprint,
        pipeline.fusion.fingerprint,
        settings.check_timeout_seconds, settings.scan_timeout_seconds,
    )
    handler = GatewayHandler(settings, process=pipeline.run, seen=pipeline.store.seen, tenants=tenants)
    controller = GatewayController(handler, settings)
    controller.start()
    log.info(
        "Mailonix SMTP proxy chal raha hai: %s:%s (%s) | mode: %s | tls: %s | raw: %s | xclient: %s | xforward: %s | "
        "accept_domains: %s | companies ke domains: %d | delivery: %r | block: %s | 451: %s",
        settings.smtp_listen_host, settings.smtp_listen_port, settings.smtp_hostname, settings.smtp_mode,
        ("on, lazmi" if settings.smtp_require_starttls else "on") if controller.tls_enabled else "off",
        settings.raw_dir, "on" if settings.lab_trust_xclient else "off",
        settings.xforward_trusted_ips or "-", ",".join(sorted(settings.accept_domain_names)) or "sab (laptop)",
        tenants.domain_count(), routes.default, settings.smtp_reject_mode,
        "on" if settings.smtp_tempfail_on_delivery_error else "off",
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
