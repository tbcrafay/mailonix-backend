"""Pipeline (G1.3): poora safar. Proxy -> checks -> fusion -> DB -> delivery/quarantine.

DB wale tests PostgreSQL maangte hain (docker compose up -d, alembic upgrade head), warna skip.
Delivery yahan nakli hai (Mailpit ki zaroorat nahi); asli Mailpit haath se dekhte hain (README).
"""

import socket
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import delete, inspect, select, text
from sqlalchemy.exc import OperationalError

from mailonix.config import Settings
from mailonix.contracts import ActionOutcome, Channel, Disposition, Verdict
from mailonix.db import Email, EmailActionRow, ScanResultRow, SignalRow, make_engine, session_scope
from mailonix.gateway.delivery import with_verdict_headers
from mailonix.gateway.parser import parse_email
from mailonix.gateway.pipeline import build_pipeline
from mailonix.gateway.replay import send_eml
from mailonix.gateway.smtp_server import GatewayController, GatewayHandler
from mailonix.tenancy import DEFAULT_ORG_ID

SAMPLES = Path(__file__).parent / "samples"


class FakeDelivery:
    def __init__(self):
        self.sent = []

    def deliver(self, raw, parsed, result):
        self.sent.append((with_verdict_headers(raw, result), parsed, result))


class MemoryStore:
    def __init__(self):
        self.saved = []
        self.actions = []

    def save(self, parsed, result):
        self.saved.append((parsed, result))

    def save_action(self, email_id, record):
        self.actions.append((email_id, record))

    def seen(self, org_id, channel, source_ref):
        return any(p.org_id == org_id and p.channel == channel and p.source_ref == source_ref for p, _ in self.saved)


class BrokenStore:
    def save(self, parsed, result):
        raise RuntimeError("DB band")

    def save_action(self, email_id, record):
        raise RuntimeError("DB band")

    def seen(self, org_id, channel, source_ref):
        raise RuntimeError("DB band")


def settings_for(tmp_path, **kw) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path / "data", **kw)


def parsed_sample(tmp_path, name):
    raw = (SAMPLES / name).read_bytes()
    raw_path = tmp_path / f"{name}.raw"
    raw_path.write_bytes(raw)
    return parse_email(raw, raw_path=str(raw_path), attachments_dir=tmp_path / "att",
                       envelope_from="sender@ext.test", envelope_to=("finance@ssuet-lab.test",))


# ---- bina DB ke ----

async def test_reply_to_mismatch_is_high_and_delivered(tmp_path):
    store, delivery = MemoryStore(), FakeDelivery()
    pipe = build_pipeline(settings_for(tmp_path), store=store, delivery=delivery)
    r = await pipe(parsed_sample(tmp_path, "04_reply_to_mismatch.eml"))
    assert (r.score, r.verdict, r.action) == (60.0, Verdict.HIGH, Disposition.DELIVER)
    assert r.abstained == ("threat_intel", "links", "attachments", "behaviour", "intent")
    assert len(store.saved) == 1 and len(delivery.sent) == 1
    (_, record), = store.actions                       # B2a: amal ka record bhi
    assert (record.requested, record.outcome.value, record.adapter) == (Disposition.DELIVER, "done", "relay_mailpit")
    raw, _, _ = delivery.sent[0]
    assert raw.startswith(b"X-Mailonix-Score: 60.0\r\nX-Mailonix-Verdict: high\r\n")


async def test_clean_email_is_low(tmp_path):
    r = await build_pipeline(settings_for(tmp_path), store=MemoryStore(), delivery=FakeDelivery())(
        parsed_sample(tmp_path, "01_plain.eml"))
    assert (r.score, r.verdict) == (0.0, Verdict.LOW)


async def test_no_from_is_unscanned_but_delivered(tmp_path):
    delivery = FakeDelivery()
    r = await build_pipeline(settings_for(tmp_path), store=MemoryStore(), delivery=delivery)(
        parsed_sample(tmp_path, "07_no_from.eml"))
    assert r.score is None and r.verdict is Verdict.UNSCANNED and len(delivery.sent) == 1


async def test_quarantine_is_not_delivered(tmp_path):
    fusion = tmp_path / "fusion.toml"
    fusion.write_text(Path("config/fusion.toml").read_text()
                      .replace("high     = 60", "high     = 40").replace("critical = 80", "critical = 50"))
    delivery, store = FakeDelivery(), MemoryStore()
    r = await build_pipeline(settings_for(tmp_path, fusion_config=fusion), store=store, delivery=delivery)(
        parsed_sample(tmp_path, "04_reply_to_mismatch.eml"))
    assert r.verdict is Verdict.CRITICAL and r.action is Disposition.QUARANTINE
    assert delivery.sent == []
    assert store.actions[0][1].outcome.value == "done" and "quarantine" in store.actions[0][1].summary


async def test_broken_check_scan_still_completes(tmp_path):
    """Gate 1 shart #4: ek check toote to bhi email guzre, aur unavailable mein us ka naam."""
    delivery = FakeDelivery()
    pipe = build_pipeline(settings_for(tmp_path, test_checks="broken_check,slow_check", check_timeout_seconds=0.2),
                          store=MemoryStore(), delivery=delivery)
    r = await pipe(parsed_sample(tmp_path, "04_reply_to_mismatch.eml"))
    assert set(r.unavailable) == {"broken_check", "slow_check"}
    assert r.score == 60.0 and len(delivery.sent) == 1


