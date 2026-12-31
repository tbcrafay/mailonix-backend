"""B4 (Tareeqa 2, apna mail server): XFORWARD, companies mein baantna, wapsi ka raasta, 250/451/550, live jaanch.
Asli SMTP par (khaali port), DB ke baghair (DB loaders ki jagah dict). Ek DB wala test aakhir mein."""

import smtplib
import socket
import uuid
from pathlib import Path

import pytest

from mailonix.config import Settings
from mailonix.contracts import ActionOutcome, Disposition, ScanResult, Verdict
from mailonix.gateway.actions import (
    SMTP_NO_REJECT_REASON, SMTP_REJECT_ALLOWED, ActionRecord, Capability, RelayAction,
)
from mailonix.gateway.delivery import SmtpDelivery, make_delivery, received_header
from mailonix.gateway.replay import send_eml
from mailonix.gateway.smtp_server import (
    GatewayController, GatewayHandler, check_live_ready, count_scan_headers, is_trusted,
)
from mailonix.gateway.tenants import RouteBook, TenantResolver
from mailonix.tenancy import DEFAULT_ORG_ID
from tests.conftest import _make_email

SAMPLES = Path(__file__).parent / "samples"
ACME, BETA = uuid.UUID("11111111-1111-4111-8111-111111111111"), uuid.UUID("22222222-2222-4222-8222-222222222222")
DOMAINS = {"acme.test": ACME, "beta.test": BETA}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_settings(tmp_path, **kw) -> Settings:
    base = dict(_env_file=None, smtp_listen_host="127.0.0.1", smtp_listen_port=free_port(), data_dir=tmp_path / "data")
    base.update(kw)
    return Settings(**base)


class Fake:
    """`process` jo Processed jaisa jawab deta hai: har email ka ek ActionRecord (outcome hum chunte hain)."""

    def __init__(self, outcome=ActionOutcome.DONE, reply=None, action_for=None):
        self.got, self.outcome, self.reply, self.action_for = [], outcome, reply, action_for

    async def __call__(self, parsed):
        self.got.append(parsed)
        detail = {"smtp_reply": self.reply} if self.reply else {}
        if self.action_for is not None:
            return self.action_for(parsed)
        return type("P", (), {"action": ActionRecord("relay_test", Disposition.DELIVER, self.outcome, "x", detail)})()


@pytest.fixture
def gw(tmp_path):
    started = []

    def start(process=None, domains=None, **kw):
        settings = make_settings(tmp_path, **kw)
        process = process or Fake()
        tenants = TenantResolver(settings, loader=lambda verified_only: dict(domains if domains is not None else DOMAINS))
        c = GatewayController(GatewayHandler(settings, process, tenants=tenants), settings)
        c.start()
        started.append(c)
        return settings, process

    yield start
    for c in started:
        c.stop()


def send(settings, name="01_plain.eml", to=()):
    return send_eml((SAMPLES / name).read_bytes(), host="127.0.0.1", port=settings.smtp_listen_port, rcpt_to=to)


# ---- XFORWARD ----

def test_xforward_advertised_and_used_for_trusted_peer(gw):
    settings, proc = gw()
    with smtplib.SMTP("127.0.0.1", settings.smtp_listen_port, local_hostname="postfix.acme.test") as s:
        s.ehlo()
        assert s.has_extn("xforward") and "ADDR" in s.esmtp_features["xforward"]
        assert s.docmd("XFORWARD", "NAME=mail.evil.test ADDR=203.0.113.9 PROTO=ESMTP")[0] == 250
        assert s.docmd("XFORWARD", "HELO=evil.test SOURCE=REMOTE")[0] == 250     # kai lines jurti hain
        s.sendmail("ceo@evil.test", ["finance@acme.test"], (SAMPLES / "01_plain.eml").read_bytes())
    (p,) = proc.got
    assert p.connecting_ip == "203.0.113.9" and p.helo == "evil.test"


