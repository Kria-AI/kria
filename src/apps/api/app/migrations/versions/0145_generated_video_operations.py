"""Paid fal video jobs ride the generated-media operation (KRI-1818).

Revision ID: 0145
Revises: 0144

`fal_request_deletions` has no foreign keys because its rows outlive the account they came from. A
trigger fills it, because posts, personas and accounts each delete operations by cascade.
"""

import sqlalchemy as sa
from alembic import op

revision = "0145"
down_revision = "0144"
branch_labels = None
depends_on = None

TABLE = "generated_media_operations"
TEXT_COLUMNS = (
    "fal_status_url",
    "fal_response_url",
    "fal_cancel_url",
    "take_key",
    "approved_digest",
    "price_version",
    "original_path",
    "original_sha256",
)
COST_COLUMNS = ("estimate_usd", "actual_usd")


def _replace_check(name: str, condition: str) -> None:
    op.drop_constraint(name, TABLE, type_="check")
    op.create_check_constraint(name, TABLE, condition)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for name in TEXT_COLUMNS:
        op.add_column(TABLE, sa.Column(name, sa.Text(), nullable=True))
    for name in COST_COLUMNS:
        op.add_column(TABLE, sa.Column(name, sa.Numeric(12, 6), nullable=True))
    _replace_check(
        "ck_generated_media_capability",
        "capability IN ('image', 'image_edit', 'narration', 'scene', 'video')",
    )
    _replace_check(
        "ck_generated_media_state",
        "state IN ('pending', 'submitting', 'queued', 'rendering', 'provider_complete', 'ready', "
        "'unknown', 'failed', 'cancelled')",
    )
    op.create_check_constraint(
        "ck_generated_media_take", TABLE, "(capability = 'video') = (take_key IS NOT NULL)"
    )
    op.create_index(
        "uq_generated_media_take",
        TABLE,
        ["user_id", "take_key"],
        unique=True,
        postgresql_where=sa.text("take_key IS NOT NULL"),
    )
    op.create_table(
        "fal_request_deletions",
        sa.Column("request_id", sa.Text(), primary_key=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("idx_fal_request_deletions_due", "fal_request_deletions", ["next_attempt_at"])
    op.execute(
        """
        CREATE FUNCTION queue_fal_request_deletion() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO fal_request_deletions (request_id) VALUES (OLD.provider_request_id)
            ON CONFLICT DO NOTHING;
            RETURN NULL;
        END $$
        """
    )
    op.execute(
        f"""
        CREATE TRIGGER trg_queue_fal_request_deletion AFTER DELETE ON {TABLE}
        FOR EACH ROW WHEN (OLD.capability = 'video' AND OLD.provider_request_id IS NOT NULL)
        EXECUTE FUNCTION queue_fal_request_deletion()
        """
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(f"DROP TRIGGER trg_queue_fal_request_deletion ON {TABLE}")
    op.execute("DROP FUNCTION queue_fal_request_deletion()")
    op.drop_table("fal_request_deletions")
    op.drop_index("uq_generated_media_take", table_name=TABLE)
    op.drop_constraint("ck_generated_media_take", TABLE, type_="check")
    # The older constraints cannot hold these rows. Erasures still owed to fal go with the table.
    op.execute(f"DELETE FROM {TABLE} WHERE capability = 'video'")
    _replace_check(
        "ck_generated_media_state",
        "state IN ('pending', 'submitting', 'rendering', 'provider_complete', 'ready', "
        "'unknown', 'failed')",
    )
    _replace_check(
        "ck_generated_media_capability",
        "capability IN ('image', 'image_edit', 'narration', 'scene')",
    )
    for name in (*COST_COLUMNS, *TEXT_COLUMNS):
        op.drop_column(TABLE, name)
