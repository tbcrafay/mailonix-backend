"""Ek .eml ya poora folder SMTP proxy ko bhejna (bahar ke sender ki jagah).

Pehle doosri terminal mein proxy chalao:   python -m mailonix.gateway.smtp_server
Phir:
    python scripts/replay_eml.py tests/samples
    python scripts/replay_eml.py tests/samples/04_reply_to_mismatch.eml --client-ip 203.0.113.10 --helo mail.ssuet-lab.test
    python scripts/replay_eml.py data/corpus/spam --limit 50

Envelope (--from/--to) na do to email ke From aur To/Cc headers se liya jata hai.
--client-ip/--helo XCLIENT se jate hain; proxy par LAB_TRUST_XCLIENT=true hona chahiye.
"""

import argparse
import statistics
import sys
from pathlib import Path

from mailonix.config import get_settings
from mailonix.gateway.replay import send_eml

SKIP_NAMES = {"cmds", ".gitkeep"}


def main() -> int:
    s = get_settings()
    ap = argparse.ArgumentParser()
    ap.add_argument("path", type=Path, help=".eml file ya folder")
    ap.add_argument("--host", default=s.smtp_listen_host)
    ap.add_argument("--port", type=int, default=s.smtp_listen_port)
    ap.add_argument("--client-ip", help="asli bhejne wale ka IP (XCLIENT)")
    ap.add_argument("--helo", help="asli bhejne wale ka HELO naam (XCLIENT)")
    ap.add_argument("--from", dest="mail_from", help="envelope sender (MAIL FROM)")
    ap.add_argument("--to", action="append", default=[], help="envelope recipient (kai dafa de sakte ho)")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--starttls", action="store_true", help="pehle TLS (B5: Tareeqa 1 ki rehearsal)")
    ap.add_argument("--tls-verify", action="store_true", help="server ka cert verify karo (lab self-signed par band)")
    args = ap.parse_args()

    if args.path.is_dir():
        files = sorted(p for p in args.path.rglob("*") if p.is_file() and p.name.lower() not in SKIP_NAMES)
    else:
        files = [args.path]
    if args.limit:
        files = files[: args.limit]
    if not files:
        print("koi file nahi mili")
        return 2

    holds, failed = [], 0
    for path in files:
        r = send_eml(
            path.read_bytes(), host=args.host, port=args.port, mail_from=args.mail_from,
            rcpt_to=tuple(args.to), client_ip=args.client_ip, helo=args.helo,
            starttls=args.starttls, tls_verify=args.tls_verify,
        )
        mark = "OK  " if r.ok else "FAIL"
        print(f"{mark} {path.name:<32} {r.hold_ms:7.1f} ms  {r.code}  {r.message[:70]}")
        if r.ok:
            holds.append(r.hold_ms)
        else:
            failed += 1

    print(f"\nBheji: {len(files)}   qubool: {len(holds)}   fail: {failed}")
    if holds:
        holds.sort()
        p95 = holds[int(0.95 * (len(holds) - 1))]
        print(f"Hold (proxy ne kitni der roka): median {statistics.median(holds):.1f} ms, p95 {p95:.1f} ms, max {holds[-1]:.1f} ms")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
