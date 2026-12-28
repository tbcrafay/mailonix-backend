"""Action adapters: policy ke faisle par amal (B2a, 28 Dec 2026).

Policy ek AAM faisla deti hai (`ScanResult.action` = deliver / quarantine / block, aur `remediations`).
Har raaste ki taqat alag hai, is liye amal har raaste ka adapter karta hai:

    SMTP relay (Mailpit, aage asli mail server)   deliver, quarantine (aage B4/B5 mein reject bhi)
    Gmail API (B2b)                               label, spam, trash, banner copy; reject nahi

Adapter ki `capabilities` batati hai ke woh kya kar sakta hai. Jo amal us ki taqat se bahar ho, adapter
nazdeek tareen amal karta hai aur `ActionOutcome.DOWNGRADED` likhta hai (maslan Gmail: block -> spam),
taake portal aur audit mein saaf ho ke policy ne kya maanga aur asal mein kya hua.

Qaida: adapter kabhi exception bahar nahi phenkta. Amal toote to `FAILED` record lautata hai aur log mein
ERROR; email gum nahi hoti (kachi copy `data/raw/` mein hai). Pipeline yeh record `email_actions` mein likhti hai.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from mailonix.contracts import ActionOutcome, Disposition, ParsedEmail, ScanResult
from mailonix.gateway.delivery import Delivery

log = logging.getLogger("mailonix.actions")


class Capability(StrEnum):
    """Ek raasta kya kar sakta hai. Policy ka faisla inhi par amal mein badalta hai."""

    DELIVER = "deliver"            # email inbox tak bhejna (ya wahin rehne dena)
    QUARANTINE = "quarantine"      # inbox se door rakhna (Mailonix ke paas, ya Gmail ka spam)
    REJECT = "reject"              # bhejne wale ko wapas (SMTP 550); sirf inbox se pehle wale raaste
    MODIFY_BODY = "modify_body"    # banner lagana, links hatana (WP5)
    LABEL = "label"                # email par nishaan (Gmail label)


@dataclass(frozen=True)
class ActionRecord:
    adapter: str                   # kis adapter ne kiya, maslan "relay_mailpit"
    requested: Disposition         # policy ne kya kaha
    outcome: ActionOutcome         # asal mein kya hua
    summary: str                   # ek line, log aur portal ke liye
    detail: dict[str, Any] = field(default_factory=dict)


class ActionAdapter(Protocol):
    name: str
    capabilities: frozenset[Capability]

    async def apply(self, parsed: ParsedEmail, result: ScanResult) -> ActionRecord: ...


class RelayAction:
    """SMTP par aage bhejne wala adapter (aaj: Mailpit). Purana G1.3 wala rawayya bilkul wahi hai:
    deliver = aage bhejo; quarantine/block = Mailonix ke paas rakho, inbox nahi bhejo."""

    capabilities = frozenset({Capability.DELIVER, Capability.QUARANTINE})

    def __init__(self, delivery: Delivery, name: str = "relay") -> None:
        self.delivery = delivery
        self.name = name

    async def apply(self, parsed: ParsedEmail, result: ScanResult) -> ActionRecord:
        requested = result.action
        if requested is Disposition.DELIVER:
            try:
                raw = Path(parsed.raw_path).read_bytes()
                await asyncio.to_thread(self.delivery.deliver, raw, parsed, result)
            except Exception as exc:
                log.exception("email %s deliver nahi hui (kachi copy %s mein hai)", parsed.email_id, parsed.raw_path)
                return ActionRecord(self.name, requested, ActionOutcome.FAILED, "DELIVERY FAILED",
                                    {"error": f"{type(exc).__name__}: {exc}"[:500]})
            return ActionRecord(self.name, requested, ActionOutcome.DONE, "delivered",
                                {"recipients": list(parsed.envelope_to)})

        if requested is Disposition.QUARANTINE:
            return ActionRecord(self.name, requested, ActionOutcome.DONE, "quarantine (inbox nahi gayi)",
                                {"held_at": parsed.raw_path})

        # BLOCK: SMTP par 550 wala reject B4/B5 mein aayega. Tab tak quarantine ki tarah rakhte hain.
        return ActionRecord(self.name, requested, ActionOutcome.DOWNGRADED, "block -> quarantine (inbox nahi gayi)",
                            {"held_at": parsed.raw_path, "why": "reject abhi is raaste par bana nahi"})
