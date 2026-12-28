"""B2b: Gmail API connector. Google ko bina chhue: nakli Google (httpx.MockTransport) aur nakli client.

Live raasta (Pub/Sub, service account) bhi yahin nakli jawabon se test hota hai ("fake se test, asli se nahi").
"""

import asyncio
import base64
import json
import time
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from mailonix.config import Settings
from mailonix.connectors.gmail.actions import GmailActionAdapter
from mailonix.connectors.gmail.client import GmailApiError, GmailClient, HistoryGone, NotFound
from mailonix.connectors.gmail.ingestor import GmailIngestor, MailboxRef, has_marker
from mailonix.connectors.gmail.mailboxes import MailboxRecord
from mailonix.connectors.gmail.oauth import (
    AccessTokenProvider, GmailConfigError, OAuthClient, ReauthRequired, build_auth_url, exchange_code,
    load_client, make_pkce,
)
from mailonix.connectors.gmail.sources import PollingSource, PubSubHub, PubSubSource, ServiceAccountTokens
from mailonix.connectors.gmail.worker import MailboxWorker, check_mode
from mailonix.contracts import ActionOutcome, Channel, Disposition, Remediation, ScanResult, Verdict
from mailonix.gateway.ingest import IngestOutcome
from mailonix.vault import FernetVault, VaultError

SAMPLES = Path(__file__).parent / "samples"
ORG = UUID("22222222-2222-4222-8222-222222222222")
OAUTH = OAuthClient("cid.apps.googleusercontent.com", "csecret", "installed")


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


# ---------------------------------------------------------------- vault

def test_vault_roundtrip_and_errors():
    key = Fernet.generate_key().decode()
    v = FernetVault(key)
    sealed = v.seal("1//refresh-token")
    assert sealed != "1//refresh-token" and v.open(sealed) == "1//refresh-token"
    with pytest.raises(VaultError, match="khaali"):
        FernetVault("")
    with pytest.raises(VaultError, match="chabi nahi"):
        FernetVault("chhoti")
    with pytest.raises(VaultError, match="nahi khula"):
        FernetVault(Fernet.generate_key().decode()).open(sealed)


# ---------------------------------------------------------------- oauth

def test_load_client_installed_web_and_missing(tmp_path):
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"installed": {"client_id": "a", "client_secret": "b"}}))
    assert load_client(f) == OAuthClient("a", "b", "installed")
    f.write_text(json.dumps({"web": {"client_id": "w", "client_secret": "s"}}))
    assert load_client(f).kind == "web"
    f.write_text(json.dumps({"other": {}}))
    with pytest.raises(GmailConfigError, match="installed"):
        load_client(f)
    with pytest.raises(GmailConfigError, match="nahi mili"):
        load_client(tmp_path / "nahi.json")


def test_auth_url_has_pkce_offline_and_state():
    pkce = make_pkce()
    url = build_auth_url(OAUTH, "http://127.0.0.1:5555/", ["https://www.googleapis.com/auth/gmail.modify"],
                         "st4te", pkce, login_hint="a@gmail.test")
    q = dict(httpx.URL(url).params)
    assert q["code_challenge_method"] == "S256" and q["code_challenge"] == pkce.challenge
    assert q["access_type"] == "offline" and q["prompt"] == "consent" and q["state"] == "st4te"
    assert q["redirect_uri"] == "http://127.0.0.1:5555/" and q["login_hint"] == "a@gmail.test"
    assert pkce.verifier != pkce.challenge and 43 <= len(pkce.verifier) <= 128


async def test_exchange_and_refresh_and_invalid_grant():
    calls = []

    def handler(req: httpx.Request):
        form = dict(httpx.QueryParams(req.content.decode()))
        calls.append(form)
        if form["grant_type"] == "authorization_code":
            return httpx.Response(200, json={"access_token": "at1", "expires_in": 3600,
                                             "refresh_token": "rt1", "scope": "gmail.modify"})
        if form["refresh_token"] == "dead":
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"access_token": "at2", "expires_in": 3600})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        pkce = make_pkce()
        t = await exchange_code(http, OAUTH, "code1", "http://127.0.0.1:1/", pkce)
        assert (t.access_token, t.refresh_token) == ("at1", "rt1")
        assert calls[0]["code_verifier"] == pkce.verifier and calls[0]["client_secret"] == "csecret"
        assert await AccessTokenProvider(http, OAUTH, "rt1").get() == "at2"
        with pytest.raises(ReauthRequired):
            await AccessTokenProvider(http, OAUTH, "dead").get()


# ---------------------------------------------------------------- nakli Google (HTTP)

