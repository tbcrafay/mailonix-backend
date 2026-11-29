"""Parser (WP1): har test email (tests/samples/) ka nateeja, aur kabhi crash na hona (S12)."""

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from mailonix.addresses import address_key, domain_of
from mailonix.checks.header_auth import HeaderAuthCheck
from mailonix.contracts import AttachmentDisposition, LinkSource, ParsedEmail, ParseStatus
from mailonix.gateway.parser import parse_email

SAMPLES = Path(__file__).parent / "samples"


@pytest.fixture
def parse(tmp_path):
    def _parse(name: str, **kw) -> ParsedEmail:
        path = SAMPLES / name
        return parse_email(path.read_bytes(), raw_path=str(path), attachments_dir=tmp_path / "att", **kw)
    return _parse


def test_all_samples_present():
    assert len(sorted(SAMPLES.glob("*.eml"))) == 8


# ---- har namoona ----

def test_plain(parse):
    e = parse("01_plain.eml")
    assert e.parse_status is ParseStatus.OK and e.parse_defects == ()
    assert (e.from_name, e.from_addr) == ("Ali Khan", "ali@ssuet-lab.test")
    assert e.to == ("finance@ssuet-lab.test",) and e.cc == ("hr@ssuet-lab.test",)
    assert e.subject == "Weekly report"
    assert e.message_id == "<plain-01@ssuet-lab.test>"
    assert "\r" not in e.body_text and e.body_html is None
    assert [(l.url, l.source) for l in e.links] == [("https://drive.ssuet-lab.test/reports/week47", LinkSource.TEXT)]


def test_headers_keep_order_and_duplicates(parse):
    e = parse("01_plain.eml")
    names = [h.name for h in e.headers]
    assert names[:2] == ["Received", "Received"]
    assert "mx.ssuet-lab.test" in e.headers[0].value and "mail.ssuet-lab.test with ESMTPSA" in e.headers[1].value


def test_html_links_keep_anchor_text(parse):
    e = parse("02_html_links.eml")
    html_links = [(l.url, l.anchor_text) for l in e.links if l.source is LinkSource.HTML_HREF]
    # dikhne wala text paypal.com, asal href paypa1-support: FR-4.3 isi ko pakrega
    assert ("http://paypa1-support.test/verify?id=77", "https://www.paypal.com/verify") in html_links
    assert ("https://www.paypal.com/help", "Help Center") in html_links
    assert all(url for url, _ in html_links)  # <a name=...> bina href ke nahi aata
    assert e.body_text and e.body_html


def test_attachment_saved_not_executed(parse, tmp_path):
    e = parse("03_attachment_pdf.eml")
    (att,) = e.attachments
    assert att.filename == "invoice_nov.pdf" and att.content_type == "application/pdf"
    assert att.disposition is AttachmentDisposition.ATTACHMENT
    stored = Path(att.stored_path)
    assert stored.parent == tmp_path / "att" and stored.name == att.sha256
    assert stored.read_bytes().startswith(b"%PDF") and att.size == stored.stat().st_size


def test_same_attachment_stored_once(parse, tmp_path):
    a = parse("03_attachment_pdf.eml").attachments[0]
    b = parse("03_attachment_pdf.eml").attachments[0]
    assert a.stored_path == b.stored_path
    assert len(list((tmp_path / "att").iterdir())) == 1


def test_reply_to_mismatch_reaches_header_auth(parse):
    e = parse("04_reply_to_mismatch.eml")
    assert e.reply_to == "ceo.private@freemail.test"


async def test_header_auth_on_real_parsed_email(parse):
    sig = await HeaderAuthCheck().run(parse("04_reply_to_mismatch.eml"))
    assert sig.value == 0.6 and sig.reasons[0].code == "reply_to_mismatch"
    sig = await HeaderAuthCheck().run(parse("01_plain.eml"))
    assert sig.value == 0.0


def test_encodings_decoded(parse):
    e = parse("05_encodings.eml")
    assert e.parse_status is ParseStatus.OK
    assert e.subject == "فوری: تنخواہ کی تفصیل"
    assert e.from_name == "ایچ آر ڈیپارٹمنٹ"
    assert e.body_text.startswith("السلام عليكم")          # windows-1256 + quoted-printable
    assert "تنخواہ" in e.body_html                            # base64 utf-8
    assert ("https://hr.ssuet-lab.test/salary", "تفصیل") in [(l.url, l.anchor_text) for l in e.links]


