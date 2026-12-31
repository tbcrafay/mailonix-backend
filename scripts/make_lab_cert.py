"""Lab ke liye self-signed TLS cert (B5, Tareeqa 1 ki rehearsal). Sirf laptop; live mein company ka asli cert.

    python scripts/make_lab_cert.py                    (../secrets/lab_smtp.crt + .key, naam SMTP_HOSTNAME)
    python scripts/make_lab_cert.py --out C:\\Mailonix\\secrets --name mailonix.lab.test

Phir `.env` mein:
    SMTP_TLS_CERT_FILE=../secrets/lab_smtp.crt
    SMTP_TLS_KEY_FILE=../secrets/lab_smtp.key

Files repo ke bahar (`../secrets/`) taake galti se commit na hon. Key kisi ko mat bhejo.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mailonix.config import get_settings  # noqa: E402
from mailonix.gateway.tls import make_self_signed  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description="Lab ka self-signed TLS cert")
    ap.add_argument("--out", type=Path, default=Path("../secrets"), help="folder (default ../secrets)")
    ap.add_argument("--name", help="cert par naam (default SMTP_HOSTNAME)")
    ap.add_argument("--days", type=int, default=365)
    a = ap.parse_args()
    name = a.name or get_settings().smtp_hostname
    cert, key = a.out / "lab_smtp.crt", a.out / "lab_smtp.key"
    if cert.exists() or key.exists():
        sys.exit(f"{cert} ya {key} pehle se hai. Naya chahiye to pehle purani files hata do.")
    make_self_signed(cert, key, name, a.days)
    print(f"Ban gaya: {cert.resolve()}  ({name}, {a.days} din)")
    print(f"          {key.resolve()}")
    print("\n.env mein:")
    print(f"SMTP_TLS_CERT_FILE={cert.as_posix()}")
    print(f"SMTP_TLS_KEY_FILE={key.as_posix()}")


if __name__ == "__main__":
    main()