class FakeGoogle:
    """Gmail API + token endpoint ka nakli roop. Inbox mein emails daalo, history banti hai."""

    def __init__(self):
        self.history_id = 100
        self.events = []            # (history_id, message_id, labels)
        self.messages = {}          # id -> (raw, labels)
        self.labels = {"INBOX": "INBOX", "SPAM": "SPAM"}
        self.modified = []          # (id, add, remove)
        self.fail_next = []         # status codes to return next
        self.token_calls = 0
        self.gone_before = 0        # is se purane historyId par 404

    def deliver(self, mid, raw, labels=("INBOX", "UNREAD")):
        self.history_id += 1
        self.messages[mid] = (raw, list(labels))
        self.events.append((self.history_id, mid, list(labels)))

    def handler(self, req: httpx.Request) -> httpx.Response:
        url = req.url
        if url.host == "oauth2.googleapis.com":
            self.token_calls += 1
            return httpx.Response(200, json={"access_token": f"at{self.token_calls}", "expires_in": 3600})
        if self.fail_next:
            return httpx.Response(self.fail_next.pop(0), json={"error": {"message": "nakli kharabi"}})
        path = url.path.split("/users/me", 1)[1]
        if path == "/profile":
            return httpx.Response(200, json={"emailAddress": "faiz@gmail.test", "historyId": str(self.history_id)})
        if path == "/history":
            start = int(url.params["startHistoryId"])
            if start < self.gone_before:
                return httpx.Response(404, json={"error": {"message": "Requested entity was not found."}})
            hist = [{"id": str(h), "messagesAdded": [{"message": {"id": m, "labelIds": lb}}]}
                    for h, m, lb in self.events if h > start]
            return httpx.Response(200, json={"history": hist, "historyId": str(self.history_id)})
        if path == "/messages" and req.method == "GET":
            ids = [m for _, m, lb in reversed(self.events) if "INBOX" in lb][: int(url.params["maxResults"])]
            return httpx.Response(200, json={"messages": [{"id": i} for i in ids]})
        if path.startswith("/messages/") and path.endswith("/modify"):
            mid = path.split("/")[2]
            body = json.loads(req.content)
            self.modified.append((mid, body["addLabelIds"], body["removeLabelIds"]))
            return httpx.Response(200, json={"id": mid})
        if path.startswith("/messages/"):
            mid = path.split("/")[2]
            if mid not in self.messages:
                return httpx.Response(404, json={"error": {"message": "not found"}})
            raw, lb = self.messages[mid]
            return httpx.Response(200, json={"id": mid, "raw": b64u(raw), "labelIds": lb})
        if path == "/labels" and req.method == "GET":
            return httpx.Response(200, json={"labels": [{"name": n, "id": i} for n, i in self.labels.items()]})
        if path == "/labels" and req.method == "POST":
            name = json.loads(req.content)["name"]
            self.labels[name] = f"Label_{len(self.labels)}"
            return httpx.Response(200, json={"id": self.labels[name], "name": name})
        if path == "/watch":
            return httpx.Response(200, json={"historyId": str(self.history_id),
                                             "expiration": str(int(time.time() * 1000) + 7 * 86400000)})
        return httpx.Response(500, json={"error": {"message": f"nakli Google ko {path} nahi pata"}})


@pytest.fixture
async def google():
    g = FakeGoogle()
    async with httpx.AsyncClient(transport=httpx.MockTransport(g.handler)) as http:
        g.client = GmailClient(http, AccessTokenProvider(http, OAUTH, "rt"), backoff_seconds=0)
        g.http = http
        yield g


async def test_client_history_and_raw(google):
    google.deliver("m1", b"Subject: a\r\n\r\nx")
    page = await google.client.list_history("100")
    assert [m.id for m in page.added] == ["m1"] and page.history_id == "101"
    msg = await google.client.get_raw("m1")
    assert msg.raw == b"Subject: a\r\n\r\nx" and "INBOX" in msg.label_ids
    google.gone_before = 150
    with pytest.raises(HistoryGone):
        await google.client.list_history("100")
    with pytest.raises(NotFound):
        await google.client.get_raw("nahi")


async def test_client_retries_401_and_503(google):
    google.fail_next = [401, 503]
    assert (await google.client.get_profile())["emailAddress"] == "faiz@gmail.test"
    assert google.token_calls == 2          # pehla token + 401 ke baad naya
    google.fail_next = [400]
    with pytest.raises(GmailApiError, match="400"):
        await google.client.get_profile()


