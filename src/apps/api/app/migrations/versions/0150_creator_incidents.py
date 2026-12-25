"""Store repeat-failure incidents per creator (KRI-1809).

Revision ID: 0150
Revises: 0149

``creator_incidents`` holds one row per failure occurrence (ids, kinds, codes, times; no text),
unique per source row and occurrence so a refresh never counts twice. ``creator_incident_cursor``
is the refresh's single cursor row. The refresh reads chat turns changed since its cursor, so
``creator_agent_turns`` gets an ``(updated_at, id)`` index. That table is written on every chat
turn, so the index is built outside a transaction and dropped first, so a retry after a partial
deploy cannot leave an invalid index under the same name (as 0142). It is built before the tables:
the autocommit block commits whatever DDL precedes it, so a later failure must not find tables
created and 0150 unrecorded.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0150"
down_revision = "0149"
branch_labels = None
depends_on = None

TURN_INDEX = "idx_creator_agent_turns_updated_cursor"


def upgrade() -> None:
    # Before any transactional DDL, so a failed build leaves nothing to undo (module docstring).
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {TURN_INDEX}")
        op.execute(
            f"CREATE INDEX CONCURRENTLY {TURN_INDEX} ON creator_agent_turns (updated_at, id)"
        )
    op.create_table(
        "creator_incidents",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "creator_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("thread_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("project_key", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("stage", sa.Text(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("source_kind", sa.Text(), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("occurrence_key", sa.Text(), nullable=False),
        sa.Column("occurred_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("recovered_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("recovered_by", sa.Text(), nullable=True),
        sa.Column("linked_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("evidence", sa.Text(), nullable=False, server_default="full"),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "kind IN ('refusal', 'terminal_failure', 'stalled', 'contradiction')",
            name="ck_creator_incidents_kind",
        ),
        sa.CheckConstraint(
            "source_kind IN ('turn', 'job', 'event')", name="ck_creator_incidents_source_kind"
        ),
        sa.CheckConstraint(
            "evidence IN ('full', 'partial', 'weak')", name="ck_creator_incidents_evidence"
        ),
        sa.CheckConstraint(
            "length(code) <= 80 AND length(stage) <= 40 AND length(occurrence_key) <= 120",
            name="ck_creator_incidents_code_shaped",
        ),
        sa.UniqueConstraint(
            "source_kind", "source_id", "occurrence_key", name="uq_creator_incidents_occurrence"
        ),
    )
    op.create_index(
        "idx_creator_incidents_group",
        "creator_incidents",
        ["kind", "stage", "code", "occurred_at"],
    )
    op.create_index(
        "idx_creator_incidents_creator", "creator_incidents", ["creator_id", "occurred_at"]
    )
    op.create_index("idx_creator_incidents_occurred", "creator_incidents", ["occurred_at"])
    op.create_index(
        "idx_creator_incidents_open_project",
        "creator_incidents",
        ["project_key", "occurred_at"],
        postgresql_where=sa.text("recovered_at IS NULL"),
    )
    op.create_table(
        "creator_incident_cursor",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("turns_after_updated_at", sa.TIMESTAMP(timezone=True)),
        sa.Column("turns_after_id", postgresql.UUID(as_uuid=True)),
        sa.Column("jobs_after_updated_at", sa.TIMESTAMP(timezone=True)),
        sa.Column("jobs_after_id", postgresql.UUID(as_uuid=True)),
        sa.Column("started_at", sa.TIMESTAMP(timezone=True)),
        sa.Column("last_run_at", sa.TIMESTAMP(timezone=True)),
        sa.Column(
            "summary", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.CheckConstraint("id = 1", name="ck_creator_incident_cursor_singleton"),
    )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {TURN_INDEX}")
    op.drop_table("creator_incident_cursor")
    op.drop_table("creator_incidents")
