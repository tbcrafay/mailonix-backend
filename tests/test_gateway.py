"""B5 (Tareeqa 1, Mailonix gateway): STARTTLS, auto (550 ya quarantine), domain ki tasdeeq, lab cert, replay TLS."""

import smtplib
import ssl
import uuid
from pathlib import Path

import pytest

from mailonix.contracts import ActionOutcome, Disposition
from mailonix.gateway.actions import SMTP_NO_REJECT_REASON, SMTP_REJECT_ALLOWED, ActionRecord
from mailonix.gateway.domains import DnsLookupError, DomainVerifier, dns_txt_lookup, verification_token
from mailonix.gateway.replay import send_eml
from mailonix.gateway.smtp_server import GatewayController, GatewayHandler
from mailonix.gateway.tenants import TenantResolver
from mailonix.gateway.tls import make_self_signed, server_tls_context
from tests.test_mailserver import ACME, DOMAINS, SAMPLES, make_settings

KEY = "x" * 44


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    d = tmp_path_factory.mktemp("tls")
    make_self_signed(d / "lab.crt", d / "lab.key", "mailonix.lab.test", days=2)
    return dict(smtp_tls_cert_file=str(d / "lab.crt"), smtp_tls_key_file=str(d / "lab.key"))


class Recorder:
    """process: har email par 550 ki ijazat aur wajah yaad rakho, ActionRecord lautao."""

    def __init__(self, reply=None):
        self.got, self.allowed, self.why, self.reply = [], [], [], reply

    async def __call__(self, parsed):
        self.got.append(parsed)
        self.allowed.append(SMTP_REJECT_ALLOWED.get())
        self.why.append(SMTP_NO_REJECT_REASON.get())
        detail = {"smtp_reply": 550} if self.reply and SMTP_REJECT_ALLOWED.get() else {}
        return type("P", (), {"action": ActionRecord("relay", Disposition.BLOCK, ActionOutcome.DONE, "x", detail)})()


@pytest.fixture
def gw(tmp_path):
    started = []

    def start(process=None, **kw):
        settings = make_settings(tmp_path, **kw)
        process = process or Recorder()
        tenants = TenantResolver(settings, loader=lambda v: dict(DOMAINS))
        c = GatewayController(GatewayHandler(settings, process, tenants=tenants), settings)
        c.start()
        started.append(c)
        return settings, process, c

    yield start
    for c in started:
        c.stop()


def send(settings, **kw):
    return send_eml((SAMPLES / "01_plain.eml").read_bytes(), host="127.0.0.1", port=settings.smtp_listen_port,
                    rcpt_to=("a@acme.test",), **kw)


def _no_verify():
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    return ctx


# ---- STARTTLS ----

def test_starttls_offered_and_used(gw, cert):
    settings, proc, c = gw(**cert)
    assert c.tls_enabled
    r = send(settings, starttls=True)
    assert r.ok and len(proc.got) == 1
    with smtplib.SMTP("127.0.0.1", settings.smtp_listen_port, local_hostname="x.test") as s:
        s.ehlo()
        assert s.has_extn("starttls")
        s.starttls(context=_no_verify())
        s.ehlo()
        assert s.sock.version() in ("TLSv1.2", "TLSv1.3")


def test_no_cert_no_starttls(gw):
    settings, _, c = gw()
    assert not c.tls_enabled
    with smtplib.SMTP("127.0.0.1", settings.smtp_listen_port, local_hostname="x.test") as s:
        s.ehlo()
        assert not s.has_extn("starttls")


def test_require_starttls_except_trusted_relay(gw, cert):
    settings, proc, _ = gw(smtp_require_starttls=True, xforward_trusted_ips="10.9.9.0/24", **cert)
    r = send(settings)
    assert not r.ok and r.code == 530 and "STARTTLS" in r.message
    assert proc.got == []
    assert send(settings, starttls=True).ok
    settings2, proc2, _ = gw(smtp_require_starttls=True, **cert)          # 127.0.0.1 = trusted relay
    assert send(settings2).ok and len(proc2.got) == 1


def test_xclient_after_starttls(gw, cert):
    settings, proc, _ = gw(lab_trust_xclient=True, **cert)
    assert send(settings, starttls=True, client_ip="203.0.113.9", helo="mail.evil.test").ok
    assert proc.got[0].connecting_ip == "203.0.113.9" and proc.got[0].helo == "mail.evil.test"


def test_tls_context_validation(tmp_path, cert):
    assert server_tls_context(make_settings(tmp_path)) is None
    assert server_tls_context(make_settings(tmp_path, **cert)) is not None
    with pytest.raises(ValueError, match="dono"):
        server_tls_context(make_settings(tmp_path, smtp_tls_cert_file=cert["smtp_tls_cert_file"]))
    with pytest.raises(ValueError, match="nahi mili"):
        server_tls_context(make_settings(tmp_path, smtp_tls_cert_file="nahi.crt", smtp_tls_key_file="nahi.key"))


# ---- auto: 550 ya quarantine ----

def test_auto_direct_internet_allows_550(gw):
    """XCLIENT = lab mein internet ka kirdar: 550 ki ijazat, aur jawab 550."""
    settings, proc, _ = gw(process=Recorder(reply=True), lab_trust_xclient=True)
    r = send(settings, client_ip="203.0.113.9")
    assert proc.allowed == [True] and r.code == 550


