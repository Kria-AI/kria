"""Keep an effect's chosen frame pair and join decision with its post (KRI-1817).

Revision ID: 0151
Revises: 0150

`effect_joins` holds one row per join: its current record, the versions before it for Undo, and a
version number that a save must name. The frames are PNGs in
`users/{owner}/plan/{post}/pool/{join}/`, the shape of a generated take's folder, so the trigger
function of 0148 queues that folder when the row goes with its post, persona or account.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0151"
down_revision = "0150"
branch_labels = None
depends_on = None

TABLE = "effect_joins"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "plan_item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("plan_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("record", postgresql.JSONB(), nullable=False),
        sa.Column(
            "earlier", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("version >= 1", name="ck_effect_joins_version"),
    )
    op.create_index("idx_effect_joins_item", TABLE, ["plan_item_id"])
    op.create_index("idx_effect_joins_user", TABLE, ["user_id"])
    op.execute(
        f"""
        CREATE TRIGGER trg_queue_effect_join_storage_deletion AFTER DELETE ON {TABLE}
        FOR EACH ROW EXECUTE FUNCTION queue_generated_media_storage_deletion()
        """
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_table(TABLE)
