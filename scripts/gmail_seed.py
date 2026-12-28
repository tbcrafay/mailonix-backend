"""Test emails seedha jure hue Gmail mailbox ki inbox mein daalna (rehearsal). B2b.

Jaali sender account banaye baghair har qisam ki khatarnak email test karne ke liye: hamari banayi hui
.eml files (maslan tests/samples/04_reply_to_mismatch.eml) Gmail API `messages.insert` se inbox mein jati
hain. Gmail inhein nayi email ki tarah history mein dikhata hai, to connector inhein utha kar scan karta hai.

Istemal (connector doosri window mein chal raha ho):
    python scripts/gmail_seed.py --mailbox aap@gmail.com tests/samples/04_reply_to_mismatch.eml
    python scripts/gmail_seed.py --mailbox aap@gmail.com tests/samples          # folder ki sab .eml

Note: yeh emails Gmail ki apni spam jaanch se nahi guzartin (seedha inbox). Asli raasta dekhna ho to
kisi doosre account se normal email bhejein.
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import httpx  # noqa: E402

from mailonix.config import get_settings  # noqa: E402
from mailonix.connectors.gmail.client import GmailClient  # noqa: E402
from mailonix.connectors.gmail.mailboxes import MailboxRepo  # noqa: E402
from mailonix.connectors.gmail.oauth import AccessTokenProvider, load_client  # noqa: E402
from mailonix.vault import FernetVault  # noqa: E402


async def seed(mailbox: str, files: list[Path]) -> None:
    s = get_settings()
    rec = next((r for r in MailboxRepo().list() if r.email == mailbox.lower()), None)
    if rec is None:
        sys.exit(f"{mailbox} juda hua (active) nahi. Pehle: python scripts/gmail_connect.py")
    oauth = load_client(s.google_oauth_client_file)
    async with httpx.AsyncClient(timeout=30) as http:
        client = GmailClient(http, AccessTokenProvider(http, oauth, FernetVault(s.encryption_key).open(rec.refresh_token_enc)))
        for f in files:
            mid = await client.insert(f.read_bytes(), ["INBOX", "UNREAD"])
            print(f"inbox mein: {f.name:<32} message {mid}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Test .eml files Gmail inbox mein daalna")
    ap.add_argument("--mailbox", required=True)
    ap.add_argument("paths", nargs="+", type=Path)
    args = ap.parse_args()
    files: list[Path] = []
    for p in args.paths:
        files += sorted(p.glob("*.eml")) if p.is_dir() else [p]
    asyncio.run(seed(args.mailbox, files))


if __name__ == "__main__":
    main()
