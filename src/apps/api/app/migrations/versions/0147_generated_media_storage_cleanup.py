"""A deleted generated take queues its stored files for deletion (KRI-1866).

Revision ID: 0147
Revises: 0145

Renumber and re-chain if another migration lands on main first (0146 is taken by an open PR).

Posts, personas and accounts delete `generated_media_operations` rows by cascade, and none of
those routes touched storage, so a deleted post left its takes' files in the bucket. Like the fal
trigger in 0145, a row trigger fills an outbox in the deleting transaction, whichever path deleted
the row. The outbox is `job_storage_deletions` with a take folder in `object_prefixes`: the
existing sweep (`tasks.sweep_job_storage_deletions`, every 5 minutes) deletes it through the
project reference guard, so a file a kept finished video or a library source still names stays.
`job_id` is the operation id. Operation ids are random UUIDs and never equal a Job or chat id, and
`ON CONFLICT` keeps a second delete of the same id from failing.

A take owns `users/{owner}/plan/{post}/pool/{operation}/` (`fal_video_jobs._folder`), whatever its
state: the folder goes even when its paths were never written on the row. Narration is stored
under `voiceover-uploads/direct/{owner}/{operation}/` instead and is not covered here.

The first try waits 15 minutes, longer than a storing task may run (`time_limit=270`), so a file
uploaded just before the row was deleted is already there when the folder is emptied.
"""

from alembic import op

revision = "0147"
down_revision = "0145"
branch_labels = None
depends_on = None

TABLE = "generated_media_operations"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        """
        CREATE FUNCTION queue_generated_media_storage_deletion() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO job_storage_deletions
                (job_id, object_paths, object_prefixes, next_attempt_at)
            VALUES (
                OLD.id,
                '[]'::jsonb,
                jsonb_build_array(
                    'users/' || OLD.user_id::text || '/plan/' || OLD.plan_item_id::text
                    || '/pool/' || OLD.id::text || '/'
                ),
                now() + interval '15 minutes'
            )
            ON CONFLICT (job_id) DO NOTHING;
            RETURN NULL;
        END $$
        """
    )
    op.execute(
        f"""
        CREATE TRIGGER trg_queue_generated_media_storage_deletion AFTER DELETE ON {TABLE}
        FOR EACH ROW WHEN (OLD.capability IN ('video', 'scene', 'image', 'image_edit'))
        EXECUTE FUNCTION queue_generated_media_storage_deletion()
        """
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Deletions already queued stay and are still swept.
    op.execute(f"DROP TRIGGER trg_queue_generated_media_storage_deletion ON {TABLE}")
    op.execute("DROP FUNCTION queue_generated_media_storage_deletion()")
