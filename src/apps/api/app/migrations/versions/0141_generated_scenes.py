"""Generated scenes ride the generated-media operation (KRI-1706).

Revision ID: 0141
Revises: 0140

A `scene` operation keeps the checked scene document it renders (`scene_doc`) and passes
through `rendering` while the worker draws it. Every other capability keeps `scene_doc` NULL.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0141"
down_revision = "0140"
branch_labels = None
depends_on = None

TABLE = "generated_media_operations"


def _replace_check(name: str, condition: str) -> None:
    op.drop_constraint(name, TABLE, type_="check")
    op.create_check_constraint(name, TABLE, condition)


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("scene_doc", pg.JSONB(), nullable=True))
    _replace_check(
        "ck_generated_media_capability",
        "capability IN ('image', 'image_edit', 'narration', 'scene')",
    )
    _replace_check(
        "ck_generated_media_state",
        "state IN ('pending', 'submitting', 'rendering', 'provider_complete', 'ready', "
        "'unknown', 'failed')",
    )
    op.create_check_constraint(
        "ck_generated_media_scene_doc", TABLE, "(capability = 'scene') = (scene_doc IS NOT NULL)"
    )


def downgrade() -> None:
    op.drop_constraint("ck_generated_media_scene_doc", TABLE, type_="check")
    # The rows the older constraints cannot hold. Their admitted videos stay in Visuals.
    op.execute(f"DELETE FROM {TABLE} WHERE capability = 'scene'")
    _replace_check(
        "ck_generated_media_state",
        "state IN ('pending', 'submitting', 'provider_complete', 'ready', 'unknown', 'failed')",
    )
    _replace_check(
        "ck_generated_media_capability", "capability IN ('image', 'image_edit', 'narration')"
    )
    op.drop_column(TABLE, "scene_doc")
