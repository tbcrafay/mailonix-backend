"""Parser: kachi email (bytes) se `ParsedEmail` (WP1, SRS FR-1.3).

    parsed = parse_email(raw_bytes, raw_path="data/raw/<id>.eml", attachments_dir=Path("data/attachments"))

Qaide:
1. **Kabhi crash nahi** (S12). Har hissa alag try mein; jo hissa toote woh `parse_defects` mein likha jata hai.
   - Sab theek: `parse_status = ok`
   - Kuch hisse parh nahi sake ya email mein bigar: `partial`
   - Poori email hi samajh na aaye: `raw_fallback` (body_text mein kachi email ka text)
2. **Asli shakal mehfooz:** address, naam, subject bilkul waise jaise email mein aaye (bare/chhote huroof samet).
   Muqabla `mailonix.addresses` ke helpers se hota hai.
3. **Attachments kabhi chalaye nahi jate:** sirf bytes ka SHA-256 nikal kar `attachments_dir/<sha256>` mein
   save. Ek hi file do dafa aaye to ek hi copy (naam hash hai).
4. Parser database mein kuch nahi likhta aur raw email save nahi karta; raw file bulane wala (proxy/replay)
   pehle save karke `raw_path` deta hai.

Maloom kamiyan (baad mein, zaroorat par): headers ki value decode ki hui shakal mein hai (DKIM ke liye asli
bytes `raw_path` se parhe jayenge); attachment ke andar ki email (message/rfc822) ke hisse bhi isi email ke
hisson mein gine jate hain.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from email import message_from_bytes, policy
from email.message import EmailMessage, Message
from email.utils import getaddresses, parseaddr
from html.parser import HTMLParser
from pathlib import Path
from uuid import UUID, uuid4

from mailonix.contracts import (
    Attachment,
    AttachmentDisposition,
    Channel,
    HeaderField,
    Link,
    LinkSource,
    ParsedEmail,
    ParseStatus,
)

# Plain text mein likhe URL. Aakhir ki punctuation (.,;:!?) aur band brackets baad mein kaate jate hain.
_TEXT_URL_RE = re.compile(r"""(?i)\b(?:https?://|www\.)[^\s<>"'`]+""")
_TRAILING = ".,;:!?)]}>'\""
_MAX_ANCHOR_CHARS = 500


# ---------------------------------------------------------------- links

class _LinkCollector(HTMLParser):
    """<a href> aur us ke andar ka dikhne wala text. Toota HTML bhi chal jata hai."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        self._close_open_link()
        href = dict(attrs).get("href")
        if href is not None and href.strip():
            self._href, self._text = href.strip(), []

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a":
            self._close_open_link()

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def _close_open_link(self) -> None:
        if self._href is not None:
            text = " ".join("".join(self._text).split())[:_MAX_ANCHOR_CHARS]
            self.links.append((self._href, text))
        self._href, self._text = None, []

    def close(self) -> None:
        super().close()
        self._close_open_link()


def _html_links(html: str) -> list[Link]:
    collector = _LinkCollector()
    collector.feed(html)
    collector.close()
    return [Link(url=url, anchor_text=text or None, source=LinkSource.HTML_HREF) for url, text in collector.links]


def _text_links(text: str) -> list[Link]:
    out = []
    for match in _TEXT_URL_RE.finditer(text):
        url = match.group(0).rstrip(_TRAILING)
        if len(url) > len("https://"):
            out.append(Link(url=url, source=LinkSource.TEXT))
    return out


def _dedupe(links: list[Link]) -> tuple[Link, ...]:
    seen, out = set(), []
    for link in links:
        key = (link.url, link.anchor_text, link.source)
        if key not in seen:
            seen.add(key)
            out.append(link)
    return tuple(out)


# ---------------------------------------------------------------- headers / addresses

def _header_text(msg: Message, name: str, defects: list[str]) -> str | None:
    try:
        value = msg.get(name)
    except Exception as exc:  # header khud toota hua
        defects.append(f"header_{name.lower()}_unreadable:{type(exc).__name__}")
        return None
    if value is None:
        return None
    try:
        text = str(value)
    except Exception as exc:
        defects.append(f"header_{name.lower()}_undecodable:{type(exc).__name__}")
        text = str(msg.get_all(name, [""])[0])
    return " ".join(text.split())


def _addresses(msg: Message, name: str, defects: list[str]) -> list[tuple[str, str]]:
    """(display_name, address) ki list, asli shakal mein."""
    try:
        header = msg.get(name)
        if header is None:
            return []
        addrs = getattr(header, "addresses", None)
        if addrs is not None:
            out = [(a.display_name or "", a.addr_spec or "") for a in addrs]
            out = [(n, a) for n, a in out if a and a != "<>"]
            if out:
                return out
        # Fallback: purana tareeqa, toote headers par zyada maaf karta hai
        return [(n, a) for n, a in getaddresses([str(header)]) if a]
    except Exception as exc:
        defects.append(f"header_{name.lower()}_unparsable:{type(exc).__name__}")
        raw = msg.get_all(name, failobj=[]) if hasattr(msg, "get_all") else []
        n, a = parseaddr(str(raw[0])) if raw else ("", "")
        return [(n, a)] if a else []


def _all_headers(msg: Message, defects: list[str]) -> tuple[HeaderField, ...]:
    out = []
    for name, value in msg.raw_items() if hasattr(msg, "raw_items") else msg.items():
        try:
            text = str(msg.policy.header_fetch_parse(name, value)) if hasattr(msg, "policy") else str(value)
        except Exception:
            defects.append(f"header_{name.lower()}_undecodable")
            text = str(value)
        out.append(HeaderField(name=name, value=" ".join(text.split())))
    return tuple(out)


# ---------------------------------------------------------------- bodies / attachments

def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _part_text(part: Message, defects: list[str]) -> str:
    return _normalize_newlines(_decode_part_text(part, defects))


def _decode_part_text(part: Message, defects: list[str]) -> str:
    try:
        content = part.get_content()  # type: ignore[attr-defined]
        if isinstance(content, str):
            return content
    except Exception as exc:
        defects.append(f"text_part_decode:{type(exc).__name__}")
    payload = part.get_payload(decode=True) or b""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:  # charset ka naam hi anjaan
        defects.append(f"unknown_charset:{charset}")
        return payload.decode("latin-1", errors="replace")


def _save_attachment(data: bytes, attachments_dir: Path) -> tuple[str, str]:
    sha = hashlib.sha256(data).hexdigest()
    attachments_dir.mkdir(parents=True, exist_ok=True)
    path = attachments_dir / sha
    if not path.exists():
        path.write_bytes(data)
    return sha, str(path)


def _walk_parts(
    msg: Message, attachments_dir: Path, defects: list[str]
) -> tuple[list[str], list[str], list[Attachment]]:
    texts: list[str] = []
    htmls: list[str] = []
    attachments: list[Attachment] = []

    for part in msg.walk():
        try:
            if part.is_multipart():
                continue
            ctype = (part.get_content_type() or "text/plain").lower()
            disposition = (part.get_content_disposition() or "").lower()
            filename = part.get_filename()
            is_text = ctype in ("text/plain", "text/html")

            if ctype.startswith("multipart/"):
                # Multipart ka elaan hai lekin parts nahi mile (boundary ghalat): jo hai woh text samjho
                defects.append("multipart_without_parts")
                payload = part.get_payload()
                texts.append(_normalize_newlines(payload if isinstance(payload, str) else ""))
                continue

            if is_text and disposition != "attachment" and not filename:
                (htmls if ctype == "text/html" else texts).append(_part_text(part, defects))
                continue

            data = part.get_payload(decode=True)
            if data is None:
                data = str(part.get_payload()).encode("utf-8", errors="replace")
            sha, stored = _save_attachment(data, attachments_dir)
            attachments.append(Attachment(
                filename=filename,
                content_type=ctype,
                size=len(data),
                sha256=sha,
                disposition=AttachmentDisposition.INLINE if disposition == "inline" else AttachmentDisposition.ATTACHMENT,
                stored_path=stored,
            ))
        except Exception as exc:
            defects.append(f"part_unreadable:{type(exc).__name__}")
    return texts, htmls, attachments


def _collect_defects(msg: Message) -> list[str]:
    out = []
    for part in msg.walk():
        for defect in getattr(part, "defects", []) or []:
            out.append(type(defect).__name__)
    return out


# ---------------------------------------------------------------- main

def parse_email(
    raw: bytes,
    *,
    raw_path: str,
    attachments_dir: Path,
    email_id: UUID | None = None,
    received_at: datetime | None = None,
    connecting_ip: str | None = None,
    helo: str | None = None,
    envelope_from: str | None = None,
    envelope_to: tuple[str, ...] = (),
    org_id: UUID | None = None,
    channel: Channel = Channel.SMTP,
    source_ref: str | None = None,
) -> ParsedEmail:
    """Kachi email ko ParsedEmail banata hai. Kabhi exception nahi deta (contract ki ghalti ke siwa)."""
    envelope = dict(
        email_id=email_id or uuid4(),
        received_at=received_at or datetime.now(timezone.utc),
        connecting_ip=connecting_ip,
        helo=helo,
        envelope_from=envelope_from or None,
        envelope_to=tuple(envelope_to),
        org_id=org_id,
        channel=channel,
        source_ref=source_ref,
        raw_path=raw_path,
    )
    try:
        return _parse(raw, attachments_dir, envelope)
    except Exception as exc:  # aakhri hifazat: poori email samajh nahi aayi
        return ParsedEmail(
            **envelope,
            body_text=raw.decode("utf-8", errors="replace"),
            parse_status=ParseStatus.RAW_FALLBACK,
            parse_defects=(f"parser_failed:{type(exc).__name__}:{str(exc)[:200]}",),
        )


def _parse(raw: bytes, attachments_dir: Path, envelope: dict) -> ParsedEmail:
    msg = message_from_bytes(raw, _class=EmailMessage, policy=policy.default)
    defects: list[str] = _collect_defects(msg)

    if not msg.keys():
        # Koi header hi nahi: email nahi, sirf text
        return ParsedEmail(
            **envelope,
            body_text=raw.decode("utf-8", errors="replace"),
            parse_status=ParseStatus.RAW_FALLBACK,
            parse_defects=("no_headers",),
        )

    froms = _addresses(msg, "From", defects)
    if len(froms) > 1:
        defects.append("multiple_from")
    from_name, from_addr = froms[0] if froms else ("", None)
    if not from_addr:
        defects.append("no_from_address")
    reply = _addresses(msg, "Reply-To", defects)

    texts, htmls, attachments = _walk_parts(msg, attachments_dir, defects)
    body_text = "\n\n".join(t for t in texts if t) or None
    body_html = "\n\n".join(h for h in htmls if h) or None

    links: list[Link] = []
    for html in htmls:
        try:
            links.extend(_html_links(html))
        except Exception as exc:
            defects.append(f"html_links:{type(exc).__name__}")
    if body_text:
        links.extend(_text_links(body_text))

    return ParsedEmail(
        **envelope,
        message_id=_header_text(msg, "Message-ID", defects),
        from_addr=from_addr or None,
        from_name=from_name or None,
        reply_to=reply[0][1] if reply else None,
        to=tuple(a for _, a in _addresses(msg, "To", defects)),
        cc=tuple(a for _, a in _addresses(msg, "Cc", defects)),
        subject=_header_text(msg, "Subject", defects) or "",
        headers=_all_headers(msg, defects),
        body_text=body_text,
        body_html=body_html,
        links=_dedupe(links),
        attachments=tuple(attachments),
        parse_status=ParseStatus.PARTIAL if defects else ParseStatus.OK,
        parse_defects=tuple(dict.fromkeys(defects)),  # tarteeb ke saath, dohraye baghair
    )
