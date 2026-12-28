"""Scan ka nateeja database mein save karna (orchestrator ki taraf se; checks kabhi DB mein nahi likhte).

Ek scan = 1 `emails` row + 1 `scan_results` row + har check ki 1 `signals` row, ek hi transaction mein
(ya sab save, ya kuch nahi). Tables `mailonix.db.models` mein; yeh file sirf contract -> row ka tarjuma hai.

B2a: email ki company (`org_id`, na ho to "default"), raasta (`channel`) aur raaste ki pehchan (`source_ref`)
bhi save hoti hai; faisle par amal ka record `email_actions` mein (`save_action`); aur `seen` batata hai ke
yeh email (maslan Gmail ka message) pehle hi aa chuki hai ya nahi.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID

from sqlalchemy import select

from mailonix.contracts import Channel, ParsedEmail, ScanResult
from mailonix.db import Email, EmailActionRow, ScanResultRow, SignalRow, session_scope
from mailonix.tenancy import DEFAULT_ORG_ID

if TYPE_CHECKING:
    from mailonix.gateway.actions import ActionRecord


class ScanStore(Protocol):
    def save(self, parsed: ParsedEmail, result: ScanResult) -> None: ...

    def save_action(self, email_id: UUID, record: "ActionRecord") -> None: ...

    def seen(self, org_id: UUID, channel: Channel, source_ref: str) -> bool: ...


def _json_safe(value: Any) -> Any:
    """Signal.details mein kuch bhi ho sakta hai; JSONB mein jaane layak bana do."""
    return json.loads(json.dumps(value, default=str))


class SqlScanStore:
    def save(self, parsed: ParsedEmail, result: ScanResult) -> None:
        with session_scope() as s:
            email = s.get(Email, parsed.email_id)
            if email is None:
                s.add(Email(
                    id=parsed.email_id,
                    message_id=parsed.message_id,
                    envelope_from=parsed.envelope_from,
                    from_addr=parsed.from_addr,
                    recipients=list(parsed.envelope_to),
                    subject=parsed.subject,
                    connecting_ip=parsed.connecting_ip,
                    received_at=parsed.received_at,
                    parse_status=parsed.parse_status,
                    raw_path=parsed.raw_path,
                    org_id=parsed.org_id or DEFAULT_ORG_ID,
                    channel=parsed.channel,
                    source_ref=parsed.source_ref,
                ))
            row = ScanResultRow(
                email_id=parsed.email_id,
                score=result.score,
                verdict=result.verdict,
                action=result.action,
                remediations=[r.value for r in result.remediations],
                reasons=[r.model_dump(mode="json") for r in result.reasons],
                unavailable=list(result.unavailable),
                abstained=list(result.abstained),
                config_version=result.config_version,
                scanned_at=result.scanned_at,
                latency_ms=result.latency_ms,
            )
            row.signals = [
                SignalRow(
                    module=sig.module,
                    status=sig.status,
                    value=sig.value,
                    reasons=[r.model_dump(mode="json") for r in sig.reasons],
                    details=_json_safe(sig.details),
                    latency_ms=sig.latency_ms,
                )
                for sig in result.signals
            ]
            s.add(row)

    def save_action(self, email_id: UUID, record: "ActionRecord") -> None:
        with session_scope() as s:
            s.add(EmailActionRow(
                email_id=email_id,
                adapter=record.adapter,
                requested=record.requested,
                outcome=record.outcome,
                detail=_json_safe({"summary": record.summary, **record.detail}),
            ))

    def seen(self, org_id: UUID, channel: Channel, source_ref: str) -> bool:
        with session_scope() as s:
            return s.execute(
                select(Email.id).where(
                    Email.org_id == org_id, Email.channel == channel, Email.source_ref == source_ref
                ).limit(1)
            ).first() is not None