async def test_ensure_labels_creates_once(google):
    ids = await google.client.ensure_labels(["Mailonix", "Mailonix/Khatra"])
    again = await google.client.ensure_labels(["Mailonix", "Mailonix/Khatra"])
    assert ids == again and set(ids) == {"Mailonix", "Mailonix/Khatra"}


# ---------------------------------------------------------------- ingestor (nakli client)

class FakeIngest:
    def __init__(self, seen=(), fail_on=None):
        self.requests, self.seen, self.fail_on = [], set(seen), fail_on

    async def ingest(self, req):
        if req.source_ref == self.fail_on:
            raise RuntimeError("core toota")
        self.requests.append(req)
        dup = req.source_ref in self.seen
        self.seen.add(req.source_ref)
        return IngestOutcome(email_id=uuid4(), duplicate=dup)


def ingestor_with(google, ingest, history="100"):
    saved = []

    async def save(mid, hid):
        saved.append(hid)

    mb = MailboxRef(uuid4(), ORG, "faiz@gmail.test", history)
    return GmailIngestor(mb, google.client, ingest, save, resync_limit=5), saved


async def test_first_sync_starts_from_now(google):
    google.deliver("old", b"Subject: purani\r\n\r\nx")
    ing, saved = ingestor_with(google, FakeIngest(), history=None)
    r = await ing.sync_once()
    assert r.scanned == 0 and saved == ["101"]          # purani email scan nahi


async def test_new_emails_reach_core_with_identity(google):
    google.deliver("m1", (SAMPLES / "04_reply_to_mismatch.eml").read_bytes())
    google.deliver("me", b"Subject: maine bheji\r\n\r\nx", labels=("INBOX", "SENT"))
    google.deliver("copy", b"X-Mailonix-Scan-Id: abc\r\nSubject: hamari copy\r\n\r\nx")
    fake = FakeIngest()
    ing, saved = ingestor_with(google, fake)
    r = await ing.sync_once()
    assert (r.found, r.scanned, r.skipped) == (2, 1, 2)
    (req,) = fake.requests
    assert (req.channel, req.org_id, req.source_ref, req.envelope_to) == (
        Channel.GMAIL_API, ORG, "m1", ("faiz@gmail.test",))
    assert saved == ["103"]


async def test_same_email_twice_is_duplicate(google):
    google.deliver("m1", b"Subject: a\r\n\r\nx")
    fake = FakeIngest(seen={"m1"})
    ing, _ = ingestor_with(google, fake)
    r = await ing.sync_once()
    assert (r.scanned, r.duplicates) == (0, 1)


async def test_failure_does_not_advance_history(google):
    google.deliver("m1", b"Subject: a\r\n\r\nx")
    google.deliver("m2", b"Subject: b\r\n\r\nx")
    ing, saved = ingestor_with(google, FakeIngest(fail_on="m2"))
    with pytest.raises(RuntimeError):
        await ing.sync_once()
    assert saved == [] and ing.mailbox.last_history_id == "100"   # agli dafa wahin se


async def test_history_gone_resyncs_recent_inbox(google):
    for i in range(7):
        google.deliver(f"m{i}", f"Subject: {i}\r\n\r\nx".encode())
    google.gone_before = 150
    fake = FakeIngest()
    ing, saved = ingestor_with(google, fake)
    r = await ing.sync_once()
    assert r.resynced and [q.source_ref for q in fake.requests] == ["m2", "m3", "m4", "m5", "m6"]   # aakhri 5, purani pehle
    assert saved == ["107"]


def test_marker_detection():
    assert has_marker(b"X-Mailonix-Scan-Id: 1\r\nSubject: a\r\n\r\nbody")
    assert has_marker(b"Subject: a\r\nx-mailonix-scan-id: 1\r\n\r\nbody")
    assert not has_marker(b"Subject: a\r\n\r\nX-Mailonix-Scan-Id: body mein hai, header nahi")


# ---------------------------------------------------------------- action adapter

def result(action, remediations=()):
    return ScanResult(email_id=uuid4(), score=50.0, verdict=Verdict.MEDIUM, action=action,
                      remediations=tuple(remediations), config_version="t",
                      scanned_at="2026-12-29T10:00:00Z", latency_ms=1.0)


async def test_actions_map_to_labels_and_spam(google, make_email):
    p = make_email(source_ref="m9", channel=Channel.GMAIL_API)
    a = GmailActionAdapter(google.client)
    r = await a.apply(p, result(Disposition.DELIVER))
    assert r.outcome is ActionOutcome.SKIPPED and google.modified == []

    r = await a.apply(p, result(Disposition.DELIVER, [Remediation.BANNER]))
    assert r.outcome is ActionOutcome.DOWNGRADED and google.modified[-1][1] == [google.labels["Mailonix/Shak"]]

    r = await a.apply(p, result(Disposition.QUARANTINE))
    assert r.outcome is ActionOutcome.DONE
    assert google.modified[-1] == ("m9", [google.labels["Mailonix/Khatra"], "SPAM"], ["INBOX"])

    r = await a.apply(p, result(Disposition.BLOCK))
    assert r.outcome is ActionOutcome.DOWNGRADED and "SPAM" in google.modified[-1][1]


