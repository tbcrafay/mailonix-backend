"""B2a: core ka darwaza (IngestService) aur action adapter (RelayAction). Bina DB ke, sirf ek DB wala test.

Raaste ka farq sirf IngestRequest mein hai; core ko pata nahi ke email kahan se aayi.
"""

from pathlib import Path
from uuid import UUID, uuid4

import pytest

from mailonix.config import Settings
from mailonix.contracts import ActionOutcome, Channel, Disposition, ScanResult, Verdict
from mailonix.gateway.actions import Capability, RelayAction
from mailonix.gateway.ingest import IngestRequest, IngestService

SAMPLES = Path(__file__).parent / "samples"
ORG_A = UUID("11111111-1111-4111-8111-111111111111")


def settings_for(tmp_path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path / "data")


class Capture:
    def __init__(self):
        self.parsed = []

    async def __call__(self, parsed):
        self.parsed.append(parsed)
        return "nateeja"


# ---- IngestService ----

async def test_gmail_style_request_reaches_core_with_its_identity(tmp_path):
    cap = Capture()
    svc = IngestService(settings_for(tmp_path), cap)
    raw = (SAMPLES / "04_reply_to_mismatch.eml").read_bytes()
    out = await svc.ingest(IngestRequest(raw=raw, org_id=ORG_A, channel=Channel.GMAIL_API,
                                         envelope_to=("faiz@gmail.test",), source_ref="18c2f0a1"))
    (p,) = cap.parsed
    assert (p.org_id, p.channel, p.source_ref) == (ORG_A, Channel.GMAIL_API, "18c2f0a1")
    assert p.connecting_ip is None and p.envelope_to == ("faiz@gmail.test",)
    assert p.subject == "Urgent payment"                       # parser wahi, raasta koi bhi
    assert Path(p.raw_path).read_bytes() == raw                # kachi copy pehle save (FR-1.4)
    assert out.result == "nateeja" and not out.duplicate and out.email_id == p.email_id


async def test_given_email_id_is_kept(tmp_path):
    cap, eid = Capture(), uuid4()
    await IngestService(settings_for(tmp_path), cap).ingest(
        IngestRequest(raw=b"Subject: x\r\n\r\nhi", org_id=ORG_A, channel=Channel.SMTP, email_id=eid))
    assert cap.parsed[0].email_id == eid and cap.parsed[0].channel is Channel.SMTP


async def test_duplicate_is_not_scanned_again(tmp_path):
    cap = Capture()
    calls = []

    def seen(org, channel, ref):
        calls.append((org, channel, ref))
        return True

    out = await IngestService(settings_for(tmp_path), cap, seen).ingest(
        IngestRequest(raw=b"Subject: x\r\n\r\nhi", org_id=ORG_A, channel=Channel.GMAIL_API, source_ref="m1"))
    assert out.duplicate and cap.parsed == [] and calls == [(ORG_A, Channel.GMAIL_API, "m1")]
    assert not (tmp_path / "data" / "raw").exists()            # kuch save bhi nahi hua


async def test_no_source_ref_skips_duplicate_check(tmp_path):
    def seen(*a):
        raise AssertionError("SMTP par source_ref nahi, jaanch ki zaroorat nahi")

    cap = Capture()
    await IngestService(settings_for(tmp_path), cap, seen).ingest(
        IngestRequest(raw=b"Subject: x\r\n\r\nhi", org_id=ORG_A, channel=Channel.SMTP))
    assert len(cap.parsed) == 1


async def test_duplicate_check_failing_still_scans(tmp_path):
    def seen(*a):
        raise RuntimeError("DB band")

    cap = Capture()
    out = await IngestService(settings_for(tmp_path), cap, seen).ingest(
        IngestRequest(raw=b"Subject: x\r\n\r\nhi", org_id=ORG_A, channel=Channel.GMAIL_API, source_ref="m2"))
    assert not out.duplicate and len(cap.parsed) == 1


# ---- RelayAction (SMTP relay adapter) ----

class FakeDelivery:
    def __init__(self, fail=False):
        self.fail, self.sent = fail, []

    def deliver(self, raw, parsed, result):
        if self.fail:
            raise ConnectionRefusedError("Mailpit band")
        self.sent.append(raw)