def test_xforward_resets_after_each_email(gw):
    settings, proc = gw()
    with smtplib.SMTP("127.0.0.1", settings.smtp_listen_port, local_hostname="postfix.acme.test") as s:
        s.ehlo()
        s.docmd("XFORWARD", "ADDR=203.0.113.9 HELO=evil.test")
        s.sendmail("a@x.test", ["finance@acme.test"], (SAMPLES / "01_plain.eml").read_bytes())
        s.sendmail("a@x.test", ["finance@acme.test"], (SAMPLES / "01_plain.eml").read_bytes())
    assert [p.connecting_ip for p in proc.got] == ["203.0.113.9", "127.0.0.1"]


def test_xforward_unavailable_ipv6_and_xtext(gw):
    settings, proc = gw()
    with smtplib.SMTP("127.0.0.1", settings.smtp_listen_port, local_hostname="postfix.acme.test") as s:
        s.ehlo()
        s.docmd("XFORWARD", "ADDR=IPV6:2001:db8::5 HELO=[UNAVAILABLE] NAME=a+2Bb.test")
        s.sendmail("a@x.test", ["finance@acme.test"], (SAMPLES / "01_plain.eml").read_bytes())
    (p,) = proc.got
    assert p.connecting_ip == "2001:db8::5" and p.helo == "postfix.acme.test"   # HELO nahi mila: connection ka


def test_xforward_refused_from_untrusted_peer(gw):
    settings, proc = gw(xforward_trusted_ips="10.9.9.0/24")
    with smtplib.SMTP("127.0.0.1", settings.smtp_listen_port, local_hostname="x.test") as s:
        s.ehlo()
        assert not s.has_extn("xforward")                                    # bataya bhi nahi
        assert s.docmd("XFORWARD", "ADDR=203.0.113.9")[0] == 550
        s.sendmail("a@x.test", ["finance@acme.test"], (SAMPLES / "01_plain.eml").read_bytes())
    assert proc.got[0].connecting_ip == "127.0.0.1"


def test_xforward_bad_attribute_and_after_mail(gw):
    settings, _ = gw()
    with smtplib.SMTP("127.0.0.1", settings.smtp_listen_port, local_hostname="x.test") as s:
        s.ehlo()
        assert s.docmd("XFORWARD", "COLOR=red")[0] == 501
        s.mail("a@x.test")
        assert s.docmd("XFORWARD", "ADDR=1.2.3.4")[0] == 503


def test_xclient_beats_xforward(gw):
    settings, proc = gw(lab_trust_xclient=True)
    with smtplib.SMTP("127.0.0.1", settings.smtp_listen_port, local_hostname="x.test") as s:
        s.ehlo()
        s.docmd("XFORWARD", "ADDR=203.0.113.9")
        s.docmd("XCLIENT", "ADDR=198.51.100.7")
        s.sendmail("a@x.test", ["finance@acme.test"], (SAMPLES / "01_plain.eml").read_bytes())
    assert proc.got[0].connecting_ip == "198.51.100.7"


def test_is_trusted_cidr_and_mapped():
    nets = make_settings(Path("."), xforward_trusted_ips="172.16.0.0/12, ::1").xforward_trusted_networks
    assert is_trusted("172.18.0.3", nets) and is_trusted("::ffff:172.18.0.3", nets) and is_trusted("::1", nets)
    assert not is_trusted("8.8.8.8", nets) and not is_trusted(None, nets) and not is_trusted("ghalat", nets)


# ---- Companies (TenantResolver) ----

def test_recipients_split_per_company(gw):
    settings, proc = gw()
    r = send(settings, to=("a@acme.test", "b@beta.test", "c@ACME.test", "d@other.test"))
    assert r.ok and r.message.count(",") == 2                               # teen email_id: acme, beta, default
    got = {p.org_id: p.envelope_to for p in proc.got}
    assert got == {ACME: ("a@acme.test", "c@ACME.test"), BETA: ("b@beta.test",), DEFAULT_ORG_ID: ("d@other.test",)}
    assert len({p.email_id for p in proc.got}) == 3 and len(list(settings.raw_dir.iterdir())) == 3


