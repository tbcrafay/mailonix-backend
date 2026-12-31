"""Action adapters: policy ke faisle par amal (B2a, 28 Dec 2026).

Policy ek AAM faisla deti hai (`ScanResult.action` = deliver / quarantine / block, aur `remediations`).
Har raaste ki taqat alag hai, is liye amal har raaste ka adapter karta hai:

    SMTP relay (Mailpit, Postfix, Google/M365)    deliver, quarantine; reject (550) jab SMTP_REJECT_MODE auto/reject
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
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from mailonix.contracts import ActionOutcome, Disposition, ParsedEmail, ScanResult
from mailonix.gateway.delivery import Delivery

log = logging.getLogger("mailonix.actions")

# SMTP darwaza har email se pehle batata hai ke is waqt 550 dena mumkin hai ya nahi (B4, B5). Tab jab
# email ke saare recipients ek hi company ke hon (ek SMTP jawab sab ke liye) AUR: SMTP_REJECT_MODE=reject, ya
# auto aur email seedha internet se aayi (company ke Postfix se nahi). Baqi har jagah (Gmail, tests) default
# False: block -> quarantine.
SMTP_REJECT_ALLOWED: ContextVar[bool] = ContextVar("smtp_reject_allowed", default=False)
# 550 na de sakne ki wajah (log/DB ke liye), SMTP darwaza bharta hai (B5: auto mode)
SMTP_NO_REJECT_REASON: ContextVar[str] = ContextVar("smtp_no_reject_reason", default="")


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
    """SMTP par aage bhejne wala adapter (Mailpit, ya company ka Postfix).

    deliver     aage bhejo (company ka raasta `routes` se, warna `delivery`)
    quarantine  Mailonix ke paas rakho, inbox nahi
    block       550 mumkin ho (SMTP_REJECT_ALLOWED) to reject: SMTP darwaza bhejne wale ko 550 deta hai.
                Warna quarantine ki tarah rakho, `downgraded` (after-queue mein 550 = backscatter, D2).
    """

    def __init__(self, delivery: Delivery, name: str = "relay",
                 routes: Callable[[object], Delivery] | None = None, reject_capable: bool = False) -> None:
        self.delivery = delivery
        self.name = name
        self.routes = routes                       # org_id -> Delivery (RouteBook.delivery_for)
        caps = {Capability.DELIVER, Capability.QUARANTINE}
        if reject_capable:
            caps.add(Capability.REJECT)
        self.capabilities = frozenset(caps)

    def _delivery_for(self, parsed: ParsedEmail) -> Delivery:
        return self.routes(parsed.org_id) if self.routes is not None else self.delivery

    async def apply(self, parsed: ParsedEmail, result: ScanResult) -> ActionRecord:
        requested = result.action
        if requested is Disposition.DELIVER:
            try:
                delivery = self._delivery_for(parsed)
                raw = Path(parsed.raw_path).read_bytes()
                await asyncio.to_thread(delivery.deliver, raw, parsed, result)
            except Exception as exc:
                log.exception("email %s deliver nahi hui (kachi copy %s mein hai)", parsed.email_id, parsed.raw_path)
                return ActionRecord(self.name, requested, ActionOutcome.FAILED, "DELIVERY FAILED",
                                    {"error": f"{type(exc).__name__}: {exc}"[:500]})
            detail = {"recipients": list(parsed.envelope_to)}
            if self.routes is not None:
                detail["via"] = repr(delivery)
            return ActionRecord(self.name, requested, ActionOutcome.DONE, "delivered", detail)

        if requested is Disposition.QUARANTINE:
            return ActionRecord(self.name, requested, ActionOutcome.DONE, "quarantine (inbox nahi gayi)",
                                {"held_at": parsed.raw_path})

        if Capability.REJECT in self.capabilities and SMTP_REJECT_ALLOWED.get():
            return ActionRecord(self.name, requested, ActionOutcome.DONE, "reject (550 bhejne wale ko)",
                                {"smtp_reply": 550, "held_at": parsed.raw_path})
        why = ("SMTP_REJECT_MODE=quarantine (550 band)" if Capability.REJECT not in self.capabilities
               else SMTP_NO_REJECT_REASON.get() or "550 is waqt mumkin nahi")
        return ActionRecord(self.name, requested, ActionOutcome.DOWNGRADED, "block -> quarantine (inbox nahi gayi)",
                            {"held_at": parsed.raw_path, "why": why})
