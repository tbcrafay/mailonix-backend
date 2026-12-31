"""TLS (B5, Tareeqa 1): andar aane wali STARTTLS ka context, aur lab ke liye self-signed cert.

Live mein company ka asli cert (maslan Let's Encrypt) `SMTP_TLS_CERT_FILE` / `SMTP_TLS_KEY_FILE` se.
Laptop par `scripts/make_lab_cert.py` self-signed banata hai (sirf rehearsal; bhejne wale use verify nahi kar sakte,
lekin baat-cheet phir bhi encrypted hoti hai, jaisa internet par aam hai).
"""

from __future__ import annotations

import ssl
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mailonix.config import Settings


def server_tls_context(settings: Settings) -> ssl.SSLContext | None:
    """Cert diya ho to STARTTLS ka context, warna None (TLS band)."""
    cert, key = settings.smtp_tls_cert_file.strip(), settings.smtp_tls_key_file.strip()
    if not cert and not key:
        return None
    if not cert or not key:
        raise ValueError("SMTP_TLS_CERT_FILE aur SMTP_TLS_KEY_FILE dono do (ya dono khaali)")
    for label, path in (("SMTP_TLS_CERT_FILE", cert), ("SMTP_TLS_KEY_FILE", key)):
        if not Path(path).is_file():
            raise ValueError(f"{label} = {path}: file nahi mili")
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    return ctx


def make_self_signed(cert_path: Path, key_path: Path, hostname: str, days: int = 365) -> None:
    """Lab ke liye self-signed cert + key (PEM). Key file sirf malik parh sake (jahan OS ijazat de)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Mailonix lab")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    try:
        key_path.chmod(0o600)
    except OSError:
        pass
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
