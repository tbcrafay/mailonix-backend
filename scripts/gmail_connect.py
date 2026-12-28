"""Gmail mailbox ko Mailonix se jorna (rehearsal: Desktop client + localhost). B2b.

Istemal (project folder, venv on):
    python scripts/gmail_connect.py                          # "default" company mein jorna
    python scripts/gmail_connect.py --org org-b --org-name "Org B"   # nayi company bana kar us mein
    python scripts/gmail_connect.py --list                   # jure hue mailboxes aur un ki halat

Kya hota hai:
    1. Browser mein Google ka page khulta hai (jis account se jorna hai us se login; "test users" mein hona chahiye).
       Testing app hai, is liye "Google hasn't verified this app" aayega: Continue dabayein.
    2. Ijazat (gmail.modify) ke baad Google code laptop ke chhote server ko deta hai; script token leti hai.
    3. Token encrypt ho kar DB mein (gmail_mailboxes); labels Mailonix/Safe, Shak, Khatra ban jate hain.
    4. Aaj ka historyId save: is ke BAAD aane wali emails scan hongi, purani nahi.
Phir chalao: python -m mailonix.connectors.gmail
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
from mailonix.connectors.gmail.oauth import (  # noqa: E402
    AccessTokenProvider, GmailConfigError, exchange_code, load_client, make_pkce, run_loopback_consent,
)
from mailonix.vault import FernetVault, VaultError  # noqa: E402


def show(repo: MailboxRepo) -> None:
    rows = repo.list(active_only=False)
    if not rows:
        print("Koi mailbox nahi juda.")
    for r in rows:
        print(f"{r.email:<35} {r.status:<16} company {r.org_id}  historyId {r.last_history_id}"
              + (f"\n    aakhri ghalati: {r.last_error}" if r.last_error else ""))


async def connect(org_slug: str, org_name: str | None, hint: str | None) -> None:
    s = get_settings()
    if s.gmail_mode != "rehearsal":
        raise GmailConfigError("Yeh script rehearsal ke liye hai. Live mein jorna portal ke button se hoga (B3).")
    vault = FernetVault(s.encryption_key)
    oauth = load_client(s.google_oauth_client_file)
    repo = MailboxRepo()
    org_id = repo.org_id_for(org_slug, org_name)

    pkce = make_pkce()
    got = await asyncio.to_thread(run_loopback_consent, oauth, s.gmail_scope_list, pkce, hint)
    async with httpx.AsyncClient(timeout=30) as http:
        tokens = await exchange_code(http, oauth, got.code, got.redirect_uri, pkce)
        client = GmailClient(http, AccessTokenProvider(http, oauth, tokens.refresh_token))
        profile = await client.get_profile()
        await client.ensure_labels([s.gmail_label_prefix] +
                                   [f"{s.gmail_label_prefix}/{k}" for k in ("Safe", "Shak", "Khatra")])
    email = profile["emailAddress"].lower()
    repo.upsert(org_id, email, vault.seal(tokens.refresh_token), tokens.scope, str(profile["historyId"]))
    print(f"Jur gaya: {email} (company '{org_slug}'). Labels ban gaye: {s.gmail_label_prefix}/Safe, Shak, Khatra")
    print("Ab chalao: python -m mailonix.connectors.gmail")


def main() -> None:
    ap = argparse.ArgumentParser(description="Gmail mailbox ko Mailonix se jorna (rehearsal)")
    ap.add_argument("--org", default="default", help="company ka slug (default: default)")
    ap.add_argument("--org-name", help="company na ho to is naam se nayi banao")
    ap.add_argument("--email", help="Google page par yeh account pehle se chuna ho (ikhtiyari)")
    ap.add_argument("--list", action="store_true", help="jure hue mailboxes dikhao")
    args = ap.parse_args()
    if args.list:
        show(MailboxRepo())
        return
    try:
        asyncio.run(connect(args.org, args.org_name, args.email))
    except (GmailConfigError, VaultError, LookupError) as exc:
        print(f"Masla: {exc}")
        sys.exit(2)


if __name__ == "__main__":
    main()
