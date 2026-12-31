"""b5 org domains verified at

B5 (31 Dec 2026, Tareeqa 1 / gateway): `org_domains.verified_at` (tasdeeq kab hui; nullable). Purane rows
khaali rehte hain; jo pehle se verified hain un ka waqt maloom nahi.

Revision ID: f7f4ee1c6bb1
Revises: 98e5e198d4c3
Create Date: 2026-12-31 21:33:51.274282

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f7f4ee1c6bb1'
down_revision: Union[str, Sequence[str], None] = '98e5e198d4c3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('org_domains', sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('org_domains', 'verified_at')
