"""Find the chat turns that carry clip offers (KRI-1822).

Revision ID: 0146
Revises: 0145

``tasks.redrive_chat_cutaway_actions`` republishes the offers of recent turns whose enqueue
was lost. The index holds only the turns whose plan carries clip offers.
"""

from alembic import op

revision = "0146"
down_revision = "0145"
branch_labels = None
depends_on = None

INDEX = "idx_creator_agent_turns_cutaway_actions"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        op.execute(
            f"CREATE INDEX CONCURRENTLY {INDEX} ON creator_agent_turns (created_at) "
            "WHERE jsonb_typeof(plan_json -> 'cutaway_actions') = 'array'"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