async def test_action_settings_label_only_and_safe_label(google, make_email):
    p = make_email(source_ref="m9")
    a = GmailActionAdapter(google.client, spam_on_quarantine=False, label_safe=True)
    assert (await a.apply(p, result(Disposition.DELIVER))).summary == "label Mailonix/Safe"
    r = await a.apply(p, result(Disposition.QUARANTINE))
    assert r.outcome is ActionOutcome.DONE and google.modified[-1][2] == []      # INBOX se nahi hataya


async def test_action_failure_is_recorded(google, make_email):
    google.fail_next = [403]
    r = await GmailActionAdapter(google.client).apply(make_email(source_ref="m9"), result(Disposition.QUARANTINE))
    assert r.outcome is ActionOutcome.FAILED and "403" in r.detail["error"]
    r = await GmailActionAdapter(google.client).apply(make_email(), result(Disposition.QUARANTINE))
    assert r.outcome is ActionOutcome.FAILED                                       # source_ref nahi


# ---------------------------------------------------------------- sources (rehearsal + live)

async def test_polling_source_wakes_now_then_waits():
    slept = []

    async def fake_sleep(s):
        slept.append(s)

    src = PollingSource(15, sleep=fake_sleep)
    assert await src.wait() == "start" and slept == []
    assert await src.wait() == "poll" and slept == [15]


async def test_pubsub_source_push_and_fallback():
    src = PubSubSource(fallback_seconds=0.05)
    assert await src.wait() == "start"
    assert await src.wait() == "fallback"
    src.event.set()
    assert await src.wait() == "push"


def _service_account():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    return key, {"client_email": "mx@p.iam.gserviceaccount.com", "private_key": pem,
                 "token_uri": "https://oauth2.googleapis.com/token"}


async def test_service_account_jwt_is_signed():
    key, info = _service_account()
    seen = {}

    def handler(req):
        seen.update(dict(httpx.QueryParams(req.content.decode())))
        return httpx.Response(200, json={"access_token": "sa-token", "expires_in": 3600})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        assert await ServiceAccountTokens(http, info).get() == "sa-token"
    header, claims, sig = seen["assertion"].split(".")
    pad = lambda s: s + "=" * (-len(s) % 4)  # noqa: E731
    body = json.loads(base64.urlsafe_b64decode(pad(claims)))
    assert body["iss"] == info["client_email"] and body["scope"].endswith("/pubsub")
    key.public_key().verify(base64.urlsafe_b64decode(pad(sig)), f"{header}.{claims}".encode(),
                            padding.PKCS1v15(), hashes.SHA256())        # toote to exception


async def test_pubsub_hub_wakes_right_mailbox_and_acks():
    _, info = _service_account()
    acked = []
    note = base64.b64encode(json.dumps({"emailAddress": "Faiz@gmail.test", "historyId": "200"}).encode()).decode()

    def handler(req):
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "sa", "expires_in": 3600})
        if req.url.path.endswith(":pull"):
            return httpx.Response(200, json={"receivedMessages": [
                {"ackId": "a1", "message": {"data": note}},
                {"ackId": "a2", "message": {"data": "kachra"}}]})
        acked.extend(json.loads(req.content)["ackIds"])
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        hub = PubSubHub(http, ServiceAccountTokens(http, info), "projects/p/subscriptions/s", 300)
        faiz, other = hub.source_for("faiz@gmail.test"), hub.source_for("x@gmail.test")
        assert await hub.pull_once() == 1
    assert faiz.event.is_set() and not other.event.is_set() and acked == ["a1", "a2"]


def test_live_mode_guard(tmp_path):
    check_mode(Settings(_env_file=None, gmail_mode="rehearsal"))
    with pytest.raises(GmailConfigError, match="GMAIL_PUBSUB_TOPIC"):
        check_mode(Settings(_env_file=None, gmail_mode="live"))
    sa = tmp_path / "sa.json"
    sa.write_text("{}")
    check_mode(Settings(_env_file=None, gmail_mode="live", gmail_pubsub_topic="projects/p/topics/t",
                        gmail_pubsub_subscription="projects/p/subscriptions/s", google_service_account_file=sa))


