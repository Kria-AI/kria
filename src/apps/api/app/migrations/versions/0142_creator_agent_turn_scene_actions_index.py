"""Find the chat turns that carry scene asks (KRI-1743).

Revision ID: 0142
Revises: 0141

``tasks.redrive_chat_scene_actions`` republishes the asks of recent turns whose enqueue was lost.
The index holds only the turns whose plan carries scene asks, so the sweep reads those and no
other turn. ``creator_agent_turns`` is written on every chat turn, so the build runs outside a
transaction and drops first, so a retry after a partial deploy cannot leave an invalid index under
the same name.
"""

from alembic import op

revision = "0142"
down_revision = "0141"
branch_labels = None
depends_on = None

INDEX = "idx_creator_agent_turns_scene_actions"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        op.execute(
            f"CREATE INDEX CONCURRENTLY {INDEX} ON creator_agent_turns (created_at) "
            "WHERE jsonb_typeof(plan_json -> 'scene_actions') = 'array'"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
