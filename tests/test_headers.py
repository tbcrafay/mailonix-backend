"""Metadata helpers (mailonix.headers): asli parse hui email par aur toote headers par."""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from mailonix.gateway.parser import parse_email
from mailonix.headers import header, headers_all, parse_received, received_hops, sent_at

SAMPLES = Path(__file__).parent / "samples"


@pytest.fixture
def plain(tmp_path):
    path = SAMPLES / "01_plain.eml"
    return parse_email(path.read_bytes(), raw_path=str(path), attachments_dir=tmp_path)


def test_header_lookup_ignores_case(plain):
    assert header(plain, "message-id") == "<plain-01@ssuet-lab.test>"
    assert header(plain, "X-Nahi-Hai") is None


def test_headers_all_keeps_order(plain):
    values = headers_all(plain, "received")
    assert len(values) == 2 and "mx.ssuet-lab.test" in values[0]


def test_received_hops(plain):
    top, bottom = received_hops(plain)
    assert (top.from_host, top.from_ip, top.by_host, top.protocol) == (
        "mail.ssuet-lab.test", "203.0.113.10", "mx.ssuet-lab.test", "ESMTP")
    assert top.at == datetime(2026, 11, 23, 5, 0, 2, tzinfo=timezone.utc)   # +0500 se UTC
    assert (bottom.from_host, bottom.from_ip, bottom.protocol) == ("laptop.ssuet-lab.test", "192.168.1.20", "ESMTPSA")


def test_sent_at_is_utc(plain):
    assert sent_at(plain) == datetime(2026, 11, 23, 5, 0, 0, tzinfo=timezone.utc)


def test_ipv6_received():
    hop = parse_received("from a.test (a.test [IPv6:2001:db8::1]) by b.test with ESMTPS; Mon, 23 Nov 2026 10:00:00 +0000")
    assert hop.from_ip == "2001:db8::1" and hop.by_host == "b.test"


def test_ip_only_from_the_from_part():
    hop = parse_received("from x.test by y.test ([198.51.100.7]) with SMTP; Mon, 23 Nov 2026 10:00:00 +0000")
    assert hop.from_ip is None   # yeh IP "by" wale server ka hai


@pytest.mark.parametrize("raw", ["", "kachra", "from", ";;;", "from a by b; nahi-waqt"])
def test_broken_received_never_crashes(raw):
    hop = parse_received(raw)
    assert hop.raw == raw and hop.at is None


def test_garbage_date_is_none(tmp_path):
    e = parse_email(b"From: a@b.test\r\nDate: kal shaam\r\n\r\nx", raw_path="x", attachments_dir=tmp_path)
    assert sent_at(e) is None