async def test_same_email_same_score(tmp_path):
    """Gate 1 shart #5: wohi email do dafa = wohi score."""
    pipe = build_pipeline(settings_for(tmp_path), store=MemoryStore(), delivery=FakeDelivery())
    a = await pipe(parsed_sample(tmp_path, "04_reply_to_mismatch.eml"))
    b = await pipe(parsed_sample(tmp_path, "04_reply_to_mismatch.eml"))
    assert (a.score, a.verdict, a.config_version) == (b.score, b.verdict, b.config_version)


async def test_scan_timeout_gives_unscanned(tmp_path):
    pipe = build_pipeline(settings_for(tmp_path, test_checks="slow_check", check_timeout_seconds=5,
                                       scan_timeout_seconds=0.2), store=MemoryStore(), delivery=FakeDelivery())
    r = await pipe(parsed_sample(tmp_path, "01_plain.eml"))
    assert r.verdict is Verdict.UNSCANNED and r.reasons[0].code == "scan_failed"


async def test_db_failure_still_delivers(tmp_path):
    delivery = FakeDelivery()
    r = await build_pipeline(settings_for(tmp_path), store=BrokenStore(), delivery=delivery)(
        parsed_sample(tmp_path, "04_reply_to_mismatch.eml"))
    assert r.verdict is Verdict.HIGH and len(delivery.sent) == 1


# ---- asli DB ke saath ----

@pytest.fixture
def db():
    eng = make_engine()
    try:
        with eng.connect() as c:
            c.execute(text("select 1"))
    except OperationalError:
        pytest.skip("PostgreSQL nahi mila: `docker compose up -d` chalao")
    if "scan_results" not in inspect(eng).get_table_names():
        pytest.fail("Tables nahi: pehle `alembic upgrade head`", pytrace=False)
    created: list[UUID] = []
    yield created
    with session_scope() as s:       # test ki rows wapas saaf
        if created:
            s.execute(delete(Email).where(Email.id.in_(created)))
    eng.dispose()


async def test_rows_saved_in_all_three_tables(tmp_path, db):
    parsed = parsed_sample(tmp_path, "04_reply_to_mismatch.eml")
    db.append(parsed.email_id)
    await build_pipeline(settings_for(tmp_path), delivery=FakeDelivery())(parsed)
    with session_scope() as s:
        email = s.get(Email, parsed.email_id)
        scan = s.execute(select(ScanResultRow).where(ScanResultRow.email_id == parsed.email_id)).scalar_one()
        sigs = s.execute(select(SignalRow).where(SignalRow.scan_result_id == scan.id)).scalars().all()
        assert email.from_addr == "ceo@ssuet-lab.test" and email.recipients == ["finance@ssuet-lab.test"]
        assert (scan.score, scan.verdict, scan.action) == (60.0, Verdict.HIGH, Disposition.DELIVER)
        assert scan.remediations == ["banner", "strip_links"]
        assert scan.reasons[0]["code"] == "reply_to_mismatch"
        assert len(sigs) == 6 and {s.module for s in sigs if s.status.value == "ok"} == {"header_auth"}
        # B2a: company, raasta, aur amal ka record
        assert (email.org_id, email.channel, email.source_ref) == (DEFAULT_ORG_ID, Channel.SMTP, None)
        action = s.execute(select(EmailActionRow).where(EmailActionRow.email_id == parsed.email_id)).scalar_one()
        assert (action.adapter, action.requested, action.outcome) == ("relay_mailpit", Disposition.DELIVER, ActionOutcome.DONE)
        assert action.detail["summary"] == "delivered"


async def test_unscanned_saved_with_null_score(tmp_path, db):
    parsed = parsed_sample(tmp_path, "07_no_from.eml")
    db.append(parsed.email_id)
    await build_pipeline(settings_for(tmp_path), delivery=FakeDelivery())(parsed)
    with session_scope() as s:
        scan = s.execute(select(ScanResultRow).where(ScanResultRow.email_id == parsed.email_id)).scalar_one()
        assert scan.score is None and scan.verdict is Verdict.UNSCANNED


# ---- poora safar: SMTP proxy se ----

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_end_to_end_through_smtp(tmp_path):
    settings = settings_for(tmp_path, smtp_listen_host="127.0.0.1", smtp_listen_port=free_port())
    store, delivery = MemoryStore(), FakeDelivery()
    controller = GatewayController(GatewayHandler(settings, process=build_pipeline(settings, store, delivery)), settings)
    controller.start()
    try:
        results = [send_eml(f.read_bytes(), host="127.0.0.1", port=settings.smtp_listen_port)
                   for f in sorted(SAMPLES.glob("*.eml"))]
    finally:
        controller.stop()
    assert all(r.ok for r in results)
    verdicts = {p.subject: res.verdict.value for p, res in store.saved}
    assert verdicts["Urgent payment"] == "high" and verdicts["Weekly report"] == "low"
    assert verdicts["No sender"] == "unscanned"
    assert len(store.saved) == 8 and len(delivery.sent) == 8      # koi critical nahi, sab deliver
    assert {(p.channel, p.org_id) for p, _ in store.saved} == {(Channel.SMTP, DEFAULT_ORG_ID)}   # B2a
    assert len(store.actions) == 8
