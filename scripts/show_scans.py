"""Database se aakhri scans dikhana: score, verdict, action, wajahen, aur har check ka Signal.

    python scripts/show_scans.py            # aakhri 10
    python scripts/show_scans.py -n 3       # aakhri 3, har ek ke Signals samet
    python scripts/show_scans.py --brief    # sirf ek line per scan
"""

import argparse

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from mailonix.db import Email, ScanResultRow, session_scope


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=10, help="kitne scans")
    ap.add_argument("--brief", action="store_true", help="Signals ke baghair, ek line per scan")
    args = ap.parse_args()

    with session_scope() as s:
        rows = s.execute(
            select(ScanResultRow, Email)
            .join(Email, Email.id == ScanResultRow.email_id)
            .options(selectinload(ScanResultRow.signals), selectinload(ScanResultRow.email).selectinload(Email.actions))
            .order_by(ScanResultRow.scanned_at.desc())
            .limit(args.n)
        ).all()

        if not rows:
            print("Abhi koi scan nahi. Proxy chala kar replay_eml.py se emails bhejo.")
            return

        for scan, email in rows:
            score = "-" if scan.score is None else f"{scan.score:5.1f}"
            print(f"{scan.scanned_at:%Y-%m-%d %H:%M:%S}  score {score}  {scan.verdict.value:<9} "
                  f"{scan.action.value:<10} {email.from_addr or '-'} | {email.subject[:50]!r}")
            if args.brief:
                continue
            print(f"    email_id {email.id}  remediations {scan.remediations or '-'}  "
                  f"scan {scan.latency_ms:.1f} ms  config {scan.config_version}")
            # B2a: kis raaste se, kis company ki, aur faisle par kya amal hua
            print(f"    raasta {email.channel.value}  company {email.org_id}"
                  + (f"  source_ref {email.source_ref}" if email.source_ref else ""))
            for a in sorted(email.actions, key=lambda x: x.created_at):
                print(f"    amal: {a.adapter}  maanga {a.requested.value} -> {a.outcome.value}  "
                      f"{a.detail.get('summary', '')}")
            for r in scan.reasons:
                print(f"    wajah: {r['signal']} +{r['contribution']}  {r['text']}")
            for sig in sorted(scan.signals, key=lambda x: x.module):
                value = "-" if sig.value is None else f"{sig.value:.2f}"
                why = "; ".join(r["text"] for r in sig.reasons) or "-"
                print(f"      {sig.module:<14} {sig.status.value:<12} {value:<5} {sig.latency_ms:6.1f} ms  {why}")
            print()


if __name__ == "__main__":
    main()
