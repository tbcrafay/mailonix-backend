"""Companies ke domains aur wapsi ke raaste (B4, B5). Aage yeh kaam portal (B3) se hoga.

Istemal (project folder, venv on):
    python scripts/tenants.py --list
    python scripts/tenants.py --add-domain acme.com --org acme --org-name "Acme"   # TXT record batata hai
    python scripts/tenants.py --txt acme.com                                        # TXT record dobara dikhao
    python scripts/tenants.py --check-domain acme.com                               # DNS dekh kar tasdeeq
    python scripts/tenants.py --add-domain ssuet-lab.test --org lab --org-name "SSUET Lab" --verified   # sirf rehearsal
    python scripts/tenants.py --remove-domain acme.com
    python scripts/tenants.py --route acme --host aspmx.l.google.com --port 25 --tls starttls    # Google Workspace
    python scripts/tenants.py --route lab --host 127.0.0.1 --port 1025                          # lab: Mailpit = "Google"
    python scripts/tenants.py --route acme --host smtp.acme.com --port 587 --tls starttls --username mx --password
    python scripts/tenants.py --remove-route acme

Tasdeeq (B5): company apne domain ke DNS mein TXT record lagaye (`--add-domain` / `--txt` batata hai), phir
`--check-domain`. Live mode (SMTP_MODE=live) sirf tasdeeq shuda domains ki email leta hai. `--verified` (bina DNS)
sirf rehearsal mein chalta hai, kyunke `.test` domains ka DNS nahi hota.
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
from mailonix.gateway.domains import DnsLookupError, DomainVerifier  # noqa: E402


def show() -> None:
    rows = tenants.overview()
    if not rows:
        print("Koi company nahi.")
    for r in rows:
        print(f"{r['slug']:<16} {r['name']}  ({r['id']})")
        for d, v, at in r["domains"]:
            state = (f"tasdeeq shuda ({at:%Y-%m-%d %H:%M})" if at else "tasdeeq shuda") if v else \
                "tasdeeq baqi (sirf rehearsal mein chalega)"
            print(f"    domain  {d:<30} {state}")
        print(f"    raasta  {r['route'] or '.env wala (DELIVERY)'}")


def print_txt(verifier: DomainVerifier, domain: str) -> None:
    owner = tenants.domain_owner(domain)
    if owner is None:
        sys.exit(f"Masla: {domain} kisi company ka nahi")
    if not verifier.settings.encryption_key:
        print("(ENCRYPTION_KEY khaali hai: TXT record nahi ban sakta. Rehearsal mein --verified kaafi hai.)")
        return
    print(f"\nDNS mein yeh record lagao (domain {tenants.normalize_domain(domain)}):")
    print(f"    TXT   {verifier.expected(owner[0], tenants.normalize_domain(domain))}")
    print(f"Phir: python scripts/tenants.py --check-domain {tenants.normalize_domain(domain)}\n")


def main() -> None:
    ap = argparse.ArgumentParser(description="Companies ke domains aur wapsi ke raaste")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--add-domain")
    ap.add_argument("--remove-domain")
    ap.add_argument("--txt", metavar="DOMAIN", help="tasdeeq ka TXT record dikhao")
    ap.add_argument("--check-domain", metavar="DOMAIN", help="DNS TXT dekh kar tasdeeq karo")
    ap.add_argument("--verified", action="store_true", help="bina DNS tasdeeq shuda (sirf rehearsal)")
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
    settings = get_settings()
    verifier = DomainVerifier(settings)
    try:
        if a.add_domain:
            if a.verified and settings.smtp_mode == "live":
                sys.exit("Masla: SMTP_MODE=live mein --verified nahi chalta. TXT lagao aur --check-domain karo.")
            tenants.add_domain(a.org, a.add_domain, a.verified, a.org_name)
            print(f"Jur gaya: {a.add_domain} -> company '{a.org}'")
            if not a.verified:
                print_txt(verifier, a.add_domain)
        elif a.txt:
            print_txt(verifier, a.txt)
        elif a.check_domain:
            if not settings.encryption_key:
                sys.exit("Masla: ENCRYPTION_KEY khaali hai (.env mein do)")
            try:
                ok = tenants.check_domain(a.check_domain, verifier)
            except DnsLookupError as exc:
                sys.exit(f"DNS se jawab nahi mila ({exc}). Internet / DNS_NAMESERVERS dekho, phir dobara.")
            print("Tasdeeq ho gayi." if ok else
                  "Abhi TXT record nahi mila. DNS mein naya record phailne mein der lag sakti hai; thori der baad dobara.")
            if not ok:
                print_txt(verifier, a.check_domain)
        elif a.remove_domain:
            print("Hata diya" if tenants.remove_domain(a.remove_domain) else "Yeh domain tha hi nahi")
        elif a.route:
            if not a.host or not a.port:
                ap.error("--route ke saath --host aur --port do")
            vault = None
            password = getpass.getpass("SMTP password: ") if a.password else None
            if password:
                from mailonix.vault import FernetVault
                if not settings.encryption_key:
                    sys.exit("ENCRYPTION_KEY khaali hai (.env mein do)")
                vault = FernetVault(settings.encryption_key)
            tenants.set_route(a.route, a.host, a.port, a.tls, a.username, password, vault)
            print(f"Raasta set: company '{a.route}' -> {a.host}:{a.port} tls={a.tls}")
        elif a.remove_route:
            print("Hata diya" if tenants.remove_route(a.remove_route) else "Raasta tha hi nahi")
        show()
    except (LookupError, ValueError) as exc:
        sys.exit(f"Masla: {exc}")


if __name__ == "__main__":
    main()
