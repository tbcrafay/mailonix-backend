"""Email ke metadata (headers) ko ek hi tareeqe se parhna.

Parser saare headers asli tarteeb mein `ParsedEmail.headers` mein rakhta hai, lekin un ka matlab nahi
nikalta. Jis check ko metadata chahiye (header_auth: Received chain, Authentication-Results;
behaviour: kab bheji, waghera) woh in helpers se parhe, apna alag tareeqa nahi. Is tarah do checks
ek hi header ka alag matlab nahi nikalenge. (Wohi usool jo `addresses.py` ka hai.)

    header(email, "Date")              -> pehla "Date" header ya None (naam ka case maayne nahi rakhta)
    headers_all(email, "Received")     -> saare "Received", email ki tarteeb mein (upar wala = sab se aakhri hop)
    received_hops(email)               -> har hop: from server, IP, by server, waqt
    sent_at(email)                     -> Date header ka waqt (bhejne wale ka dawa; JAALI ho sakta hai)

Yaad rakhein: `sent_at` bhejne wala khud likhta hai. Hum tak asal mein kab pahunchi, us ke liye
`ParsedEmail.received_at` (yeh hamara apna waqt hai, is par bharosa ho sakta hai).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from mailonix.contracts import ParsedEmail

_FROM_RE = re.compile(r"\bfrom\s+(\S+)", re.IGNORECASE)
_BY_RE = re.compile(r"\bby\s+(\S+)", re.IGNORECASE)
_IP_RE = re.compile(r"\[(?:IPv6:)?([0-9A-Fa-f:.]+)\]")
_WITH_RE = re.compile(r"\bwith\s+(\S+)", re.IGNORECASE)


@dataclass(frozen=True)
class ReceivedHop:
    """Ek `Received` header ka matlab. Jo hissa na mile woh None."""

    from_host: str | None   # bhejne wale server ne apna kya naam bataya
    from_ip: str | None     # [..] ke andar ka IP (yeh receiving server ne khud dekha)
    by_host: str | None     # kis server ne yeh email li
    protocol: str | None    # ESMTP, ESMTPS, ESMTPSA, ...
    at: datetime | None     # ';' ke baad ka waqt (UTC)
    raw: str                # poora header, jaisa tha


def header(email: ParsedEmail, name: str) -> str | None:
    wanted = name.lower()
    for h in email.headers:
        if h.name.lower() == wanted:
            return h.value
    return None


def headers_all(email: ParsedEmail, name: str) -> tuple[str, ...]:
    wanted = name.lower()
    return tuple(h.value for h in email.headers if h.name.lower() == wanted)


def _to_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _parse_date(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return _to_utc(parsedate_to_datetime(text.strip()))
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def parse_received(raw: str) -> ReceivedHop:
    body, _, date_part = raw.rpartition(";")
    if not body:  # ';' hi nahi
        body, date_part = raw, ""
    from_m = _FROM_RE.search(body)
    by_m = _BY_RE.search(body)
    # IP sirf "from" wale hisse mein dhoondo ("by" ke baad wale hisse mein nahi)
    from_part = body[: by_m.start()] if by_m else body
    ip_m = _IP_RE.search(from_part)
    with_m = _WITH_RE.search(body)
    return ReceivedHop(
        from_host=from_m.group(1).strip("()") if from_m else None,
        from_ip=ip_m.group(1) if ip_m else None,
        by_host=by_m.group(1) if by_m else None,
        protocol=with_m.group(1).rstrip(";") if with_m else None,
        at=_parse_date(date_part),
        raw=raw,
    )


def received_hops(email: ParsedEmail) -> tuple[ReceivedHop, ...]:
    """Email ki tarteeb mein: pehla = sab se aakhri server (hamare qareeb), aakhri = bhejne wale ke qareeb."""
    return tuple(parse_received(v) for v in headers_all(email, "Received"))


def sent_at(email: ParsedEmail) -> datetime | None:
    return _parse_date(header(email, "Date"))
