"""Record which generated-media notice a creator accepted (KRI-1837).

Revision ID: 0143
Revises: 0142

Both columns are nullable and have no default, so existing creators read as not accepted and the
add is a catalog-only change.
"""

import sqlalchemy as sa
from alembic import op

revision = "0143"
down_revision = "0142"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("generated_media_consent_version", sa.Text(), nullable=True))
    op.add_column(
        "users",
        sa.Column("generated_media_consent_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("users", "generated_media_consent_at")
    op.drop_column("users", "generated_media_consent_version")