def result_with(action: Disposition) -> ScanResult:
    return ScanResult(email_id=uuid4(), score=50.0, verdict=Verdict.MEDIUM, action=action,
                      config_version="t", scanned_at="2026-12-28T10:00:00Z", latency_ms=1.0)


def parsed_on_disk(tmp_path, make_email):
    path = tmp_path / "x.eml"
    path.write_bytes(b"Subject: x\r\n\r\nhi")
    return make_email(raw_path=str(path))


def test_relay_capabilities_reject_only_in_reject_mode():
    assert RelayAction(FakeDelivery()).capabilities == {Capability.DELIVER, Capability.QUARANTINE}
    assert Capability.REJECT in RelayAction(FakeDelivery(), reject_capable=True).capabilities


async def test_relay_delivers(tmp_path, make_email):
    d = FakeDelivery()
    rec = await RelayAction(d, "relay_mailpit").apply(parsed_on_disk(tmp_path, make_email), result_with(Disposition.DELIVER))
    assert (rec.adapter, rec.requested, rec.outcome) == ("relay_mailpit", Disposition.DELIVER, ActionOutcome.DONE)
    assert d.sent == [b"Subject: x\r\n\r\nhi"]


async def test_relay_failure_is_recorded_not_raised(tmp_path, make_email):
    rec = await RelayAction(FakeDelivery(fail=True)).apply(parsed_on_disk(tmp_path, make_email),
                                                           result_with(Disposition.DELIVER))
    assert rec.outcome is ActionOutcome.FAILED and "Mailpit band" in rec.detail["error"]


async def test_relay_quarantine_holds(tmp_path, make_email):
    d = FakeDelivery()
    rec = await RelayAction(d).apply(parsed_on_disk(tmp_path, make_email), result_with(Disposition.QUARANTINE))
    assert rec.outcome is ActionOutcome.DONE and d.sent == []


async def test_relay_block_is_downgraded_to_quarantine(tmp_path, make_email):
    d = FakeDelivery()
    rec = await RelayAction(d).apply(parsed_on_disk(tmp_path, make_email), result_with(Disposition.BLOCK))
    assert rec.outcome is ActionOutcome.DOWNGRADED and d.sent == []


# ---- asli DB: dobara scan ki rok ----

@pytest.fixture
def db_cleanup():
    from sqlalchemy import delete, text
    from sqlalchemy.exc import OperationalError

    from mailonix.db import Email, make_engine, session_scope
    eng = make_engine()
    try:
        with eng.connect() as c:
            c.execute(text("select 1"))
    except OperationalError:
        pytest.skip("PostgreSQL nahi mila: `docker compose up -d` chalao")
    ids: list = []
    yield ids
    with session_scope() as s:
        s.execute(delete(Email).where(Email.id.in_(ids)))
    eng.dispose()


async def test_store_seen_and_unique_source_ref(tmp_path, db_cleanup, make_email):
    from sqlalchemy.exc import IntegrityError

    from mailonix.gateway.store import SqlScanStore
    from mailonix.tenancy import DEFAULT_ORG_ID

    store, ref = SqlScanStore(), f"gmail-{uuid4()}"
    first = make_email(org_id=DEFAULT_ORG_ID, channel=Channel.GMAIL_API, source_ref=ref)
    db_cleanup.append(first.email_id)
    assert not store.seen(DEFAULT_ORG_ID, Channel.GMAIL_API, ref)
    store.save(first, result_with(Disposition.DELIVER).model_copy(update={"email_id": first.email_id}))
    assert store.seen(DEFAULT_ORG_ID, Channel.GMAIL_API, ref)
    assert not store.seen(DEFAULT_ORG_ID, Channel.SMTP, ref)          # raasta alag = alag email

    again = make_email(org_id=DEFAULT_ORG_ID, channel=Channel.GMAIL_API, source_ref=ref)
    db_cleanup.append(again.email_id)
    with pytest.raises(IntegrityError):                                # DB ki aakhri hifazat
        store.save(again, result_with(Disposition.DELIVER).model_copy(update={"email_id": again.email_id}))
