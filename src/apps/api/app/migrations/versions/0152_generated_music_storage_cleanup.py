"""A deleted music take queues its stored file for deletion too (KRI-1866).

Revision ID: 0152
Revises: 0151

0148 queues the folder of a deleted video, scene, image or image-edit take. A music take is stored
elsewhere, `generated/{owner}/{post}/{operation}/` (`fal_music_jobs.admit_music_job`), so a deleted
post left its instrumental in the bucket. This trigger does the same for `music` rows, in the same
outbox and with the same 15-minute first try, longer than the storing task may run
(`time_limit=270`). The sweep deletes the folder through the project reference guard, which reads
the owner from a `generated/` key, so a file a kept edit or a library source still names stays
until the last one lets go of it.

0148's function and trigger are left as they are, so this downgrade cannot change them.
"""

from alembic import op

revision = "0152"
down_revision = "0151"
branch_labels = None
depends_on = None

TABLE = "generated_media_operations"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        """
        CREATE FUNCTION queue_generated_music_storage_deletion() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO job_storage_deletions
                (job_id, object_paths, object_prefixes, next_attempt_at)
            VALUES (
                OLD.id,
                '[]'::jsonb,
                jsonb_build_array(
                    'generated/' || OLD.user_id::text || '/' || OLD.plan_item_id::text
                    || '/' || OLD.id::text || '/'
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
        CREATE TRIGGER trg_queue_generated_music_storage_deletion AFTER DELETE ON {TABLE}
        FOR EACH ROW WHEN (OLD.capability = 'music')
        EXECUTE FUNCTION queue_generated_music_storage_deletion()
        """
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Deletions already queued stay and are still swept.
    op.execute(f"DROP TRIGGER trg_queue_generated_music_storage_deletion ON {TABLE}")
    op.execute("DROP FUNCTION queue_generated_music_storage_deletion()")