def test_live_refuses_unknown_domain_at_rcpt(gw):
    settings, proc = gw(smtp_mode="live")
    r = send(settings, to=("a@acme.test", "x@other.test"))
    assert r.ok and [p.envelope_to for p in proc.got] == [("a@acme.test",)]
    r = send(settings, to=("x@other.test",))
    assert not r.ok and r.code == 550


def test_live_uses_only_verified_domains():
    calls = []
    s = make_settings(Path("."), smtp_mode="live")
    TenantResolver(s, loader=lambda v: calls.append(v) or {}).org_for("a@b.test")
    TenantResolver(make_settings(Path(".")), loader=lambda v: calls.append(v) or {}).org_for("a@b.test")
    assert calls == [True, False]


def test_resolver_caches_and_survives_db_errors():
    now = [0.0]
    loads = []

    def loader(v):
        loads.append(now[0])
        if len(loads) == 2:
            raise ConnectionError("DB band")
        return {"acme.test": ACME}

    r = TenantResolver(make_settings(Path("."), tenant_cache_seconds=60), loader=loader, clock=lambda: now[0])
    assert r.org_for("a@acme.test") == ACME and r.org_for("b@acme.test") == ACME and loads == [0.0]
    now[0] = 61
    assert r.org_for("a@acme.test") == ACME          # DB toota: purani yaad
    now[0] = 130
    assert r.org_for("a@acme.test") == ACME and len(loads) == 3


# ---- Jawab: 250 / 451 / 550 / 554 ----

def test_delivery_failure_gives_451(gw):
    settings, _ = gw(process=Fake(outcome=ActionOutcome.FAILED))
    r = send(settings, to=("a@acme.test",))
    assert r.code == 451


def test_delivery_failure_250_when_tempfail_off(gw):
    settings, _ = gw(process=Fake(outcome=ActionOutcome.FAILED), smtp_tempfail_on_delivery_error=False)
    assert send(settings, to=("a@acme.test",)).code == 250


def test_reject_gives_550(gw):
    settings, _ = gw(process=Fake(reply=550), smtp_reject_mode="reject")
    r = send(settings, to=("a@acme.test",))
    assert r.code == 550 and "rejected" in r.message


def test_reject_allowed_only_for_single_company(gw):
    seen = []

    def action_for(parsed):
        seen.append(SMTP_REJECT_ALLOWED.get())
        return None

    settings, _ = gw(process=Fake(action_for=action_for), smtp_reject_mode="reject")
    send(settings, to=("a@acme.test",))
    send(settings, to=("a@acme.test", "b@beta.test"))
    settings2, _ = gw(process=Fake(action_for=action_for))          # quarantine mode
    send(settings2, to=("a@acme.test",))
    assert seen == [True, False, False, False]


def test_loop_detected(gw):
    settings, proc = gw()
    raw = b"X-Mailonix-Scan-Id: 1\r\n" * 3 + (SAMPLES / "01_plain.eml").read_bytes()
    r = send_eml(raw, host="127.0.0.1", port=settings.smtp_listen_port, rcpt_to=("a@acme.test",))
    assert r.code == 554 and proc.got == []
    assert count_scan_headers(b"Subject: x\r\n\r\nX-Mailonix-Scan-Id: body mein\r\n") == 0


# ---- RelayAction: reject + raaste ----

class FakeDelivery:
    def __init__(self, name="default", fail=False):
        self.name, self.fail, self.sent = name, fail, []

    def deliver(self, raw, parsed, result):
        if self.fail:
            raise ConnectionRefusedError("Postfix band")
        self.sent.append(parsed.envelope_to)

    def __repr__(self):
        return self.name


def _parsed(tmp_path, org=ACME):
    path = tmp_path / "x.eml"
    path.write_bytes(b"Subject: x\r\n\r\nhi")
    return _make_email(raw_path=str(path), org_id=org)


