"""IngestService: core ka darwaza (B2a, 28 Dec 2026). Har raaste ki email isi se andar aati hai.

    raasta (SMTP handler, Gmail ingestor, ...) -> IngestRequest -> IngestService.ingest
        -> (pehle aa chuki? to wahin ruko) -> kachi copy data/raw/ -> parse -> process (pipeline)

Is se pehle SMTP handler khud raw save aur parse karta tha. Ab yeh kaam yahan hai, taake Gmail (B2b) aur
aage ke raaste bilkul wahi qadam istemal karein aur core ko pata na ho ke email kahan se aayi. Raaste ka
farq sirf `IngestRequest` ki fields mein hai (company, channel, envelope, source_ref).

Qaide:
- Kachi copy hamesha pehle save hoti hai (FR-1.4); scan toote to bhi email gum nahi hoti.
- `source_ref` ho (maslan Gmail message ID) aur woh email is company/raaste se pehle aa chuki ho to dobara scan
  nahi hota (`duplicate=True`). DB ka unique index aakhri hifazat hai.
- `process` (ScanPipeline) khud fail-open hai. Is ke bahar ki ghalti (disk, parse ka contract) bulane wala
  raasta sambhalta hai: SMTP handler phir bhi 250 deta hai (fail-open).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from mailonix.config import Settings
from mailonix.contracts import Channel, ParsedEmail
from mailonix.gateway.parser import parse_email

log = logging.getLogger("mailonix.ingest")

ProcessFn = Callable[[ParsedEmail], Awaitable[Any]]
SeenFn = Callable[[UUID, Channel, str], bool]   # store.seen: (org_id, channel, source_ref) -> pehle aa chuki?


@dataclass(frozen=True)
class IngestRequest:
    """Ek email jo kisi raaste se aayi, saath us raaste ki maloomat."""

    raw: bytes
    org_id: UUID                          # kis company ki
    channel: Channel                      # kis raaste se
    envelope_from: str | None = None      # SMTP: MAIL FROM. Gmail: None (header se From parser nikalta hai)
    envelope_to: tuple[str, ...] = ()     # SMTP: RCPT TO. Gmail: jure hue mailbox ka address
    connecting_ip: str | None = None      # SMTP: bhejne wale ka IP. Gmail: None (Google pehle jaanch chuka)
    helo: str | None = None
    source_ref: str | None = None         # Gmail: message ID. SMTP: None
    email_id: UUID | None = None          # bulane wala pehle se id rakhna chahe (SMTP ka "250 ... id=")
    received_at: datetime | None = None


@dataclass(frozen=True)
class IngestOutcome:
    email_id: UUID
    duplicate: bool = False               # pehle aa chuki thi, kuch nahi kiya
    parsed: ParsedEmail | None = None
    result: Any = None                    # process ka jawab (ScanPipeline: ScanResult)


class IngestService:
    def __init__(self, settings: Settings, process: ProcessFn, seen: SeenFn | None = None) -> None:
        self.settings = settings
        self.process = process
        self.seen = seen

    async def ingest(self, req: IngestRequest) -> IngestOutcome:
        email_id = req.email_id or uuid4()

        if req.source_ref and self.seen is not None and await self._already_seen(req):
            log.info("duplicate: %s %s pehle aa chuki, dobara scan nahi", req.channel.value, req.source_ref)
            return IngestOutcome(email_id=email_id, duplicate=True)

        raw_path = self._save_raw(email_id, req.raw)
        parsed = parse_email(
            req.raw,
            raw_path=str(raw_path),
            attachments_dir=self.settings.attachments_dir,
            email_id=email_id,
            received_at=req.received_at or datetime.now(timezone.utc),
            connecting_ip=req.connecting_ip,
            helo=req.helo,
            envelope_from=req.envelope_from,
            envelope_to=req.envelope_to,
            org_id=req.org_id,
            channel=req.channel,
            source_ref=req.source_ref,
        )
        result = await self.process(parsed)
        return IngestOutcome(email_id=email_id, parsed=parsed, result=result)

    async def _already_seen(self, req: IngestRequest) -> bool:
        try:
            return await asyncio.to_thread(self.seen, req.org_id, req.channel, req.source_ref)
        except Exception:
            # DB na mile to scan kar lo; dobara aayi to DB ka unique index save rok dega (log mein dikhega)
            log.exception("duplicate ki jaanch nahi ho saki (%s), scan jaari", req.source_ref)
            return False

    def _save_raw(self, email_id: UUID, raw: bytes) -> Path:
        raw_dir = self.settings.raw_dir
        raw_dir.mkdir(parents=True, exist_ok=True)
        path = raw_dir / f"{email_id}.eml"
        path.write_bytes(raw)
        return path
