"""Kisi bhi SMTP server ke saath har marhale ka waqt naapo (connect, EHLO, MAIL/RCPT, DATA, QUIT).

Kab kaam aata hai: delivery sust ho to pata chale ke waqt kahan ja raha hai.
- connect lamba  -> server connection par kuch kar raha hai (maslan reverse DNS lookup)
- data lamba     -> server email save/scan karne mein waqt le raha hai

    python scripts/time_smtp.py                      (Mailpit: 127.0.0.1:1025, 3 dafa)
    python scripts/time_smtp.py --port 2525 -n 5     (Mailonix proxy khud)
    python scripts/time_smtp.py --port 2525 --starttls   (TLS ke saath; "tls" khaana alag)

Ek chhoti test email bhejta hai (test@lab.test ko). Mailpit ki inbox mein "time_smtp" subject se nazar aayegi.
"""

from __future__ import annotations

import argparse
import smtplib
import ssl
import statistics
import time
from email.message import EmailMessage

STAGES = ("connect", "ehlo", "tls", "mail_rcpt", "data", "quit")


def one_round(host: str, port: int, helo: str, to: str, i: int, starttls: bool = False) -> dict[str, float]:
    msg = EmailMessage()
    msg["From"] = "timer@lab.test"
    msg["To"] = to
    msg["Subject"] = f"time_smtp #{i}"
    msg.set_content("SMTP timing test.")
    raw = msg.as_bytes()

    ms: dict[str, float] = {}
    t = time.perf_counter()
    # local_hostname dena zaroori: warna smtplib getfqdn() (DNS) karta hai. Host constructor mein hi do:
    # STARTTLS ko server ka naam chahiye hota hai (Python 3.14 khaali naam par ValueError deta hai)
    smtp = smtplib.SMTP(host, port, local_hostname=helo, timeout=30)   # TCP + server ka "220" greeting
    ms["connect"] = (time.perf_counter() - t) * 1000

    t = time.perf_counter()
    smtp.ehlo()
    ms["ehlo"] = (time.perf_counter() - t) * 1000

    t = time.perf_counter()
    if starttls:                                   # handshake + dobara EHLO (lab cert self-signed: verify band)
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        smtp.starttls(context=ctx)
        smtp.ehlo()
    ms["tls"] = (time.perf_counter() - t) * 1000

    t = time.perf_counter()
    smtp.mail("timer@lab.test")
    smtp.rcpt(to)
    ms["mail_rcpt"] = (time.perf_counter() - t) * 1000

    t = time.perf_counter()
    smtp.data(raw)
    ms["data"] = (time.perf_counter() - t) * 1000

    t = time.perf_counter()
    smtp.quit()
    ms["quit"] = (time.perf_counter() - t) * 1000
    return ms


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=1025)
    ap.add_argument("-n", type=int, default=3, help="kitni dafa (default 3)")
    ap.add_argument("--helo", default="timer.mailonix.test")
    ap.add_argument("--to", default="test@lab.test")
    ap.add_argument("--starttls", action="store_true", help="TLS ke saath")
    args = ap.parse_args()

    print(f"{args.host}:{args.port}, {args.n} dafa (sab ms mein)")
    print("  #  " + "".join(f"{s:>11}" for s in STAGES) + "      total")
    rounds = []
    for i in range(1, args.n + 1):
        try:
            ms = one_round(args.host, args.port, args.helo, args.to, i, args.starttls)
        except (OSError, smtplib.SMTPException) as exc:
            print(f"  {i}  FAIL: {type(exc).__name__}: {exc}")
            continue
        rounds.append(ms)
        print(f"  {i}  " + "".join(f"{ms[s]:>11.1f}" for s in STAGES) + f"{sum(ms.values()):>11.1f}")

    if rounds:
        med = {s: statistics.median(r[s] for r in rounds) for s in STAGES}
        print("med  " + "".join(f"{med[s]:>11.1f}" for s in STAGES) + f"{statistics.median(sum(r.values()) for r in rounds):>11.1f}")


if __name__ == "__main__":
    main()
