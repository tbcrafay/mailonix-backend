"""Kisi bhi .eml ka poora ParsedEmail dikhata hai: parser ne kya nikala, metadata samet.

    python scripts/show_email.py tests/samples/02_html_links.eml
    python scripts/show_email.py tests/samples/01_plain.eml --body 1000

Attachments ek temporary folder mein jati hain aur aakhir mein mita di jati hain.
"""

import argparse
import tempfile
from pathlib import Path

from mailonix.gateway.parser import parse_email
from mailonix.headers import received_hops, sent_at


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("eml", type=Path)
    ap.add_argument("--body", type=int, default=300, help="body ke kitne characters dikhane hain")
    args = ap.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        e = parse_email(args.eml.read_bytes(), raw_path=str(args.eml), attachments_dir=Path(tmp))

    def show(label: str, value) -> None:
        print(f"  {label:<14}{value}")

    print(f"\n== {args.eml.name}")
    show("parse_status", e.parse_status.value)
    show("defects", list(e.parse_defects) or "-")

    print("\nKaun, kisko")
    show("from", f"{e.from_name!r} <{e.from_addr}>")
    show("reply_to", e.reply_to)
    show("to", list(e.to))
    show("cc", list(e.cc))
    show("subject", repr(e.subject))
    show("message_id", e.message_id)

    print("\nMetadata")
    show("sent_at", f"{sent_at(e)}   (Date header; bhejne wale ka dawa)")
    show("received_at", f"{e.received_at}   (hum tak kab pahunchi; replay/proxy deta hai)")
    show("connecting_ip", e.connecting_ip)
    hops = received_hops(e)
    show("received hops", len(hops))
    for i, h in enumerate(hops, 1):
        print(f"    {i}. from {h.from_host} [{h.from_ip}] by {h.by_host} ({h.protocol}) at {h.at}")
    print(f"  headers ({len(e.headers)}):")
    for h in e.headers:
        value = h.value if len(h.value) <= 90 else h.value[:87] + "..."
        print(f"    {h.name}: {value}")

    print("\nBody")
    text = (e.body_text or "")[: args.body]
    show("text", repr(text) if text else "-")
    show("html", f"{len(e.body_html)} characters" if e.body_html else "-")

    print(f"\nLinks ({len(e.links)})")
    for link in e.links:
        print(f"    [{link.source.value}] {link.url}" + (f"   dikhne wala text: {link.anchor_text!r}" if link.anchor_text else ""))

    print(f"\nAttachments ({len(e.attachments)})")
    for a in e.attachments:
        print(f"    {a.filename}  {a.content_type}  {a.size} bytes  {a.disposition.value}  sha256={a.sha256[:16]}...")


if __name__ == "__main__":
    main()
