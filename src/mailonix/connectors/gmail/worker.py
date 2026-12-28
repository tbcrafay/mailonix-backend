"""MailboxWorker aur runner (B2b): har jure mailbox ka nigraan, aur sab ko chalane wala `python -m`.

    python -m mailonix.connectors.gmail

Har active mailbox ka ek worker:
    jagna (ChangeSource) -> [live: watch renew] -> GmailIngestor.sync_once -> core -> GmailActionAdapter
Ghalatiyan:
    ReauthRequired  token khatam/wapas liya: mailbox "needs_reconnect", sirf yeh worker rukta hai
    baqi            log + DB mein last_error, phir barhte waqfe ke baad dobara (5 s, 10 s, ... 5 min tak)

Switch (`GMAIL_MODE`):
    rehearsal  PollingSource (GMAIL_POLL_SECONDS); kuch aur nahi chahiye
    live       PubSubHub + PubSubSource (+ fallback polling) + users.watch; startup par settings ki jaanch
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from datetime import datetime, timezone

import httpx

from mailonix.config import Settings, get_settings
from mailonix.gateway.ingest import IngestService
from mailonix.gateway.pipeline import build_pipeline
from mailonix.gateway.store import ScanStore, SqlScanStore
from mailonix.vault import FernetVault, TokenVault

from .actions import GmailActionAdapter
from .client import GmailClient
from .ingestor import GmailIngestor, MailboxRef
from .mailboxes import MailboxRecord, MailboxRepo
from .oauth import AccessTokenProvider, GmailConfigError, OAuthClient, ReauthRequired, load_client
from .sources import ChangeSource, PollingSource, PubSubHub, ServiceAccountTokens

log = logging.getLogger("mailonix.gmail")


def check_mode(settings: Settings) -> None:
    """Live switch ki hifazati jaanch: kuch kam ho to saaf error, app shuru hi na ho."""
    if settings.gmail_mode != "live":
        return
    missing = []
    if not settings.gmail_pubsub_topic.startswith("projects/"):
        missing.append("GMAIL_PUBSUB_TOPIC (projects/<p>/topics/<t>)")
    if not settings.gmail_pubsub_subscription.startswith("projects/"):
        missing.append("GMAIL_PUBSUB_SUBSCRIPTION (projects/<p>/subscriptions/<s>)")
    if settings.google_service_account_file is None or not settings.google_service_account_file.exists():
        missing.append("GOOGLE_SERVICE_ACCOUNT_FILE (maujood file)")
    if missing:
        raise GmailConfigError("GMAIL_MODE=live ke liye yeh chahiye: " + ", ".join(missing))


class MailboxWorker:
    def __init__(self, settings: Settings, record: MailboxRecord, repo: MailboxRepo, vault: TokenVault,
                 oauth: OAuthClient, http: httpx.AsyncClient, source: ChangeSource, store: ScanStore) -> None:
        self.settings, self.record, self.repo = settings, record, repo
        self.source, self.store = source, store
        tokens = AccessTokenProvider(http, oauth, vault.open(record.refresh_token_enc))
        self.client = GmailClient(http, tokens)
        action = GmailActionAdapter(self.client, settings.gmail_label_prefix,
                                    record.spam_on_quarantine, record.label_safe)
        pipeline = build_pipeline(settings, store=store, action=action)
        self.ingestor = GmailIngestor(
            MailboxRef(record.id, record.org_id, record.email, record.last_history_id),
            self.client, IngestService(settings, pipeline, store.seen), self._save_history,
            settings.gmail_resync_limit,
        )
        self._next_watch = 0.0

    async def _save_history(self, mailbox_id, history_id) -> None:
        await asyncio.to_thread(self.repo.save_history, mailbox_id, history_id)

    async def _renew_watch_if_due(self) -> None:
        if self.settings.gmail_mode != "live" or time.time() < self._next_watch:
            return
        _, expiration_ms = await self.client.watch(self.settings.gmail_pubsub_topic)
        expires = datetime.fromtimestamp(expiration_ms / 1000, tz=timezone.utc)
        await asyncio.to_thread(self.repo.set_watch, self.record.id, expires)
        self._next_watch = time.time() + self.settings.gmail_watch_renew_hours * 3600
        log.info("%s: watch renew, %s tak", self.record.email, expires.isoformat())

    async def run_once(self) -> None:
        await self._renew_watch_if_due()
        r = await self.ingestor.sync_once()
        if r.found or r.resynced:
            log.info("%s: %d nayi, %d scan, %d pehle se, %d chhori%s", self.record.email, r.found, r.scanned,
                     r.duplicates, r.skipped, " (resync)" if r.resynced else "")

    async def run(self) -> None:
        failures = 0
        while True:
            reason = await self.source.wait()
            try:
                await self.run_once()
                failures = 0
            except ReauthRequired as exc:
                log.error("%s: %s. Mailbox 'needs_reconnect'; dobara jorein: python scripts/gmail_connect.py",
                          self.record.email, exc)
                await asyncio.to_thread(self.repo.set_status, self.record.id, "needs_reconnect", str(exc))
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failures += 1
                wait = min(300.0, 5.0 * 2 ** (failures - 1))
                log.exception("%s: sync toota (%s), %.0f s baad dobara", self.record.email, reason, wait)
                await asyncio.to_thread(self.repo.set_error, self.record.id, f"{type(exc).__name__}: {exc}")
                await asyncio.sleep(wait)


async def run_all(settings: Settings) -> None:
    check_mode(settings)
    vault = FernetVault(settings.encryption_key)
    oauth = load_client(settings.google_oauth_client_file)
    repo = MailboxRepo()
    records = await asyncio.to_thread(repo.list)
    if not records:
        log.warning("Koi active Gmail mailbox nahi. Pehle jorein: python scripts/gmail_connect.py")
        return
    store = SqlScanStore()
    async with httpx.AsyncClient(timeout=30) as http:
        tasks = []
        hub = None
        if settings.gmail_mode == "live":
            hub = PubSubHub(http, ServiceAccountTokens.from_file(http, settings.google_service_account_file),
                            settings.gmail_pubsub_subscription, settings.gmail_fallback_poll_seconds)
            tasks.append(hub.run())
        for rec in records:
            source = hub.source_for(rec.email) if hub else PollingSource(settings.gmail_poll_seconds)
            tasks.append(MailboxWorker(settings, rec, repo, vault, oauth, http, source, store).run())
        log.info("Gmail connector chal raha hai: mode %s, %d mailbox(es): %s", settings.gmail_mode, len(records),
                 ", ".join(r.email for r in records))
        await asyncio.gather(*tasks)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)   # har request ki line nahi
    try:
        asyncio.run(run_all(get_settings()))
    except GmailConfigError as exc:
        log.error("%s", exc)
        sys.exit(2)
    except KeyboardInterrupt:
        log.info("band")
