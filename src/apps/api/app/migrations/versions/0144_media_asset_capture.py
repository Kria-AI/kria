"""Keep when and where a saved upload was filmed on its catalogue asset (KRI-1853).

Revision ID: 0144
Revises: 0143

Nullable with no default: existing assets read as "no capture stored" and the add is a
catalog-only change.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0144"
down_revision = "0143"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "media_assets",
        sa.Column("capture", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("media_assets", "capture")
