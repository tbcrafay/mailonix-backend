"""b4 org domains smtp routes

B4 (29 Dec 2026, Tareeqa 2 / apna mail server): nayi tables `org_domains` (email domain -> company) aur
`smtp_routes` (company ka wapsi ka raasta; password encrypted). Purane data par koi asar nahi.

Revision ID: 98e5e198d4c3
Revises: bcae87e1b13d
Create Date: 2026-12-29 12:17:06.132952

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '98e5e198d4c3'
down_revision: Union[str, Sequence[str], None] = 'bcae87e1b13d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('org_domains',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('org_id', sa.Uuid(), nullable=False),
    sa.Column('domain', sa.String(length=253), nullable=False),
    sa.Column('verified', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('domain = lower(domain)', name=op.f('ck_org_domains_domain_lowercase')),
    sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], name=op.f('fk_org_domains_org_id_organizations'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_org_domains')),
    sa.UniqueConstraint('domain', name=op.f('uq_org_domains_domain'))
    )
    op.create_table('smtp_routes',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('org_id', sa.Uuid(), nullable=False),
    sa.Column('host', sa.String(length=253), nullable=False),
    sa.Column('port', sa.Integer(), nullable=False),
    sa.Column('tls', sa.String(length=16), nullable=False),
    sa.Column('username', sa.String(length=320), nullable=True),
    sa.Column('password_enc', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("tls IN ('none', 'starttls', 'ssl')", name=op.f('ck_smtp_routes_tls')),
    sa.CheckConstraint('port BETWEEN 1 AND 65535', name=op.f('ck_smtp_routes_port')),
    sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], name=op.f('fk_smtp_routes_org_id_organizations'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_smtp_routes')),
    sa.UniqueConstraint('org_id', name=op.f('uq_smtp_routes_org_id'))
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('smtp_routes')
    op.drop_table('org_domains')
