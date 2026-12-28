"""b2b gmail mailboxes

B2b (29 Dec 2026, Tareeqa 3 / Gmail connector): nayi table `gmail_mailboxes` (jure hue Gmail mailboxes).
Refresh token encrypted (mailonix.vault). Purane data par koi asar nahi. Downgrade table hata deta hai.

Revision ID: bcae87e1b13d
Revises: e5b7dc015dae
Create Date: 2026-12-29 00:54:25.516482

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'bcae87e1b13d'
down_revision: Union[str, Sequence[str], None] = 'e5b7dc015dae'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('gmail_mailboxes',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('org_id', sa.Uuid(), nullable=False),
    sa.Column('email', sa.String(length=320), nullable=False),
    sa.Column('refresh_token_enc', sa.Text(), nullable=False),
    sa.Column('scopes', sa.Text(), nullable=False),
    sa.Column('last_history_id', sa.String(length=32), nullable=True),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('spam_on_quarantine', sa.Boolean(), nullable=False),
    sa.Column('label_safe', sa.Boolean(), nullable=False),
    sa.Column('watch_expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_sync_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_error', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('active', 'needs_reconnect', 'disabled')", name=op.f('ck_gmail_mailboxes_status')),
    sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], name=op.f('fk_gmail_mailboxes_org_id_organizations'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_gmail_mailboxes')),
    sa.UniqueConstraint('org_id', 'email', name='uq_gmail_mailboxes_org_id_email')
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('gmail_mailboxes')
