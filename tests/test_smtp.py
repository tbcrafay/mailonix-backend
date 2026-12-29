"""SMTP proxy + replay (WP1): asli SMTP par, ek khaali port par proxy chala kar."""

import socket
from pathlib import Path

import pytest

from mailonix.config import Settings
from mailonix.gateway.replay import envelope_from_headers, send_eml
from mailonix.gateway.smtp_server import GatewayController, GatewayHandler

SAMPLES = Path(__file__).parent / "samples"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def gateway(tmp_path):
    """Proxy chalao; `received` mein har parse hui email aati hai. Settings test mein badal sakte ho."""
    started = []

    def start(process=None, **overrides):
        settings = Settings(_env_file=None, smtp_listen_host="127.0.0.1", smtp_listen_port=free_port(),
                            data_dir=tmp_path / "data", **overrides)
        received = []

        async def capture(parsed):
            received.append(parsed)

        controller = GatewayController(GatewayHandler(settings, process or capture), settings)
        controller.start()
        started.append(controller)
        return settings, received

    yield start
    for c in started:
        c.stop()


def send(settings, name, **kw):
    return send_eml((SAMPLES / name).read_bytes(), host=settings.smtp_listen_host,
                    port=settings.smtp_listen_port, **kw)


def test_email_accepted_saved_and_parsed(gateway):
    settings, received = gateway()
    r = send(settings, "04_reply_to_mismatch.eml")
    assert r.ok and r.code == 250
    (p,) = received
    assert p.reply_to == "ceo.private@freemail.test"
    assert p.envelope_from == "ceo@ssuet-lab.test" and p.envelope_to == ("finance@ssuet-lab.test",)
    assert p.connecting_ip == "127.0.0.1"           # XCLIENT ke baghair asli socket IP
    raw = Path(p.raw_path)
    assert raw.parent == settings.raw_dir and raw.name == f"{p.email_id}.eml"
    assert raw.read_bytes() == (SAMPLES / "04_reply_to_mismatch.eml").read_bytes()   # bilkul wahi bytes
    assert str(p.email_id) in r.message


def test_all_samples_replay(gateway):
    settings, received = gateway()
    results = [send(settings, f.name) for f in sorted(SAMPLES.glob("*.eml"))]
    assert all(r.ok for r in results) and len(received) == 8
    assert len(list(settings.raw_dir.iterdir())) == 8


def test_attachment_lands_in_attachments_dir(gateway):
    settings, received = gateway()
    send(settings, "03_attachment_pdf.eml")
    (att,) = received[0].attachments
    assert Path(att.stored_path).parent == settings.attachments_dir


def test_xclient_trusted_in_lab(gateway):
    settings, received = gateway(lab_trust_xclient=True)
    r = send(settings, "01_plain.eml", client_ip="203.0.113.10", helo="mail.ssuet-lab.test")
    assert r.ok
    assert (received[0].connecting_ip, received[0].helo) == ("203.0.113.10", "mail.ssuet-lab.test")


def test_xclient_refused_when_not_lab(gateway):
    settings, received = gateway(lab_trust_xclient=False)
    r = send(settings, "01_plain.eml", client_ip="203.0.113.10")
    assert not r.ok and r.code == 550 and received == []


def test_accept_domains_blocks_relay(gateway):
    settings, received = gateway(accept_domains="ssuet-lab.test")
    assert send(settings, "01_plain.eml").ok                                   # finance@ssuet-lab.test
    r = send(settings, "01_plain.eml", rcpt_to=("someone@gmail.test",))
    assert not r.ok and len(received) == 1


def test_accept_domains_case_insensitive(gateway):
    settings, received = gateway(accept_domains="SSUET-Lab.Test")
    assert send(settings, "08_upper_case.eml").ok                             # Student@SSUET-Lab.Test


def test_fail_open_when_processing_breaks(gateway):
    async def broken(parsed):
        raise RuntimeError("andar kuch toot gaya")

    settings, _ = gateway(process=broken, smtp_tempfail_on_delivery_error=False)
    r = send(settings, "01_plain.eml")
    assert r.ok and r.code == 250                                             # email qubool
    assert len(list(settings.raw_dir.iterdir())) == 1                         # aur mehfooz


def test_tempfail_when_processing_breaks(gateway):
    """B4 default: andar kuch toote to 451, taake Postfix email rakh kar dobara bheje (gum na ho)."""
    async def broken(parsed):
        raise RuntimeError("andar kuch toot gaya")

    settings, _ = gateway(process=broken)
    r = send(settings, "01_plain.eml")
    assert not r.ok and r.code == 451
    assert len(list(settings.raw_dir.iterdir())) == 1                         # kachi copy phir bhi


def test_too_big_message_refused(gateway):
    settings, received = gateway(max_message_bytes=200)
    r = send(settings, "02_html_links.eml")
    assert not r.ok and received == []


def test_no_recipient_is_reported(gateway):
    settings, _ = gateway()
    r = send_eml(b"From: a@b.test\r\nSubject: x\r\n\r\nbody", host=settings.smtp_listen_host,
                 port=settings.smtp_listen_port)
    assert not r.ok and "recipient" in r.message


def test_envelope_from_headers():
    sender, rcpts = envelope_from_headers((SAMPLES / "01_plain.eml").read_bytes())
    assert sender == "ali@ssuet-lab.test"
    assert rcpts == ("finance@ssuet-lab.test", "hr@ssuet-lab.test")


def test_proxy_down_is_reported():
    r = send_eml((SAMPLES / "01_plain.eml").read_bytes(), host="127.0.0.1", port=free_port(), timeout=2)
    assert not r.ok and r.code is None


def test_server_uses_configured_hostname(gateway):
    """Proxy apna naam setting se batata hai, DNS (getfqdn) se nahi poochta (Windows par ~2 s bachte hain)."""
    import smtplib

    settings, _ = gateway(smtp_hostname="mx.mailonix.test")
    with smtplib.SMTP(settings.smtp_listen_host, settings.smtp_listen_port, local_hostname="t.test", timeout=5) as smtp:
        code, banner = smtp.ehlo()
    assert code == 250 and banner.decode().startswith("mx.mailonix.test")
