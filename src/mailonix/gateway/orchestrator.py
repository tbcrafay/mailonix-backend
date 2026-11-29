"""Orchestrator: saare chalne wale checks ek saath chalana (WP2).

- Sab checks `asyncio` se ek saath chalte hain; kul waqt = sab se sust check, sab ka jor nahi.
- Har check ka apna timeout (`CHECK_TIMEOUT_SECONDS`). Der kare to us ki jagah `unavailable` (code "timeout").
- Check error de, ya ghalat cheez lautaye (Signal nahi, ya kisi aur check ka naam) to `unavailable`
  (code "check_error" / "bad_signal"). Baqi checks chalte rehte hain; scan kabhi nahi rukta (SRS NFR-8).
- Har Signal ka `latency_ms` orchestrator bharta hai (check khud nahi).
- `unavailable` kabhi "safe" nahi: fusion usay score se bahar rakhta hai.

Yaad rakhein: koi check CPU par bhaari kaam (maslan AI model) seedha `run` mein kare to doosre checks
ruk jate hain. Aise check ko apna bhaari kaam `asyncio.to_thread(...)` mein karna chahiye (WP3F).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence

from mailonix.checks.base import Check
from mailonix.contracts import ParsedEmail, Reason, Signal, SignalStatus

log = logging.getLogger("mailonix.orchestrator")


def _unavailable(check: Check, code: str, text: str, details: dict) -> Signal:
    return Signal(module=check.name, status=SignalStatus.UNAVAILABLE,
                  reasons=(Reason(code=code, text=text),), details=details)


class Orchestrator:
    def __init__(self, checks: Sequence[Check], check_timeout_seconds: float) -> None:
        self.checks = tuple(checks)
        self.check_timeout = check_timeout_seconds

    async def _run_one(self, check: Check, email: ParsedEmail) -> Signal:
        start = time.perf_counter()
        try:
            signal = await asyncio.wait_for(check.run(email), timeout=self.check_timeout)
            if not isinstance(signal, Signal) or signal.module != check.name:
                got = signal.module if isinstance(signal, Signal) else type(signal).__name__
                log.error("check %s ne ghalat Signal diya (%s)", check.name, got)
                signal = _unavailable(check, "bad_signal", f"{check.name} ka jawab ghalat shakal mein tha",
                                      {"got": got})
        except asyncio.TimeoutError:
            log.warning("check %s %.1f s mein mukammal nahi hua", check.name, self.check_timeout)
            signal = _unavailable(check, "timeout", f"{check.name} waqt par mukammal nahi hua",
                                  {"timeout_seconds": self.check_timeout})
        except Exception as exc:
            log.exception("check %s toot gaya", check.name)
            signal = _unavailable(check, "check_error", f"{check.name} chal nahi saka",
                                  {"error": type(exc).__name__, "message": str(exc)[:200]})
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return signal.model_copy(update={"latency_ms": latency_ms})

    async def run(self, email: ParsedEmail) -> tuple[Signal, ...]:
        """Har check ka ek Signal, ALL_CHECKS ki tarteeb mein."""
        return tuple(await asyncio.gather(*(self._run_one(c, email) for c in self.checks)))