def _result(action):
    return ScanResult(email_id=uuid.uuid4(), score=50.0, verdict=Verdict.MEDIUM, action=action,
                      config_version="t", scanned_at="2026-12-28T10:00:00Z", latency_ms=1.0)


async def test_relay_block_rejects_only_when_capable_and_allowed(tmp_path):
    p = _parsed(tmp_path)
    capable = RelayAction(FakeDelivery(), reject_capable=True)
    assert Capability.REJECT in capable.capabilities
    why = SMTP_NO_REJECT_REASON.set("recipients kai companies ke")
    rec = await capable.apply(p, _result(Disposition.BLOCK))
    SMTP_NO_REJECT_REASON.reset(why)
    assert rec.outcome is ActionOutcome.DOWNGRADED and "kai companies" in rec.detail["why"]
    token = SMTP_REJECT_ALLOWED.set(True)
    try:
        rec = await capable.apply(p, _result(Disposition.BLOCK))
        assert rec.outcome is ActionOutcome.DONE and rec.detail["smtp_reply"] == 550
        rec = await RelayAction(FakeDelivery()).apply(p, _result(Disposition.BLOCK))
        assert rec.outcome is ActionOutcome.DOWNGRADED and "quarantine" in rec.detail["why"]
    finally:
        SMTP_REJECT_ALLOWED.reset(token)


async def test_relay_uses_company_route(tmp_path):
    default, acme = FakeDelivery("default"), FakeDelivery("acme-postfix")
    action = RelayAction(default, routes=lambda org: acme if org == ACME else default)
    rec = await action.apply(_parsed(tmp_path, ACME), _result(Disposition.DELIVER))
    assert rec.outcome is ActionOutcome.DONE and rec.detail["via"] == "acme-postfix" and acme.sent and not default.sent
    await action.apply(_parsed(tmp_path, BETA), _result(Disposition.DELIVER))
    assert default.sent


def test_routebook_default_and_company_route(tmp_path):
    from mailonix.vault import FernetVault
    from cryptography.fernet import Fernet
    vault = FernetVault(Fernet.generate_key().decode())
    routes = {ACME: {"host": "10.0.0.5", "port": 10026, "tls": "starttls", "username": "mx",
                     "password_enc": vault.seal("raaz")},
              BETA: {"host": "10.0.0.6", "port": 25, "tls": "none", "username": None, "password_enc": "x"}}
    s = make_settings(tmp_path, delivery="smtp", smtp_relay_host="relay.test", smtp_relay_port=2526)
    book = RouteBook(s, loader=lambda: routes, vault=vault)
    d = book.delivery_for(ACME)
    assert (d.host, d.port, d.tls, d.username, d.password) == ("10.0.0.5", 10026, "starttls", "mx", "raaz")
    assert "raaz" not in repr(d)
    assert (book.delivery_for(None).host, book.delivery_for(uuid.uuid4()).port) == ("relay.test", 2526)
    assert RouteBook(s, loader=lambda: routes).delivery_for(ACME) is not None   # vault nahi: phir bhi chalta
    assert RouteBook(s, loader=lambda: routes).delivery_for(ACME).host == "relay.test"


def test_make_delivery_modes(tmp_path):
    d = make_delivery(make_settings(tmp_path))
    assert (d.host, d.port, d.tls) == ("127.0.0.1", 1025, "none")
    d = make_delivery(make_settings(tmp_path, delivery="smtp", smtp_relay_tls="ssl", smtp_relay_port=465))
    assert (d.port, d.tls) == (465, "ssl")
    with pytest.raises(ValueError):
        SmtpDelivery("h", 1, "me", tls="kabhi")


