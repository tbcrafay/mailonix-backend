"""GmailActionAdapter: policy ka aam faisla Gmail ke amal mein (B2b).

Email pehle hi inbox mein hai, is liye rokna ya reject mumkin nahi. Is adapter ki taqat: label aur spam.
Banner wali copy (insert + asli trash) remediation (WP5) ke saath aayegi; tab tak banner maanga jaye to
label lagta hai aur record mein `downgraded` likha jata hai.

    deliver (koi remediation nahi)   kuch nahi (skipped), ya mailbox setting ho to label "Mailonix/Safe"
    deliver + banner / unscanned     label "Mailonix/Shak"  (downgraded: banner abhi nahi)
    quarantine                       label "Mailonix/Khatra" + SPAM (setting se sirf label)
    block                            quarantine ki tarah (downgraded: Gmail mein block mumkin nahi)
"""

from __future__ import annotations

import logging

from mailonix.contracts import ActionOutcome, Disposition, ParsedEmail, ScanResult
from mailonix.gateway.actions import ActionRecord, Capability

from .client import GmailClient

log = logging.getLogger("mailonix.gmail.actions")


class GmailActionAdapter:
    name = "gmail"
    capabilities = frozenset({Capability.DELIVER, Capability.QUARANTINE, Capability.LABEL})

    def __init__(self, client: GmailClient, label_prefix: str = "Mailonix",
                 spam_on_quarantine: bool = True, label_safe: bool = False) -> None:
        self.client = client
        self.spam_on_quarantine, self.label_safe = spam_on_quarantine, label_safe
        self.names = {k: f"{label_prefix}/{k}" for k in ("Safe", "Shak", "Khatra")}
        self._parent = label_prefix
        self._ids: dict[str, str] | None = None

    async def _label(self, key: str) -> str:
        if self._ids is None:
            got = await self.client.ensure_labels([self._parent, *self.names.values()])
            self._ids = {k: got[n] for k, n in self.names.items()}
        return self._ids[key]

    async def apply(self, parsed: ParsedEmail, result: ScanResult) -> ActionRecord:
        requested = result.action
        msg_id = parsed.source_ref
        if not msg_id:
            return ActionRecord(self.name, requested, ActionOutcome.FAILED, "Gmail message ID nahi (source_ref)")
        try:
            if requested is Disposition.DELIVER:
                if result.remediations:
                    await self.client.modify(msg_id, add=[await self._label("Shak")])
                    return ActionRecord(self.name, requested, ActionOutcome.DOWNGRADED, f"label {self.names['Shak']}",
                                        {"wanted": [r.value for r in result.remediations],
                                         "why": "banner/links ka amal Gmail mein abhi nahi (WP5); label lagaya"})
                if self.label_safe:
                    await self.client.modify(msg_id, add=[await self._label("Safe")])
                    return ActionRecord(self.name, requested, ActionOutcome.DONE, f"label {self.names['Safe']}")
                return ActionRecord(self.name, requested, ActionOutcome.SKIPPED, "inbox mein rehne di")

            add, remove = [await self._label("Khatra")], []
            if self.spam_on_quarantine:
                add.append("SPAM")
                remove.append("INBOX")
            await self.client.modify(msg_id, add=add, remove=remove)
            where = "SPAM mein" if self.spam_on_quarantine else "inbox mein (setting: sirf label)"
            summary = f"label {self.names['Khatra']}, {where}"
            if requested is Disposition.BLOCK:
                return ActionRecord(self.name, requested, ActionOutcome.DOWNGRADED, summary,
                                    {"why": "Gmail mein email aa chuki, block mumkin nahi; quarantine ki tarah"})
            return ActionRecord(self.name, requested, ActionOutcome.DONE, summary)
        except Exception as exc:
            log.exception("Gmail amal toota (message %s)", msg_id)
            return ActionRecord(self.name, requested, ActionOutcome.FAILED, "Gmail amal toota",
                                {"error": f"{type(exc).__name__}: {exc}"[:500]})
