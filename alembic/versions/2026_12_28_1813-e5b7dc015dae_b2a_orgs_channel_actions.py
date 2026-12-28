"""b2a orgs channel actions

B2a (28 Dec 2026, Tareeqa 3 / Gmail ke liye):
- nayi table `organizations` + ek "default" company (fixed id, mailonix.tenancy.DEFAULT_ORG_ID)
- `emails` mein `org_id`, `channel`, `source_ref`; purani saari emails "default" company aur `smtp` channel mein
- (org_id, channel, source_ref) par unique (sirf jab source_ref ho): ek Gmail message dobara scan nahi hoga
- nayi table `email_actions`: faisle par amal ka record
Purana data: kuch gum nahi hota. Downgrade sab wapas le jata hai (nayi cheezon ka data mit jata hai).

Revision ID: e5b7dc015dae
Revises: 617d3c73e6e8
Create Date: 2026-12-28 18:13:54.763904

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# Fixed values yahan likhe hain (import nahi), taake migration hamesha wahi rahe chahe code badle
DEFAULT_ORG_ID = '00000000-0000-4000-8000-000000000001'
DEFAULT_ORG_SLUG = 'default'
DEFAULT_ORG_NAME = 'Default'

# revision identifiers, used by Alembic.
revision: str = 'e5b7dc015dae'
down_revision: Union[str, Sequence[str], None] = '617d3c73e6e8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('organizations',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('slug', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_organizations')),
    sa.UniqueConstraint('slug', name=op.f('uq_organizations_slug'))
    )
    # Default company: purani emails aur org ke baghair aane wali emails isi mein (mailonix/tenancy.py)
    op.execute(
        "INSERT INTO organizations (id, name, slug) "
        f"VALUES ('{DEFAULT_ORG_ID}', '{DEFAULT_ORG_NAME}', '{DEFAULT_ORG_SLUG}')"
    )
    op.create_table('email_actions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('email_id', sa.Uuid(), nullable=False),
    sa.Column('adapter', sa.String(length=64), nullable=False),
    sa.Column('requested', sa.Enum('deliver', 'quarantine', 'block', name='requested', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('outcome', sa.Enum('done', 'downgraded', 'failed', 'skipped', name='action_outcome', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('detail', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['email_id'], ['emails.id'], name=op.f('fk_email_actions_email_id_emails'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_email_actions'))
    )
    op.create_index('ix_email_actions_email_id', 'email_actions', ['email_id'], unique=False)
    # Purani rows ko bharne ke liye server_default, phir hata diya (aage app khud value deti hai)
    op.add_column('emails', sa.Column('org_id', sa.Uuid(), nullable=False, server_default=str(DEFAULT_ORG_ID)))
    op.add_column('emails', sa.Column('channel', sa.Enum('smtp', 'gmail_api', name='channel', native_enum=False, create_constraint=True, length=32), nullable=False, server_default='smtp'))
    op.alter_column('emails', 'org_id', server_default=None)
    op.alter_column('emails', 'channel', server_default=None)
    op.add_column('emails', sa.Column('source_ref', sa.Text(), nullable=True))
    op.create_index('ix_emails_org_id_received_at', 'emails', ['org_id', 'received_at'], unique=False)
    op.create_index('uq_emails_org_channel_source_ref', 'emails', ['org_id', 'channel', 'source_ref'], unique=True, postgresql_where=sa.text('source_ref IS NOT NULL'))
    op.create_foreign_key(op.f('fk_emails_org_id_organizations'), 'emails', 'organizations', ['org_id'], ['id'], ondelete='RESTRICT')


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f('fk_emails_org_id_organizations'), 'emails', type_='foreignkey')
    op.drop_index('uq_emails_org_channel_source_ref', table_name='emails', postgresql_where=sa.text('source_ref IS NOT NULL'))
    op.drop_index('ix_emails_org_id_received_at', table_name='emails')
    op.drop_column('emails', 'source_ref')
    op.drop_column('emails', 'channel')
    op.drop_column('emails', 'org_id')
    op.drop_index('ix_email_actions_email_id', table_name='email_actions')
    op.drop_table('email_actions')
    op.drop_table('organizations')