def test_broken_mime_is_partial_not_crash(parse):
    e = parse("06_broken_mime.eml")
    assert e.parse_status is ParseStatus.PARTIAL
    assert "multipart_without_parts" in e.parse_defects
    assert "Yeh hissa ghalat boundary" in e.body_text
    assert e.from_addr == "broken@sender.test"


async def test_no_from_is_partial_and_check_abstains(parse):
    e = parse("07_no_from.eml")
    assert e.from_addr is None and e.parse_status is ParseStatus.PARTIAL
    assert "no_from_address" in e.parse_defects
    sig = await HeaderAuthCheck().run(e)
    assert sig.status.value == "abstained"


def test_case_is_preserved(parse):
    """Faisla 2026-11-23: parser kuch chhote huroof mein nahi karta."""
    e = parse("08_upper_case.eml")
    assert e.from_name == "SECURITY TEAM"
    assert e.from_addr == "Security@PayPal-Support.TEST"
    assert e.reply_to == "Verify@PayPal-Support.TEST"
    assert e.to == ("Student@SSUET-Lab.Test",)
    assert e.subject == "URGENT: VERIFY YOUR ACCOUNT NOW"
    assert e.links[0].url == "HTTPS://PAYPAL-SUPPORT.TEST/LOGIN"


async def test_case_does_not_break_comparison(parse):
    """From aur Reply-To ka domain sirf case mein alag: mismatch nahi."""
    sig = await HeaderAuthCheck().run(parse("08_upper_case.eml"))
    assert sig.value == 0.0


# ---- envelope wali cheezein parser bahar se leta hai ----

def test_envelope_fields_passed_through(parse):
    eid = uuid4()
    when = datetime(2026, 11, 23, 5, 0, tzinfo=timezone.utc)
    e = parse("01_plain.eml", email_id=eid, received_at=when, connecting_ip="203.0.113.10",
              helo="mail.ssuet-lab.test", envelope_from="ali@ssuet-lab.test",
              envelope_to=("finance@ssuet-lab.test",))
    assert (e.email_id, e.received_at, e.connecting_ip, e.helo) == (eid, when, "203.0.113.10", "mail.ssuet-lab.test")
    assert e.envelope_from == "ali@ssuet-lab.test" and e.envelope_to == ("finance@ssuet-lab.test",)
    assert e.raw_path.endswith("01_plain.eml")


# ---- kabhi crash nahi (S12) ----

@pytest.mark.parametrize("raw", [
    b"",
    b"\x00\xff\xfe\x00 kachra",
    b"Subject: sirf header\r\n",
    b"From: <>\r\nTo: ,,,\r\nSubject: =?utf-8?b?!!!ghalat?=\r\n\r\nbody",
    b"Content-Type: text/plain; charset=nahi-hai-koi\r\nFrom: a@b.test\r\n\r\n\xe9\xe8",
    b"From: a@b.test\r\nContent-Type: multipart/mixed\r\n\r\nboundary hi nahi",
    b"From: a@b.test\r\n" + b"X-Long: " + b"a" * 100_000 + b"\r\n\r\nbody",
])
def test_never_crashes(raw, tmp_path):
    e = parse_email(raw, raw_path="x.eml", attachments_dir=tmp_path)
    assert isinstance(e, ParsedEmail)


def test_empty_is_raw_fallback(tmp_path):
    e = parse_email(b"", raw_path="x.eml", attachments_dir=tmp_path)
    assert e.parse_status is ParseStatus.RAW_FALLBACK


# ---- addresses helper ----

@pytest.mark.parametrize("given,key,domain", [
    ("Ali <ALI@SSUET-Lab.Test>", "ali@ssuet-lab.test", "ssuet-lab.test"),
    ("Security@PayPal-Support.TEST", "security@paypal-support.test", "paypal-support.test"),
    ("<x@y.test>", "x@y.test", "y.test"),
    ("no-at-sign", None, None),
    ("", None, None),
    (None, None, None),
])
def test_address_helpers(given, key, domain):
    assert address_key(given) == key
    assert domain_of(given) == domain
