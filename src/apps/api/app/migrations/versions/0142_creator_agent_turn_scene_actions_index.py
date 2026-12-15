"""Find the chat turns that carry scene asks (KRI-1743).

Revision ID: 0142
Revises: 0141

``tasks.redrive_chat_scene_actions`` republishes the asks of recent turns whose enqueue was lost.
The index holds only the turns whose plan carries scene asks, so the sweep reads those and no
other turn.
"""

import sqlalchemy as sa
from alembic import op

revision = "0142"
down_revision = "0141"
branch_labels = None
depends_on = None

INDEX = "idx_creator_agent_turns_scene_actions"


def upgrade() -> None:
    op.create_index(
        INDEX,
        "creator_agent_turns",
        ["created_at"],
        postgresql_where=sa.text("jsonb_typeof(plan_json -> 'scene_actions') = 'array'"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="creator_agent_turns")
