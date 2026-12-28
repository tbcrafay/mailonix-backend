"""GmailClient: Gmail API ki patli tah (B2b), `httpx` (async) se.

Baqi code Google ko seedha nahi bulata; sirf isi class ke methods. Is se:
- tests mein nakli client lag jata hai (Google ko chhue baghair),
- Google ka koi URL ya tareeqa badle to sirf yeh file badalti hai.

Ghalatiyan:
- 401: access token ek dafa naya le kar dobara koshish.
- 429 / 5xx: thora ruk kar 3 dafa tak dobara (Google ki had ya waqti kharabi).
- 404 history par: `HistoryGone` (Google ne purani history mita di; ingestor resync karta hai).
- Refresh token na chale: `ReauthRequired` (oauth.py) upar tak jata hai; worker mailbox ko "needs_reconnect" karta hai.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from .oauth import AccessTokenProvider

log = logging.getLogger("mailonix.gmail.client")

GMAIL_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"


class GmailApiError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"Gmail API {status}: {message}")
        self.status = status


class NotFound(GmailApiError):
    pass


class HistoryGone(GmailApiError):
    """startHistoryId bohat purana: Google ke paas ab woh history nahi."""


@dataclass(frozen=True)
class AddedMessage:
    id: str
    label_ids: tuple[str, ...]


@dataclass(frozen=True)
class HistoryPage:
    added: tuple[AddedMessage, ...]   # tarteeb wahi jo Google ne di (purani pehle)
    history_id: str                   # is jawab ke waqt mailbox ka taaza historyId


@dataclass(frozen=True)
class RawMessage:
    id: str
    raw: bytes
    label_ids: tuple[str, ...]


def _b64url_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _b64url_encode(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode()


class GmailClient:
    def __init__(self, http: httpx.AsyncClient, tokens: AccessTokenProvider, base: str = GMAIL_BASE,
                 retries: int = 3, backoff_seconds: float = 1.0) -> None:
        self._http, self._tokens, self._base = http, tokens, base
        self._retries, self._backoff = retries, backoff_seconds

    async def _request(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        refreshed = False
        for attempt in range(self._retries + 1):
            token = await self._tokens.get()
            resp = await self._http.request(method, f"{self._base}{path}",
                                            headers={"Authorization": f"Bearer {token}"}, **kw)
            if resp.status_code == 401 and not refreshed:
                await self._tokens.get(force=True)
                refreshed = True
                continue
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < self._retries:
                wait = self._backoff * (2 ** attempt)
                log.warning("Gmail API %s %s: %s, %.1f s baad dobara", method, path, resp.status_code, wait)
                await asyncio.sleep(wait)
                continue
            if resp.status_code == 404:
                raise NotFound(404, _message(resp))
            if resp.status_code >= 400:
                raise GmailApiError(resp.status_code, _message(resp))
            return resp.json() if resp.content else {}
        raise GmailApiError(resp.status_code, _message(resp))

    # ---- parhna ----

    async def get_profile(self) -> dict[str, Any]:
        """{emailAddress, historyId, ...}"""
        return await self._request("GET", "/profile")

    async def list_history(self, start_history_id: str) -> HistoryPage:
        """start_history_id ke baad INBOX mein aayi emails (sab pages)."""
        added: list[AddedMessage] = []
        page_token: str | None = None
        latest = start_history_id
        while True:
            params = {"startHistoryId": start_history_id, "historyTypes": "messageAdded", "labelId": "INBOX"}
            if page_token:
                params["pageToken"] = page_token
            try:
                data = await self._request("GET", "/history", params=params)
            except NotFound as exc:
                raise HistoryGone(404, "startHistoryId purana ho gaya") from exc
            for h in data.get("history", []):
                for m in h.get("messagesAdded", []):
                    msg = m.get("message", {})
                    added.append(AddedMessage(msg["id"], tuple(msg.get("labelIds", []))))
            latest = data.get("historyId", latest)
            page_token = data.get("nextPageToken")
            if not page_token:
                return HistoryPage(tuple(added), str(latest))

    async def list_inbox_ids(self, limit: int) -> list[str]:
        """Inbox ki aakhri `limit` emails ke IDs (naye pehle). Resync ke liye."""
        data = await self._request("GET", "/messages", params={"labelIds": "INBOX", "maxResults": limit})
        return [m["id"] for m in data.get("messages", [])]

    async def get_raw(self, message_id: str) -> RawMessage:
        data = await self._request("GET", f"/messages/{message_id}", params={"format": "raw"})
        return RawMessage(data["id"], _b64url_decode(data["raw"]), tuple(data.get("labelIds", [])))

    # ---- amal ----

    async def modify(self, message_id: str, add: list[str] = (), remove: list[str] = ()) -> None:
        await self._request("POST", f"/messages/{message_id}/modify",
                            json={"addLabelIds": list(add), "removeLabelIds": list(remove)})

    async def trash(self, message_id: str) -> None:
        await self._request("POST", f"/messages/{message_id}/trash")

    async def insert(self, raw: bytes, label_ids: list[str], internal_date_source: str = "receivedTime") -> str:
        """Email seedha mailbox mein daalna (IMAP APPEND jaisa). Seed script aur aage banner copy ke liye.
        receivedTime = inbox mein abhi ke waqt par (sab se upar); dateHeader = email ke Date header ke waqt par."""
        data = await self._request("POST", "/messages", params={"internalDateSource": internal_date_source},
                                   json={"raw": _b64url_encode(raw), "labelIds": label_ids})
        return data["id"]

    async def ensure_labels(self, names: list[str]) -> dict[str, str]:
        """Labels maujood na hon to banao. {naam: id}"""
        data = await self._request("GET", "/labels")
        have = {lb["name"]: lb["id"] for lb in data.get("labels", [])}
        for name in names:
            if name not in have:
                made = await self._request("POST", "/labels", json={
                    "name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"})
                have[name] = made["id"]
        return {n: have[n] for n in names}

    # ---- live (Pub/Sub) ----

    async def watch(self, topic: str) -> tuple[str, int]:
        """Mailbox ke badlao Pub/Sub topic par bhejo. (historyId, expiration ms). 7 din chalta hai."""
        data = await self._request("POST", "/watch", json={
            "topicName": topic, "labelIds": ["INBOX"], "labelFilterBehavior": "include"})
        return str(data["historyId"]), int(data["expiration"])


def _message(resp: httpx.Response) -> str:
    try:
        return resp.json().get("error", {}).get("message", resp.text[:300])
    except ValueError:
        return resp.text[:300]