def test_smtp_delivery_adds_received_and_verdict_headers(tmp_path):
    """Asli SMTP server (aiosmtpd) par bhej kar dekho kya pahuncha."""
    from aiosmtpd.controller import Controller

    got = []

    class Sink:
        async def handle_DATA(self, server, session, envelope):
            got.append(envelope)
            return "250 OK"

    port = free_port()
    c = Controller(Sink(), hostname="127.0.0.1", port=port)
    c.start()
    try:
        p = _parsed(tmp_path).model_copy(update={"connecting_ip": "203.0.113.9", "helo": "evil.test",
                                                 "envelope_from": "a@x.test", "envelope_to": ("f@acme.test",)})
        SmtpDelivery("127.0.0.1", port, "mx.mailonix.test").deliver(b"Subject: hi\r\n\r\nbody\r\n", p,
                                                                     _result(Disposition.DELIVER))
    finally:
        c.stop()
    (env,) = got
    body = env.content.decode()
    assert env.mail_from == "a@x.test" and env.rcpt_tos == ["f@acme.test"]
    assert body.startswith("Received: from evil.test ([203.0.113.9])\r\n\tby mx.mailonix.test (Mailonix)")
    assert "X-Mailonix-Scan-Id:" in body and body.endswith("body\r\n")


def test_received_header_without_ip(tmp_path):
    p = _parsed(tmp_path).model_copy(update={"connecting_ip": None, "helo": None})
    assert received_header(p, _result(Disposition.DELIVER), "mx").startswith("Received: from unknown\r\n\tby mx")


# ---- Live jaanch ----

def test_live_guard_lists_problems(tmp_path):
    s = make_settings(tmp_path, smtp_mode="live", lab_trust_xclient=True, xforward_trusted_ips="")
    problems = check_live_ready(s, TenantResolver(s, loader=lambda v: {}))
    assert len(problems) == 4          # TLS, XCLIENT, trusted IPs, koi domain nahi
    tls = dict(smtp_tls_cert_file="c.pem", smtp_tls_key_file="k.pem")
    ok = make_settings(tmp_path, smtp_mode="live", delivery="smtp", **tls)
    assert check_live_ready(ok, TenantResolver(ok, loader=lambda v: DOMAINS)) == []
    # DELIVERY=mailpit chalega agar har verified company ka apna raasta ho (maslan Google)
    mp = make_settings(tmp_path, smtp_mode="live", **tls)
    one_route = RouteBook(mp, loader=lambda: {ACME: {"host": "aspmx.l.google.com", "port": 25, "tls": "starttls"}})
    problems = check_live_ready(mp, TenantResolver(mp, loader=lambda v: DOMAINS), one_route)
    assert len(problems) == 1 and "1 company" in problems[0]
    all_routes = RouteBook(mp, loader=lambda: {o: {"host": "h", "port": 25, "tls": "starttls"} for o in (ACME, BETA)})
    assert check_live_ready(mp, TenantResolver(mp, loader=lambda v: DOMAINS), all_routes) == []


# ---- DB ke saath (tables + asli loaders) ----

def test_db_loaders(tmp_path):
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    from mailonix.db import Organization, OrgDomain, SmtpRoute, make_engine, session_scope
    try:
        with make_engine().connect() as c:
            c.execute(text("select 1"))
    except OperationalError:
        pytest.skip("PostgreSQL nahi mila: `docker compose up -d` chalao")
    from mailonix.gateway.tenants import load_domains_from_db, load_routes_from_db
    org = uuid.uuid4()
    with session_scope() as s:
        s.add(Organization(id=org, name=f"test-{org}", slug=f"test-{org.hex}"))
        s.flush()
        s.add_all([OrgDomain(org_id=org, domain=f"{org.hex[:8]}-v.test", verified=True),
                   OrgDomain(org_id=org, domain=f"{org.hex[:8]}-u.test"),
                   SmtpRoute(org_id=org, host="10.0.0.5", port=10026)])
    try:
        assert load_domains_from_db(True).get(f"{org.hex[:8]}-u.test") is None
        assert load_domains_from_db(False)[f"{org.hex[:8]}-u.test"] == org
        assert load_routes_from_db()[org]["port"] == 10026
    finally:
        with session_scope() as s:
            s.delete(s.get(Organization, org))