def test_auto_untrusted_peer_is_direct(gw):
    settings, proc, _ = gw(xforward_trusted_ips="10.9.9.0/24")            # 127.0.0.1 trusted nahi = internet
    send(settings)
    assert proc.allowed == [True]


def test_auto_trusted_relay_quarantines(gw):
    settings, proc, _ = gw(process=Recorder(reply=True))                   # 127.0.0.1 = company ka Postfix
    r = send(settings)
    assert proc.allowed == [False] and "backscatter" in proc.why[0] and r.code == 250


def test_auto_relay_even_without_xforward(gw):
    """Postfix XFORWARD bhool jaye tab bhi relay hi maana jaye (IP se pehchaan)."""
    settings, proc, _ = gw()
    with smtplib.SMTP("127.0.0.1", settings.smtp_listen_port, local_hostname="postfix.acme.test") as s:
        s.sendmail("a@x.test", ["a@acme.test"], (SAMPLES / "01_plain.eml").read_bytes())
    assert proc.allowed == [False]


def test_modes_quarantine_and_reject(gw):
    settings, proc, _ = gw(smtp_reject_mode="quarantine", xforward_trusted_ips="10.9.9.0/24")
    send(settings)
    settings2, proc2, _ = gw(smtp_reject_mode="reject")                    # relay se bhi (operator ki zimmedari)
    send(settings2)
    assert proc.allowed == [False] and "quarantine" in proc.why[0] and proc2.allowed == [True]


# ---- Domain ki tasdeeq ----

def test_token_is_stable_and_scoped():
    t1 = verification_token(KEY, ACME, "acme.com")
    assert t1 == verification_token(KEY, ACME, "ACME.com") and len(t1) == 32
    assert t1 != verification_token(KEY, uuid.uuid4(), "acme.com") != verification_token("y" * 44, ACME, "acme.com")
    with pytest.raises(ValueError):
        verification_token("", ACME, "acme.com")


def test_verifier_checks_txt(tmp_path):
    s = make_settings(tmp_path, encryption_key=KEY)
    want = DomainVerifier(s).expected(ACME, "acme.com")
    assert want.startswith("mailonix-verify=")
    seen = []

    def lookup(domain):
        seen.append(domain)
        return ["v=spf1 -all", f'"{want}"']
    assert DomainVerifier(s, lookup).check(ACME, "acme.com") and seen == ["acme.com"]
    assert not DomainVerifier(s, lambda d: ["v=spf1 -all"]).check(ACME, "acme.com")
    assert not DomainVerifier(s, lambda d: []).check(ACME, "acme.com")
    custom = make_settings(tmp_path, encryption_key=KEY, domain_verify_prefix="acme-proof")
    assert DomainVerifier(custom).expected(ACME, "acme.com").startswith("acme-proof=")


def test_dns_lookup_errors(tmp_path, monkeypatch):
    import dns.exception
    import dns.resolver

    def fake_resolve(self, name, rdtype):
        if name == "gum.test":
            raise dns.resolver.NXDOMAIN()
        raise dns.exception.Timeout()
    monkeypatch.setattr(dns.resolver.Resolver, "resolve", fake_resolve)
    lookup = dns_txt_lookup(make_settings(tmp_path, dns_nameservers="1.1.1.1, 8.8.8.8", dns_timeout_seconds=1))
    assert lookup("gum.test") == []
    with pytest.raises(DnsLookupError):
        lookup("acme.com")


def test_check_domain_db(tmp_path):
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError, ProgrammingError

    from mailonix.db import Organization, make_engine, session_scope
    from mailonix.gateway import tenants
    try:
        with make_engine().connect() as c:
            c.execute(text("select verified_at from org_domains limit 1"))
    except (OperationalError, ProgrammingError):
        pytest.skip("PostgreSQL ya B5 migration nahi: `docker compose up -d` aur `alembic upgrade head`")
    slug = f"t-{uuid.uuid4().hex[:10]}"
    domain = f"{slug}.test"
    s = make_settings(tmp_path, encryption_key=KEY)
    try:
        org_id = tenants.add_domain(slug, domain, create_name="Test Co")
        assert tenants.domain_owner(domain) == (org_id, False)
        assert not tenants.check_domain(domain, DomainVerifier(s, lambda d: []))
        good = DomainVerifier(s, lambda d: [DomainVerifier(s).expected(org_id, domain)])
        assert tenants.check_domain(domain, good)
        assert tenants.domain_owner(domain) == (org_id, True)
        row = [r for r in tenants.overview() if r["slug"] == slug][0]
        assert row["domains"][0][2] is not None                              # verified_at bhar gaya
        with pytest.raises(LookupError):
            tenants.check_domain("koi-aur.test", good)
    finally:
        with session_scope() as db:
            org = db.query(Organization).filter_by(slug=slug).one_or_none()
            if org:
                db.delete(org)


def test_lab_cert_script_files(tmp_path):
    make_self_signed(tmp_path / "a.crt", tmp_path / "a.key", "mailonix.lab.test", days=1)
    from cryptography import x509
    c = x509.load_pem_x509_certificate((tmp_path / "a.crt").read_bytes())
    assert "mailonix.lab.test" in c.subject.rfc4514_string()
    assert b"PRIVATE KEY" in (tmp_path / "a.key").read_bytes()
