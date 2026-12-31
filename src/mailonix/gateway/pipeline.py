"""Pipeline: parse hui email ka poora faisla aur us par amal (G1.3). SMTP proxy har email par isay bulata hai.

    ParsedEmail -> orchestrator (checks) -> fusion + policy (ScanResult) -> DB -> action adapter -> DB (email_actions)

B2a: aage bhejne ka kaam ab "action adapter" karta hai (gateway/actions.py). SMTP ke liye `RelayAction`
(aaj Mailpit), Gmail ke liye B2b ka Gmail adapter. Pipeline ko raasta maloom nahi; adapter jo amal kare
woh `email_actions` mein likha jata hai.

B4: `run()` faisla aur amal dono lautata hai (`Processed`), taake SMTP darwaza amal dekh kar 250 / 451 / 550
de. `__call__` pehle ki tarah sirf ScanResult (tests aur purane bulane wale ke liye).

Hifazat (fail-open, SRS FR-8.9 / NFR-8):
- Poora scan `SCAN_TIMEOUT_SECONDS` se zyada le, ya andar kuch toote: verdict `unscanned`, policy ke mutabiq deliver.
- DB save toote: log mein ERROR, lekin email phir bhi deliver (email gum nahi hoti).
- Amal (delivery) toote: adapter FAILED record deta hai, log mein ERROR. Kachi email `data/raw/` mein mehfooz hai.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

from mailonix.checks import load_checks
from mailonix.config import Settings
from mailonix.contracts import ParsedEmail, ScanResult
from mailonix.gateway.actions import ActionAdapter, ActionRecord, RelayAction
from mailonix.gateway.delivery import Delivery, make_delivery
from mailonix.gateway.fusion import FusionConfig, build_scan_result, load_fusion_config, unscanned_result
from mailonix.gateway.orchestrator import Orchestrator
from mailonix.gateway.store import ScanStore, SqlScanStore

log = logging.getLogger("mailonix.pipeline")


@dataclass(frozen=True)
class Processed:
    """Ek email ka poora nateeja: faisla (ScanResult) aur us par kya amal hua (ActionRecord)."""

    result: ScanResult
    action: ActionRecord


@dataclass
class ScanPipeline:
    orchestrator: Orchestrator
    fusion: FusionConfig
    checks_fingerprint: str
    store: ScanStore
    action: ActionAdapter
    scan_timeout_seconds: float

    async def scan(self, parsed: ParsedEmail) -> ScanResult:
        """Sirf faisla (DB/delivery nahi). Tests aur evaluation (WP10) seedha isay bhi bula sakte hain."""
        start = time.perf_counter()
        try:
            signals = await asyncio.wait_for(self.orchestrator.run(parsed), timeout=self.scan_timeout_seconds)
            return build_scan_result(
                email_id=parsed.email_id, signals=signals, cfg=self.fusion,
                checks_fingerprint=self.checks_fingerprint,
                latency_ms=(time.perf_counter() - start) * 1000,
            )
        except asyncio.TimeoutError:
            why = f"scan {self.scan_timeout_seconds:g} s mein mukammal nahi hua"
            log.error("email %s: %s", parsed.email_id, why)
        except Exception as exc:
            why = f"scan toot gaya: {type(exc).__name__}: {exc}"
            log.exception("email %s: %s", parsed.email_id, why)
        return unscanned_result(
            email_id=parsed.email_id, cfg=self.fusion, checks_fingerprint=self.checks_fingerprint,
            latency_ms=(time.perf_counter() - start) * 1000, why=why,
        )

    async def __call__(self, parsed: ParsedEmail) -> ScanResult:
        return (await self.run(parsed)).result

    async def run(self, parsed: ParsedEmail) -> "Processed":
        """Poora kaam: scan, save, amal. Faisla aur amal ka record dono lautata hai (SMTP darwaze ko amal
        dekh kar 250/451/550 chunna hota hai, B4)."""
        result = await self.scan(parsed)

        # Har marhale ka waqt alag naapa jata hai, taake hold lamba ho to pata chale kahan gaya.
        t = time.perf_counter()
        try:
            await asyncio.to_thread(self.store.save, parsed, result)
        except Exception:
            log.exception("email %s ka nateeja DB mein save nahi hua (email phir bhi aage jayegi)", parsed.email_id)
        save_ms = (time.perf_counter() - t) * 1000

        t = time.perf_counter()
        record = await self.action.apply(parsed, result)   # kabhi exception nahi deta (actions.py ka qaida)
        deliver_ms = (time.perf_counter() - t) * 1000      # naam purana (S7 ke logs se mel), matlab: amal ka waqt
        try:
            await asyncio.to_thread(self.store.save_action, parsed.email_id, record)
        except Exception:
            log.exception("email %s ke amal ka record DB mein save nahi hua", parsed.email_id)
        delivered = f"{record.summary} [{record.adapter}]"

        top = ", ".join(f"{r.signal}:{r.contribution:g}" for r in result.reasons[:3]) or "-"
        log.info(
            "scanned id=%s score=%s verdict=%s action=%s -> %s | top: %s | unavailable=%s | scan_ms=%.1f save_ms=%.1f deliver_ms=%.1f",
            parsed.email_id, "none" if result.score is None else f"{result.score:g}", result.verdict.value,
            result.action.value, delivered, top, list(result.unavailable) or "-", result.latency_ms,
            save_ms, deliver_ms,
        )
        return Processed(result, record)


def build_pipeline(
    settings: Settings,
    store: ScanStore | None = None,
    delivery: Delivery | None = None,
    action: ActionAdapter | None = None,
    routes=None,
) -> ScanPipeline:
    """`action` na diya jaye to SMTP relay: `delivery` (ya `.env` ka DELIVERY), aur `routes` (RouteBook) ho to
    har company ka apna raasta. Gmail raasta apna adapter deta hai."""
    loaded = load_checks(settings)
    fusion = load_fusion_config(settings.fusion_config, known_checks=set(loaded.names) | _all_known_names())
    return ScanPipeline(
        orchestrator=Orchestrator(loaded.checks, settings.check_timeout_seconds),
        fusion=fusion,
        checks_fingerprint=loaded.fingerprint,
        store=store or SqlScanStore(),
        action=action or RelayAction(
            delivery or make_delivery(settings), name=f"relay_{settings.delivery}",
            routes=routes.delivery_for if routes is not None else None,
            reject_capable=settings.smtp_reject_mode in ("auto", "reject"),
        ),
        scan_timeout_seconds=settings.scan_timeout_seconds,
    )


def _all_known_names() -> set[str]:
    from mailonix.checks.registry import ALL_CHECKS, TEST_ONLY_CHECKS
    return {c.name for c in ALL_CHECKS} | set(TEST_ONLY_CHECKS)
