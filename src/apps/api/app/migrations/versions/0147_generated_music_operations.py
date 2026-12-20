"""Paid fal music jobs ride the generated-media operation (KRI-1825).

Revision ID: 0147
Revises: 0146

A music take uses the same fal columns as a video take. The take-key check and the
erasure trigger now cover both capabilities.
"""

from alembic import op

revision = "0147"
down_revision = "0146"
branch_labels = None
depends_on = None

TABLE = "generated_media_operations"


def _replace_check(name: str, condition: str) -> None:
    op.drop_constraint(name, TABLE, type_="check")
    op.create_check_constraint(name, TABLE, condition)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    _replace_check(
        "ck_generated_media_capability",
        "capability IN ('image', 'image_edit', 'narration', 'scene', 'video', 'music')",
    )
    _replace_check(
        "ck_generated_media_take",
        "(capability IN ('video', 'music')) = (take_key IS NOT NULL)",
    )
    op.execute(f"DROP TRIGGER trg_queue_fal_request_deletion ON {TABLE}")
    op.execute(
        f"""
        CREATE TRIGGER trg_queue_fal_request_deletion AFTER DELETE ON {TABLE}
        FOR EACH ROW WHEN (
            OLD.capability IN ('video', 'music') AND OLD.provider_request_id IS NOT NULL
        )
        EXECUTE FUNCTION queue_fal_request_deletion()
        """
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(f"DROP TRIGGER trg_queue_fal_request_deletion ON {TABLE}")
    op.execute(
        f"""
        CREATE TRIGGER trg_queue_fal_request_deletion AFTER DELETE ON {TABLE}
        FOR EACH ROW WHEN (OLD.capability = 'video' AND OLD.provider_request_id IS NOT NULL)
        EXECUTE FUNCTION queue_fal_request_deletion()
        """
    )
    op.execute(f"DELETE FROM {TABLE} WHERE capability = 'music'")
    _replace_check(
        "ck_generated_media_take",
        "(capability = 'video') = (take_key IS NOT NULL)",
    )
    _replace_check(
        "ck_generated_media_capability",
        "capability IN ('image', 'image_edit', 'narration', 'scene', 'video')",
    )