# ---------------------------------------------------------------- worker: poora raasta (nakli Google + asli core)

class MemoryStore:
    def __init__(self):
        self.saved, self.actions = [], []

    def save(self, parsed, result):
        self.saved.append((parsed, result))

    def save_action(self, email_id, record):
        self.actions.append(record)

    def seen(self, org_id, channel, ref):
        return any(p.source_ref == ref and p.channel == channel for p, _ in self.saved)


class FakeRepo:
    def __init__(self):
        self.history, self.status, self.errors = [], [], []

    def save_history(self, mid, hid):
        self.history.append(hid)

    def set_status(self, mid, status, error=None):
        self.status.append(status)

    def set_error(self, mid, error):
        self.errors.append(error)


async def test_worker_end_to_end_label_on_risky_email(google, tmp_path):
    key = Fernet.generate_key().decode()
    vault = FernetVault(key)
    rec = MailboxRecord(uuid4(), ORG, "faiz@gmail.test", vault.seal("rt"), "100", "active", True, False)
    settings = Settings(_env_file=None, data_dir=tmp_path / "data", encryption_key=key)
    store, repo = MemoryStore(), FakeRepo()
    w = MailboxWorker(settings, rec, repo, vault, OAUTH, google.http, PollingSource(1), store)
    w.client._backoff = 0

    google.deliver("m1", (SAMPLES / "04_reply_to_mismatch.eml").read_bytes())    # Reply-To alag: score 60, high
    google.deliver("m2", (SAMPLES / "01_plain.eml").read_bytes())
    await w.run_once()
    await w.run_once()                                                            # dobara: kuch naya nahi

    assert [p.source_ref for p, _ in store.saved] == ["m1", "m2"]                 # har email ek dafa
    (p1, r1), (p2, r2) = store.saved
    assert (p1.channel, p1.org_id, r1.verdict) == (Channel.GMAIL_API, ORG, Verdict.HIGH)
    assert google.modified == [("m1", [google.labels["Mailonix/Shak"]], [])]     # sirf khatre wali par label
    assert [a.outcome for a in store.actions] == [ActionOutcome.DOWNGRADED, ActionOutcome.SKIPPED]
    assert repo.history == ["102", "102"]


async def test_worker_marks_reconnect_on_dead_token(tmp_path):
    def handler(req):
        return httpx.Response(400, json={"error": "invalid_grant"})

    key = Fernet.generate_key().decode()
    vault = FernetVault(key)
    rec = MailboxRecord(uuid4(), ORG, "faiz@gmail.test", vault.seal("dead"), "100", "active", True, False)
    repo = FakeRepo()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        w = MailboxWorker(Settings(_env_file=None, data_dir=tmp_path, encryption_key=key), rec, repo, vault,
                          OAUTH, http, PollingSource(0), MemoryStore())
        await asyncio.wait_for(w.run(), timeout=5)        # khud ruk jata hai
    assert repo.status == ["needs_reconnect"]


# ---------------------------------------------------------------- DB: mailboxes

async def test_mailbox_repo_with_db(make_email):
    from sqlalchemy import delete, text
    from sqlalchemy.exc import OperationalError

    from mailonix.connectors.gmail.mailboxes import MailboxRepo
    from mailonix.db import GmailMailbox, Organization, make_engine, session_scope

    eng = make_engine()
    try:
        with eng.connect() as c:
            c.execute(text("select 1"))
    except OperationalError:
        pytest.skip("PostgreSQL nahi mila: `docker compose up -d` chalao")
    slug = f"test-{uuid4().hex[:8]}"
    repo = MailboxRepo()
    try:
        org = repo.org_id_for(slug, "Test Org")
        assert repo.org_id_for(slug) == org
        with pytest.raises(LookupError):
            repo.org_id_for(f"nahi-{slug}")
        mid = repo.upsert(org, "a@gmail.test", "enc1", "gmail.modify", "10")
        assert repo.upsert(org, "a@gmail.test", "enc2", "gmail.modify", "20") == mid       # dobara jorna
        repo.save_history(mid, "25")
        (r,) = [x for x in repo.list() if x.id == mid]
        assert (r.refresh_token_enc, r.last_history_id, r.status, r.spam_on_quarantine) == ("enc2", "25", "active", True)
        repo.set_status(mid, "needs_reconnect", "invalid_grant")
        assert mid not in [x.id for x in repo.list()] and mid in [x.id for x in repo.list(active_only=False)]
    finally:
        with session_scope() as s:
            s.execute(delete(GmailMailbox).where(GmailMailbox.email == "a@gmail.test"))
            s.execute(delete(Organization).where(Organization.slug == slug))
        eng.dispose()
