"""Pipeline: parse hui email ka poora faisla aur us par amal (G1.3). SMTP proxy har email par isay bulata hai.

    ParsedEmail -> orchestrator (checks) -> fusion + policy (ScanResult) -> DB -> delivery (ya quarantine)

Hifazat (fail-open, SRS FR-8.9 / NFR-8):
- Poora scan `SCAN_TIMEOUT_SECONDS` se zyada le, ya andar kuch toote: verdict `unscanned`, policy ke mutabiq deliver.
- DB save toote: log mein ERROR, lekin email phir bhi deliver (email gum nahi hoti).
- Delivery toote: log mein ERROR. Kachi email `data/raw/` mein mehfooz hai.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from pathlib import Path

from mailonix.checks import load_checks
from mailonix.config import Settings
from mailonix.contracts import Disposition, ParsedEmail, ScanResult
from mailonix.gateway.delivery import Delivery, make_delivery
from mailonix.gateway.fusion import FusionConfig, build_scan_result, load_fusion_config, unscanned_result
from mailonix.gateway.orchestrator import Orchestrator
from mailonix.gateway.store import ScanStore, SqlScanStore

log = logging.getLogger("mailonix.pipeline")


@dataclass
class ScanPipeline:
    orchestrator: Orchestrator
    fusion: FusionConfig
    checks_fingerprint: str
    store: ScanStore
    delivery: Delivery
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
        result = await self.scan(parsed)

        # Har marhale ka waqt alag naapa jata hai, taake hold lamba ho to pata chale kahan gaya.
        t = time.perf_counter()
        try:
            await asyncio.to_thread(self.store.save, parsed, result)
        except Exception:
            log.exception("email %s ka nateeja DB mein save nahi hua (email phir bhi aage jayegi)", parsed.email_id)
        save_ms = (time.perf_counter() - t) * 1000

        t = time.perf_counter()
        if result.action is Disposition.DELIVER:
            try:
                raw = Path(parsed.raw_path).read_bytes()
                await asyncio.to_thread(self.delivery.deliver, raw, parsed, result)
                delivered = "delivered"
            except Exception:
                log.exception("email %s deliver nahi hui (kachi copy %s mein hai)", parsed.email_id, parsed.raw_path)
                delivered = "DELIVERY FAILED"
        else:
            delivered = f"{result.action.value} (inbox nahi gayi)"
        deliver_ms = (time.perf_counter() - t) * 1000

        top = ", ".join(f"{r.signal}:{r.contribution:g}" for r in result.reasons[:3]) or "-"
        log.info(
            "scanned id=%s score=%s verdict=%s action=%s -> %s | top: %s | unavailable=%s | scan_ms=%.1f save_ms=%.1f deliver_ms=%.1f",
            parsed.email_id, "none" if result.score is None else f"{result.score:g}", result.verdict.value,
            result.action.value, delivered, top, list(result.unavailable) or "-", result.latency_ms,
            save_ms, deliver_ms,
        )
        return result


def build_pipeline(settings: Settings, store: ScanStore | None = None, delivery: Delivery | None = None) -> ScanPipeline:
    loaded = load_checks(settings)
    fusion = load_fusion_config(settings.fusion_config, known_checks=set(loaded.names) | _all_known_names())
    return ScanPipeline(
        orchestrator=Orchestrator(loaded.checks, settings.check_timeout_seconds),
        fusion=fusion,
        checks_fingerprint=loaded.fingerprint,
        store=store or SqlScanStore(),
        delivery=delivery or make_delivery(settings),
        scan_timeout_seconds=settings.scan_timeout_seconds,
    )


def _all_known_names() -> set[str]:
    from mailonix.checks.registry import ALL_CHECKS, TEST_ONLY_CHECKS
    return {c.name for c in ALL_CHECKS} | set(TEST_ONLY_CHECKS)
