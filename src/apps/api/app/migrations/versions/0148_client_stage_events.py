"""Phone stage events: what the iPhone saw when a send or save never reached us (KRI-1810).

Revision ID: 0148
Revises: 0145

Codes only, no text (`app.schemas.client_stage_events`). Owner, chat and video foreign keys
cascade, so account erasure and chat or video deletion take the rows with them; the daily
`tasks.prune_client_stage_events` removes rows received more than 30 days ago.

0146 (KRI-1809) and 0147 (KRI-1866) are claimed by open PRs; whichever merges first, the
others rechain their `down_revision` onto it.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0148"
down_revision = "0145"
branch_labels = None
depends_on = None

TABLE = "client_stage_events"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_id", UUID(as_uuid=True), nullable=False),
        sa.Column("attempt_id", sa.String(36), nullable=False),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("code", sa.String(48), nullable=False),
        sa.Column(
            "thread_id",
            UUID(as_uuid=True),
            sa.ForeignKey("creation_threads.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "job_id",
            UUID(as_uuid=True),
            sa.ForeignKey("jobs.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("client_build", sa.String(32), nullable=False),
        sa.Column("client_version", sa.String(16), nullable=False),
        sa.Column("occurred_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column(
            "received_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("elapsed_ms", sa.BigInteger(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("http_status", sa.SmallInteger(), nullable=True),
        sa.UniqueConstraint("owner_id", "event_id", name="uq_client_stage_events_owner_event"),
        sa.CheckConstraint(
            "stage IN ('submit', 'progress', 'recovery', 'save') AND elapsed_ms >= 0 "
            "AND seq >= 0 AND (http_status IS NULL OR http_status BETWEEN 100 AND 599)",
            name="ck_client_stage_events_shape",
        ),
    )
    op.create_index("idx_client_stage_events_owner_occurred", TABLE, ["owner_id", "occurred_at"])
    op.create_index("idx_client_stage_events_thread_attempt", TABLE, ["thread_id", "attempt_id"])
    op.create_index("idx_client_stage_events_job", TABLE, ["job_id"])
    op.create_index("idx_client_stage_events_received", TABLE, ["received_at"])


def downgrade() -> None:
    op.drop_table(TABLE)
