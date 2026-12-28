"""GmailIngestor: mailbox ke badlao se nayi emails chhant kar core ke darwaze tak (B2b).

Ek "sync" yeh karta hai:
1. `history.list(aakhri historyId se)`: INBOX mein aayi nayi emails.
   Google purani history mita chuka ho (HistoryGone) to inbox ki aakhri N emails (GMAIL_RESYNC_LIMIT).
2. Chhantai: SENT/DRAFT nahi (apni bheji hui), `X-Mailonix-Scan-Id` header wali nahi (hamari apni
   daali hui copy; warna loop), aur jo core pehle dekh chuka (IngestService + DB unique).
3. Har email: raw utha kar `IngestRequest(channel=gmail_api, source_ref=message ID)`.
4. Sab ho jaye tab hi naya historyId save. Beech mein kuch toote to agli dafa wahin se; jo emails ho
   chuki thin woh duplicate jaanch mein ruk jati hain. Email chhootti nahi, dobara scan bhi nahi.

Pehli dafa (historyId khaali): mailbox ka aaj ka historyId le kar wahin se shuru; purani emails scan nahi.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from mailonix.contracts import Channel
from mailonix.gateway.ingest import IngestRequest, IngestService

from .client import GmailClient, HistoryGone, NotFound

log = logging.getLogger("mailonix.gmail.ingestor")

MARKER_HEADER = b"x-mailonix-scan-id:"
SKIP_LABELS = frozenset({"SENT", "DRAFT"})


@dataclass
class MailboxRef:
    id: UUID
    org_id: UUID
    email: str
    last_history_id: str | None


@dataclass
class SyncReport:
    found: int = 0        # history mein nayi emails
    scanned: int = 0      # core tak gayin
    skipped: int = 0      # SENT/DRAFT/hamari copy/ghaib
    duplicates: int = 0   # pehle se dekhi hui
    resynced: bool = False


def has_marker(raw: bytes) -> bool:
    head = raw.split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0].lower()
    return head.startswith(MARKER_HEADER) or (b"\n" + MARKER_HEADER) in head


class GmailIngestor:
    def __init__(self, mailbox: MailboxRef, client: GmailClient, ingest: IngestService,
                 save_history: Callable[[UUID, str], Awaitable[None]], resync_limit: int = 20) -> None:
        self.mailbox, self.client, self.ingest = mailbox, client, ingest
        self.save_history, self.resync_limit = save_history, resync_limit

    async def sync_once(self) -> SyncReport:
        report = SyncReport()
        mb = self.mailbox
        if mb.last_history_id is None:
            profile = await self.client.get_profile()
            await self._advance(str(profile["historyId"]))
            log.info("%s: pehli dafa, yahan se aage ki emails dekhi jayengi (historyId %s)", mb.email, mb.last_history_id)
            return report

        try:
            page = await self.client.list_history(mb.last_history_id)
            ids = [m.id for m in page.added if not SKIP_LABELS.intersection(m.label_ids)]
            report.skipped += len(page.added) - len(ids)
            new_history_id = page.history_id
        except HistoryGone:
            profile = await self.client.get_profile()        # pehle: is ke baad wali emails agli dafa aayengi
            ids = list(reversed(await self.client.list_inbox_ids(self.resync_limit)))   # purani pehle
            new_history_id = str(profile["historyId"])
            report.resynced = True
            log.warning("%s: purana historyId, inbox ki aakhri %d emails dobara dekhi ja rahi hain",
                        mb.email, len(ids))

        seen: set[str] = set()
        for mid in ids:
            if mid in seen:
                continue
            seen.add(mid)
            report.found += 1
            try:
                msg = await self.client.get_raw(mid)
            except NotFound:
                report.skipped += 1          # beech mein delete ho gayi
                continue
            if SKIP_LABELS.intersection(msg.label_ids) or has_marker(msg.raw):
                report.skipped += 1
                continue
            out = await self.ingest.ingest(IngestRequest(
                raw=msg.raw, org_id=mb.org_id, channel=Channel.GMAIL_API,
                envelope_to=(mb.email,), source_ref=mid,
            ))
            if out.duplicate:
                report.duplicates += 1
            else:
                report.scanned += 1

        await self._advance(new_history_id)
        return report

    async def _advance(self, history_id: str) -> None:
        await self.save_history(self.mailbox.id, history_id)
        self.mailbox.last_history_id = history_id
