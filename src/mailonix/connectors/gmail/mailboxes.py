"""Jure hue Gmail mailboxes ka DB kaam (B2b). Sync SQLAlchemy; async code se `asyncio.to_thread` mein bulao."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select

from mailonix.db import GmailMailbox, Organization, session_scope


@dataclass(frozen=True)
class MailboxRecord:
    id: UUID
    org_id: UUID
    email: str
    refresh_token_enc: str
    last_history_id: str | None
    status: str
    spam_on_quarantine: bool
    label_safe: bool
    last_error: str | None = None


def _record(m: GmailMailbox) -> MailboxRecord:
    return MailboxRecord(m.id, m.org_id, m.email, m.refresh_token_enc, m.last_history_id, m.status,
                         m.spam_on_quarantine, m.label_safe, m.last_error)


class MailboxRepo:
    def list(self, active_only: bool = True) -> list[MailboxRecord]:
        with session_scope() as s:
            q = select(GmailMailbox).order_by(GmailMailbox.created_at)
            if active_only:
                q = q.where(GmailMailbox.status == "active")
            return [_record(m) for m in s.execute(q).scalars()]

    def upsert(self, org_id: UUID, email: str, refresh_token_enc: str, scopes: str, history_id: str) -> UUID:
        """Naya mailbox, ya pehle se ho to token naya aur status active (dobara jorna)."""
        with session_scope() as s:
            m = s.execute(select(GmailMailbox).where(
                GmailMailbox.org_id == org_id, GmailMailbox.email == email)).scalar_one_or_none()
            if m is None:
                m = GmailMailbox(org_id=org_id, email=email)
                s.add(m)
            m.refresh_token_enc, m.scopes, m.status, m.last_error = refresh_token_enc, scopes, "active", None
            m.last_history_id = history_id
            s.flush()
            return m.id

    def save_history(self, mailbox_id: UUID, history_id: str) -> None:
        with session_scope() as s:
            m = s.get(GmailMailbox, mailbox_id)
            m.last_history_id, m.last_sync_at, m.last_error = history_id, datetime.now(timezone.utc), None

    def set_status(self, mailbox_id: UUID, status: str, error: str | None = None) -> None:
        with session_scope() as s:
            m = s.get(GmailMailbox, mailbox_id)
            m.status, m.last_error = status, error

    def set_error(self, mailbox_id: UUID, error: str) -> None:
        with session_scope() as s:
            s.get(GmailMailbox, mailbox_id).last_error = error[:1000]

    def set_watch(self, mailbox_id: UUID, expires_at: datetime) -> None:
        with session_scope() as s:
            s.get(GmailMailbox, mailbox_id).watch_expires_at = expires_at

    # ---- companies (multi-tenant) ----

    def org_id_for(self, slug: str, create_name: str | None = None) -> UUID:
        """slug wali company ki id. `create_name` diya ho aur company na ho to bana do."""
        with session_scope() as s:
            org = s.execute(select(Organization).where(Organization.slug == slug)).scalar_one_or_none()
            if org is None:
                if not create_name:
                    raise LookupError(f"company '{slug}' nahi mili (nayi banane ke liye --org-name do)")
                org = Organization(name=create_name, slug=slug)
                s.add(org)
                s.flush()
            return org.id
