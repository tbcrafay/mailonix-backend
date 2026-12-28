"""ChangeSource: "is mailbox mein kuch badla" ki khabar (B2b). Strategy pattern, `GMAIL_MODE` se chunao.

    rehearsal: PollingSource   har GMAIL_POLL_SECONDS baad "dekh lo" (muft, card nahi)
    live:      PubSubSource    Google Pub/Sub se push jaisi khabar; saath mein lambe waqfe ki polling,
                               kyunke Google ke mutabiq notifications der se aa sakti ya chhoot sakti hain

Dono ka kaam sirf jagana hai; asal emails hamesha `history.list` se aati hain (ingestor). Is liye switch
badalne se ingest ka code nahi badalta.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

log = logging.getLogger("mailonix.gmail.sources")


class ChangeSource(Protocol):
    async def wait(self) -> str:
        """Agla jagne ka waqt aane tak ruko. Wajah lautao: "start", "poll", "push" ya "fallback"."""
        ...


class PollingSource:
    def __init__(self, interval_seconds: float, sleep: Callable = asyncio.sleep) -> None:
        self.interval, self._sleep, self._first = interval_seconds, sleep, True

    async def wait(self) -> str:
        if self._first:
            self._first = False
            return "start"
        await self._sleep(self.interval)
        return "poll"


class PubSubSource:
    """Ek mailbox ka jagana: PubSubHub us ka Event set karta hai, ya fallback waqfa guzar jata hai."""

    def __init__(self, fallback_seconds: float) -> None:
        self.event = asyncio.Event()
        self.fallback = fallback_seconds
        self._first = True

    async def wait(self) -> str:
        if self._first:
            self._first = False
            return "start"
        try:
            await asyncio.wait_for(self.event.wait(), timeout=self.fallback)
            self.event.clear()
            return "push"
        except asyncio.TimeoutError:
            return "fallback"


# ---- live: Pub/Sub pull ----

PUBSUB_BASE = "https://pubsub.googleapis.com/v1"
PUBSUB_SCOPE = "https://www.googleapis.com/auth/pubsub"


class ServiceAccountTokens:
    """Service account (JSON) se Pub/Sub ka access token: JWT (RS256) banao, Google se token lo."""

    def __init__(self, http: httpx.AsyncClient, info: dict, scope: str = PUBSUB_SCOPE) -> None:
        self._http, self._info, self._scope = http, info, scope
        self._key = serialization.load_pem_private_key(info["private_key"].encode(), password=None)
        self._token: str | None = None
        self._expires_at = 0.0

    @classmethod
    def from_file(cls, http: httpx.AsyncClient, path: Path) -> "ServiceAccountTokens":
        return cls(http, json.loads(path.read_text(encoding="utf-8")))

    def _assertion(self, now: float) -> str:
        def b64(d: bytes) -> str:
            return base64.urlsafe_b64encode(d).rstrip(b"=").decode()
        header = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        claims = b64(json.dumps({
            "iss": self._info["client_email"], "scope": self._scope,
            "aud": self._info.get("token_uri", "https://oauth2.googleapis.com/token"),
            "iat": int(now), "exp": int(now) + 3600,
        }).encode())
        signing_input = f"{header}.{claims}".encode()
        sig = self._key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        return f"{header}.{claims}.{b64(sig)}"

    async def get(self) -> str:
        now = time.time()
        if self._token is None or now > self._expires_at - 60:
            resp = await self._http.post(self._info.get("token_uri", "https://oauth2.googleapis.com/token"), data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": self._assertion(now)})
            resp.raise_for_status()
            data = resp.json()
            self._token, self._expires_at = data["access_token"], now + float(data.get("expires_in", 3600))
        return self._token


class PubSubHub:
    """Ek subscription se notifications kheenchta hai aur har mailbox ke PubSubSource ko jagata hai.

    Gmail ki notification ka data: {"emailAddress": "...", "historyId": "..."}. Hum sirf emailAddress
    dekhte hain; asal tabdeeliyan ingestor history.list se laata hai.
    """

    def __init__(self, http: httpx.AsyncClient, tokens: ServiceAccountTokens, subscription: str,
                 fallback_seconds: float) -> None:
        self._http, self._tokens, self._sub = http, tokens, subscription
        self._fallback = fallback_seconds
        self._sources: dict[str, PubSubSource] = {}

    def source_for(self, email: str) -> PubSubSource:
        return self._sources.setdefault(email.lower(), PubSubSource(self._fallback))

    async def pull_once(self, max_messages: int = 50) -> int:
        token = await self._tokens.get()
        headers = {"Authorization": f"Bearer {token}"}
        resp = await self._http.post(f"{PUBSUB_BASE}/{self._sub}:pull", headers=headers,
                                     json={"maxMessages": max_messages}, timeout=60)
        resp.raise_for_status()
        received = resp.json().get("receivedMessages", [])
        ack_ids, woke = [], 0
        for r in received:
            ack_ids.append(r["ackId"])
            try:
                note = json.loads(base64.b64decode(r["message"].get("data", "")))
                src = self._sources.get(str(note.get("emailAddress", "")).lower())
            except (ValueError, KeyError):
                src = None
            if src is not None:
                src.event.set()
                woke += 1
        if ack_ids:
            ack = await self._http.post(f"{PUBSUB_BASE}/{self._sub}:acknowledge", headers=headers,
                                        json={"ackIds": ack_ids})
            ack.raise_for_status()
        return woke

    async def run(self) -> None:
        while True:
            try:
                await self.pull_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Pub/Sub pull toota; 10 s baad dobara (fallback polling chal rahi hai)")
                await asyncio.sleep(10)
