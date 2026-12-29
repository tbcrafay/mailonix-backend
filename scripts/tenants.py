"""Companies ke domains aur wapsi ke raaste (B4, Tareeqa 2). Aage yeh kaam portal (B3) se hoga.

Istemal (project folder, venv on):
    python scripts/tenants.py --list
    python scripts/tenants.py --add-domain ssuet-lab.test --org lab --org-name "SSUET Lab" --verified
    python scripts/tenants.py --remove-domain ssuet-lab.test
    python scripts/tenants.py --route lab --host 127.0.0.1 --port 10026            # company ka Postfix
    python scripts/tenants.py --route lab --host smtp.acme.com --port 587 --tls starttls --username mx --password
    python scripts/tenants.py --remove-route lab

--verified: domain company ka hi hai, is ki tasdeeq ho chuki (live mode sirf inhi ko maanta hai).
--password: password poocha jata hai (screen par nahi dikhta), ENCRYPTION_KEY se encrypt ho kar DB mein.
Proxy domains/raaste TENANT_CACHE_SECONDS (60 s) mein khud dobara parhta hai; restart ki zaroorat nahi.
"""

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mailonix.config import get_settings  # noqa: E402
from mailonix.gateway import tenants  # noqa: E402


def show() -> None:
    rows = tenants.overview()
    if not rows:
        print("Koi company nahi.")
    for r in rows:
        print(f"{r['slug']:<16} {r['name']}  ({r['id']})")
        for d, v in r["domains"]:
            print(f"    domain  {d:<30} {'tasdeeq shuda' if v else 'tasdeeq baqi (sirf rehearsal)'}")
        print(f"    raasta  {r['route'] or '.env wala (DELIVERY)'}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Companies ke domains aur wapsi ke raaste")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--add-domain")
    ap.add_argument("--remove-domain")
    ap.add_argument("--verified", action="store_true")
    ap.add_argument("--org", default="default", help="company ka slug (default: default)")
    ap.add_argument("--org-name", help="company na ho to is naam se nayi banao")
    ap.add_argument("--route", metavar="SLUG", help="is company ka wapsi ka raasta")
    ap.add_argument("--remove-route", metavar="SLUG")
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    ap.add_argument("--tls", choices=["none", "starttls", "ssl"], default="none")
    ap.add_argument("--username")
    ap.add_argument("--password", action="store_true", help="password poocho")
    a = ap.parse_args()
    try:
        if a.add_domain:
            tenants.add_domain(a.org, a.add_domain, a.verified, a.org_name)
            print(f"Jur gaya: {a.add_domain} -> company '{a.org}'")
        elif a.remove_domain:
            print("Hata diya" if tenants.remove_domain(a.remove_domain) else "Yeh domain tha hi nahi")
        elif a.route:
            if not a.host or not a.port:
                ap.error("--route ke saath --host aur --port do")
            vault = None
            password = getpass.getpass("SMTP password: ") if a.password else None
            if password:
                from mailonix.vault import FernetVault
                key = get_settings().encryption_key
                if not key:
                    sys.exit("ENCRYPTION_KEY khaali hai (.env mein do)")
                vault = FernetVault(key)
            tenants.set_route(a.route, a.host, a.port, a.tls, a.username, password, vault)
            print(f"Raasta set: company '{a.route}' -> {a.host}:{a.port} tls={a.tls}")
        elif a.remove_route:
            print("Hata diya" if tenants.remove_route(a.remove_route) else "Raasta tha hi nahi")
        show()
    except (LookupError, ValueError) as exc:
        sys.exit(f"Masla: {exc}")


if __name__ == "__main__":
    main()
