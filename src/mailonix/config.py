"""Saari settings ek jagah. Values `.env` se aati hain (`.env.example` dekho).

Istemal:
    from mailonix.config import get_settings
    s = get_settings()
    s.database_url
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from mailonix.tenancy import DEFAULT_ORG_ID


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Database
    database_url: str = "postgresql+psycopg://mailonix:mailonix@127.0.0.1:5433/mailonix?gssencmode=disable"

    # Gateway
    smtp_listen_host: str = "127.0.0.1"
    smtp_listen_port: int = Field(default=2525, ge=1, le=65535)
    scan_timeout_seconds: float = Field(default=10.0, gt=0)    # poora scan (sab checks + fusion); is se zyada = unscanned
    check_timeout_seconds: float = Field(default=5.0, gt=0)    # ek check; is se zyada = us check ka Signal unavailable
    data_dir: Path = Path("./data")
    lab_trust_xclient: bool = False   # default band; lab mein .env se true
    # Proxy apna naam yeh batata hai (SMTP greeting/EHLO). Diya na ho to har connection par
    # DNS se poochta hai, jo Windows par ~2 s leta hai. VPS par asli MX naam (maslan mx.domain.com).
    smtp_hostname: str = "mailonix.lab.test"
    # Sirf in domains ki email qubool (open relay se bachao). Khaali = sab (sirf laptop par theek).
    accept_domains: str = ""
    max_message_bytes: int = Field(default=25 * 1024 * 1024, gt=0)   # is se bari email mana
    # SMTP ki email ki company recipient ke domain se tay hoti hai (`org_domains`, B4). Rehearsal mein jo domain
    # kisi company ka na ho woh is company mein jata hai. Default = migration wali "default" company.
    smtp_default_org_id: UUID = DEFAULT_ORG_ID

    # ---- Tareeqa 2: apna mail server (B4) ----
    # Switch: rehearsal = laptop (anjaan domain -> default company); live = asli (anjaan domain -> 550,
    # startup par hifazati jaanch: XCLIENT band, trusted IPs aur tasdeeq shuda domains lazmi).
    smtp_mode: Literal["rehearsal", "live"] = "rehearsal"
    # Kin IPs/networks ka XFORWARD (asli bhejne wale ka IP/HELO) maana jaye: company ka Postfix / tunnel.
    # Comma se alag, CIDR bhi chalta hai. Inhi ko EHLO mein XFORWARD bataya jata hai.
    xforward_trusted_ips: str = "127.0.0.1,::1"
    # Block par kya (D3):
    #   auto (default)  raasta dekh kar: seedha internet se (Tareeqa 1, ya lab XCLIENT) = 550; company ke Postfix
    #                   (connection IP XFORWARD_TRUSTED_IPS mein, Tareeqa 2) = quarantine
    #   quarantine      hamesha rok lo (550 kabhi nahi)
    #   reject          hamesha 550 (sirf jab saari email before-queue ya seedha aaye)
    smtp_reject_mode: Literal["auto", "quarantine", "reject"] = "auto"

    # ---- Tareeqa 1: Mailonix gateway (B5) ----
    # Andar aane wali STARTTLS: company ka cert aur key (PEM). Khaali = TLS band (sirf laptop). Lab ke liye
    # scripts/make_lab_cert.py self-signed bana deta hai.
    smtp_tls_cert_file: str = ""
    smtp_tls_key_file: str = ""
    # TLS ke baghair email na lo (530). Bharosemand relay (XFORWARD_TRUSTED_IPS) par lagu nahi.
    smtp_require_starttls: bool = False
    # Domain ki tasdeeq: DNS TXT "<prefix>=<token>"
    domain_verify_prefix: str = "mailonix-verify"
    # Tasdeeq ke liye DNS servers, comma se alag (khaali = system ka)
    dns_nameservers: str = ""
    dns_timeout_seconds: float = Field(default=5.0, gt=0)
    # Aage na bhej sake (ya scan se pehle kuch toote) to 451: bhejne wala (Postfix) baad mein dobara bhejta hai.
    smtp_tempfail_on_delivery_error: bool = True
    # Email mein itne `X-Mailonix-Scan-Id` pehle se hon to chakkar (loop) samjho: 554, dobara scan nahi
    smtp_max_hops: int = Field(default=3, ge=1)
    # org_domains / smtp_routes DB se kitni der baad dobara parhe jayen
    tenant_cache_seconds: float = Field(default=60.0, gt=0)

    @property
    def accept_domain_names(self) -> frozenset[str]:
        return frozenset(d.strip().lower().rstrip(".") for d in self.accept_domains.split(",") if d.strip())

    @property
    def xforward_trusted_networks(self) -> tuple:
        import ipaddress
        nets = []
        for item in self.xforward_trusted_ips.split(","):
            if item.strip():
                nets.append(ipaddress.ip_network(item.strip(), strict=False))
        return tuple(nets)

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def attachments_dir(self) -> Path:
        return self.data_dir / "attachments"

    # Checks
    checks_config: Path = Path("config/checks.toml")   # har check ki values
    disabled_checks: str = ""                           # comma se alag naam, maslan "intent,links"

    # Sirf lab/demo: jaan boojh kar kharab checks chalana (broken_check, slow_check). Asli chalne mein khaali.
    test_checks: str = ""

    @property
    def disabled_check_names(self) -> frozenset[str]:
        return frozenset(n.strip() for n in self.disabled_checks.split(",") if n.strip())

    @property
    def test_check_names(self) -> frozenset[str]:
        return frozenset(n.strip() for n in self.test_checks.split(",") if n.strip())

    # Fusion + policy: weights, thresholds, policy table
    fusion_config: Path = Path("config/fusion.toml")

    # Adapters
    ti_mode: Literal["live", "mock", "hybrid"] = "mock"
    # Faisle ke baad SMTP par aage kahan: mailpit (laptop ka nakli inbox) ya smtp (SMTP_RELAY_*: maslan
    # company ka Postfix :10026). Dono ek hi code (SmtpDelivery). Company ka apna raasta `smtp_routes` mein ho
    # to woh is se pehle.
    delivery: Literal["mailpit", "smtp"] = "mailpit"
    mailpit_smtp_host: str = "127.0.0.1"   # localhost nahi: Windows par pehle ::1 try hota hai (~2-3 s)
    mailpit_smtp_port: int = Field(default=1025, ge=1, le=65535)
    smtp_relay_host: str = "127.0.0.1"
    smtp_relay_port: int = Field(default=10026, ge=1, le=65535)
    smtp_relay_tls: Literal["none", "starttls", "ssl"] = "none"
    smtp_relay_username: str = ""
    smtp_relay_password: str = ""

    # ---- Tareeqa 3: Gmail API connector (B2b) ----
    # Switch: rehearsal = polling + Desktop OAuth client + localhost; live = Pub/Sub + Web client + domain callback.
    gmail_mode: Literal["rehearsal", "live"] = "rehearsal"
    # Google Cloud se download ki hui OAuth client JSON (Desktop ya Web). Raaz hai: repo ke BAHAR rakho.
    google_oauth_client_file: Path = Path("../secrets/google_oauth_client.json")
    gmail_scopes: str = "https://www.googleapis.com/auth/gmail.modify"
    # Tokens DB mein isi chabi se encrypt hote hain (Fernet). Banana: README "Gmail connector" dekho. Kabhi commit nahi.
    encryption_key: str = ""
    gmail_poll_seconds: float = Field(default=15.0, gt=0)        # rehearsal: har kitne second history poochni
    gmail_fallback_poll_seconds: float = Field(default=300.0, gt=0)  # live: Pub/Sub chhoot jaye to bhi itni der mein ek dafa
    gmail_resync_limit: int = Field(default=20, ge=1, le=500)    # purana historyId: inbox ki aakhri kitni emails dobara dekhni
    gmail_label_prefix: str = "Mailonix"                          # labels: Mailonix/Safe, Mailonix/Shak, Mailonix/Khatra
    # Live (Pub/Sub). Rehearsal mein khaali.
    gmail_pubsub_topic: str = ""            # projects/<project>/topics/<topic>
    gmail_pubsub_subscription: str = ""     # projects/<project>/subscriptions/<sub>
    google_service_account_file: Path | None = None   # Pub/Sub parhne wala service account (JSON). Raaz.
    gmail_watch_renew_hours: float = Field(default=24.0, gt=0)    # watch 7 din chalta hai; hum rozana renew

    @property
    def gmail_scope_list(self) -> list[str]:
        return [s for s in self.gmail_scopes.split() if s]


@lru_cache
def get_settings() -> Settings:
    return Settings()
