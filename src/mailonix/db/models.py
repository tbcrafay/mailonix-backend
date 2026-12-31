"""Core tables: organizations, users, emails, scan_results, signals, email_actions, gmail_mailboxes,
org_domains, smtp_routes.

Gate 1: users, emails, scan_results, signals. B2a (28 Dec, Gmail ke liye): organizations (multi-tenant),
emails mein org_id / channel / source_ref, email_actions (faisle par amal ka record).
B2b (29 Dec, Gmail connector): gmail_mailboxes (jure hue Gmail mailboxes, encrypted token, sync ki halat).
B4 (29 Dec, apna mail server): org_domains (domain -> company), smtp_routes (company ka wapsi ka raasta).
B5 (31 Dec, gateway): org_domains.verified_at.

Gateway aur API (WP6) dono yahi models istemal karte hain.
Naya table ya column: pehle tech lead se baat, phir ek hi banda migration banaye.

Enums database mein VARCHAR + CHECK constraint ki shakal mein jate hain (Postgres ka native
ENUM type nahi), taake baad mein enum mein value add karna sirf ek chhoti migration ho.
Values wahi lowercase strings hain jo contracts/enums.py mein hain.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from mailonix.contracts.enums import (
    ActionOutcome,
    Channel,
    Disposition,
    ParseStatus,
    SignalStatus,
    UserRole,
    Verdict,
)
from mailonix.tenancy import DEFAULT_ORG_ID

# Constraint ke naam fixed pattern par, taake har machine par migration ek jaisi bane.
NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


def str_enum(enum_cls: type[StrEnum], name: str) -> Enum:
    return Enum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=32,
        values_callable=lambda e: [m.value for m in e],
    )


class Organization(Base):
    """Ek company (tenant). Har email kisi ek company ki hoti hai; har company ko sirf apna data dikhta hai.
    Migration ek "default" company (mailonix.tenancy.DEFAULT_ORG_ID) khud banati hai."""

    __tablename__ = "organizations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(64), unique=True)  # URL/config mein istemal ke liye chhota naam
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(str_enum(UserRole, "user_role"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Email(Base):
    __tablename__ = "emails"

    # Wohi UUID jo ParsedEmail.email_id mein hai (ingestion par banta hai)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    message_id: Mapped[str | None] = mapped_column(Text)
    envelope_from: Mapped[str | None] = mapped_column(String(320))
    from_addr: Mapped[str | None] = mapped_column(String(320))
    recipients: Mapped[list[str]] = mapped_column(JSONB, default=list)  # envelope_to, list
    subject: Mapped[str] = mapped_column(Text, default="")
    connecting_ip: Mapped[str | None] = mapped_column(String(45))  # IPv6 tak
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    parse_status: Mapped[ParseStatus] = mapped_column(str_enum(ParseStatus, "parse_status"))
    raw_path: Mapped[str] = mapped_column(Text)
    # B2a: kis company ki, kis raaste se, aur raaste ki apni pehchan (Gmail message ID; SMTP par khaali)
    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="RESTRICT"), default=DEFAULT_ORG_ID
    )
    channel: Mapped[Channel] = mapped_column(str_enum(Channel, "channel"), default=Channel.SMTP)
    source_ref: Mapped[str | None] = mapped_column(Text)

    scan_results: Mapped[list["ScanResultRow"]] = relationship(back_populates="email")

    actions: Mapped[list["EmailActionRow"]] = relationship(back_populates="email")

    __table_args__ = (
        Index("ix_emails_received_at", "received_at"),
        Index("ix_emails_from_addr", "from_addr"),
        Index("ix_emails_org_id_received_at", "org_id", "received_at"),  # portal: "meri company ki emails, naye pehle"
        # Ek hi email (maslan Gmail ka ek message) dobara scan na ho. SMTP par source_ref khaali, is liye wahan lagu nahi.
        Index(
            "uq_emails_org_channel_source_ref", "org_id", "channel", "source_ref",
            unique=True, postgresql_where=text("source_ref IS NOT NULL"),
        ),
    )


class ScanResultRow(Base):
    """Ek email ke kai scans ho sakte hain (maslan dobara replay), is liye email_id unique nahi."""

    __tablename__ = "scan_results"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("emails.id", ondelete="CASCADE"))
    score: Mapped[float | None] = mapped_column(Float)
    verdict: Mapped[Verdict] = mapped_column(str_enum(Verdict, "verdict"))
    action: Mapped[Disposition] = mapped_column(str_enum(Disposition, "disposition"))
    remediations: Mapped[list[str]] = mapped_column(JSONB, default=list)
    reasons: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    unavailable: Mapped[list[str]] = mapped_column(JSONB, default=list)
    abstained: Mapped[list[str]] = mapped_column(JSONB, default=list)
    config_version: Mapped[str] = mapped_column(String(64))
    scanned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    latency_ms: Mapped[float] = mapped_column(Float)

    email: Mapped[Email] = relationship(back_populates="scan_results")
    signals: Mapped[list["SignalRow"]] = relationship(
        back_populates="scan_result", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint("score IS NULL OR (score >= 0 AND score <= 100)", name="score_range"),
        CheckConstraint("(verdict = 'unscanned') = (score IS NULL)", name="score_matches_verdict"),
        Index("ix_scan_results_email_id", "email_id"),
        Index("ix_scan_results_scanned_at", "scanned_at"),
        Index("ix_scan_results_verdict", "verdict"),
    )


class SignalRow(Base):
    __tablename__ = "signals"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    scan_result_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scan_results.id", ondelete="CASCADE")
    )
    module: Mapped[str] = mapped_column(String(64))
    status: Mapped[SignalStatus] = mapped_column(str_enum(SignalStatus, "signal_status"))
    value: Mapped[float | None] = mapped_column(Float)
    reasons: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    latency_ms: Mapped[float] = mapped_column(Float)

    scan_result: Mapped[ScanResultRow] = relationship(back_populates="signals")

    __table_args__ = (
        CheckConstraint("value IS NULL OR (value >= 0 AND value <= 1)", name="value_range"),
        CheckConstraint("(status = 'ok') = (value IS NOT NULL)", name="value_matches_status"),
        Index("ix_signals_scan_result_id", "scan_result_id"),
        Index("ix_signals_module", "module"),
    )


class EmailActionRow(Base):
    """Faisle par amal ka record (B2a): kis raaste ke adapter ne kya kiya aur kya nateeja raha.

    `requested` = policy ne kya kaha; `outcome` = asal mein kya hua. Farq tab hota hai jab raaste ki taqat
    kam ho (maslan Gmail block nahi kar sakta, spam mein daalta hai: outcome = downgraded). Portal aur audit
    isi se dikhate hain ke email ke saath kya hua.
    """

    __tablename__ = "email_actions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("emails.id", ondelete="CASCADE"))
    adapter: Mapped[str] = mapped_column(String(64))           # maslan "relay_mailpit", "gmail"
    requested: Mapped[Disposition] = mapped_column(str_enum(Disposition, "requested"))
    outcome: Mapped[ActionOutcome] = mapped_column(str_enum(ActionOutcome, "action_outcome"))
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # kya kiya, ya kyun toota
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    email: Mapped[Email] = relationship(back_populates="actions")

    __table_args__ = (Index("ix_email_actions_email_id", "email_id"),)


class GmailMailbox(Base):
    """Ek jura hua Gmail mailbox (Tareeqa 3, B2b). Company ka admin/user "Connect Gmail" se jorta hai.

    - `refresh_token` hamesha encrypted (mailonix.vault); saada token DB mein kabhi nahi.
    - `last_history_id`: yahan tak ki emails dekhi ja chuki; sirf kaam poora hone ke baad aage barhta hai.
    - `status`: active (chal raha), needs_reconnect (token khatam/wapas liya: dobara "Connect"), disabled.
    - Amal ki settings mailbox ke hisaab se: quarantine par spam bhi ya sirf label; safe par label ya nahi.
    """

    __tablename__ = "gmail_mailboxes"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    email: Mapped[str] = mapped_column(String(320))
    refresh_token_enc: Mapped[str] = mapped_column(Text)
    scopes: Mapped[str] = mapped_column(Text)
    last_history_id: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32), default="active")
    spam_on_quarantine: Mapped[bool] = mapped_column(Boolean, default=True)    # faisla 28 Dec: label + spam
    label_safe: Mapped[bool] = mapped_column(Boolean, default=False)           # safe email par bhi label?
    watch_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))   # live (Pub/Sub)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("org_id", "email", name="uq_gmail_mailboxes_org_id_email"),
        CheckConstraint("status IN ('active', 'needs_reconnect', 'disabled')", name="status"),
    )


class OrgDomain(Base):
    """Company ke email domains (B4). SMTP ki email ka recipient domain yahan se company tak le jata hai.

    `verified`: domain company ka hi hai, is ki tasdeeq (B5: DNS TXT, gateway/domains.py). Live mode mein sirf
    tasdeeq shuda domain maane jate hain; rehearsal mein sab. `verified_at`: kab (B5).
    """

    __tablename__ = "org_domains"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    domain: Mapped[str] = mapped_column(String(253), unique=True)    # chhote harf, aakhri "." ke baghair
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))   # B5: tasdeeq kab hui
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (CheckConstraint("domain = lower(domain)", name="domain_lowercase"),)


class SmtpRoute(Base):
    """Company ka wapsi ka raasta (B4): scan ke baad email kis mail server ko jaye (maslan us ka Postfix :10026).
    Na ho to `.env` ka default (DELIVERY / SMTP_RELAY_*). Password hamesha encrypted (mailonix.vault)."""

    __tablename__ = "smtp_routes"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), unique=True)
    host: Mapped[str] = mapped_column(String(253))
    port: Mapped[int] = mapped_column(Integer)
    tls: Mapped[str] = mapped_column(String(16), default="none")
    username: Mapped[str | None] = mapped_column(String(320))
    password_enc: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("tls IN ('none', 'starttls', 'ssl')", name="tls"),
        CheckConstraint("port BETWEEN 1 AND 65535", name="port"),
    )
