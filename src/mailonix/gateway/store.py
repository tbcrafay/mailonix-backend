"""Scan ka nateeja database mein save karna (orchestrator ki taraf se; checks kabhi DB mein nahi likhte).

Ek scan = 1 `emails` row + 1 `scan_results` row + har check ki 1 `signals` row, ek hi transaction mein
(ya sab save, ya kuch nahi). Tables `mailonix.db.models` mein; yeh file sirf contract -> row ka tarjuma hai.
"""

from __future__ import annotations

import json
from typing import Any, Protocol

from mailonix.contracts import ParsedEmail, ScanResult
from mailonix.db import Email, ScanResultRow, SignalRow, session_scope


class ScanStore(Protocol):
    def save(self, parsed: ParsedEmail, result: ScanResult) -> None: ...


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
