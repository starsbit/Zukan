"""Add PostgreSQL background_jobs queue and cross-process app_settings state."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0029_background_jobs"
down_revision: str | None = "0028_media_previews_and_cleanup"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "background_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("job_type", sa.String(64), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=True),
        sa.Column("dedupe_key", sa.String(255), nullable=True),
        sa.Column(
            "status",
            sa.String(24),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "priority",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "max_attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("3"),
        ),
        sa.Column(
            "run_after",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("locked_by", sa.String(128), nullable=True),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_background_jobs_entity_id",
        "background_jobs",
        ["entity_id"],
    )
    op.create_index(
        "uq_background_jobs_active_dedupe_key",
        "background_jobs",
        ["dedupe_key"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'running')"),
    )
    op.create_index(
        "ix_background_jobs_pending_schedule",
        "background_jobs",
        [
            "job_type",
            sa.text("priority DESC"),
            sa.text("run_after ASC"),
            sa.text("created_at ASC"),
        ],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "ix_background_jobs_running_heartbeat",
        "background_jobs",
        ["heartbeat_at"],
        postgresql_where=sa.text("status = 'running'"),
    )

    op.add_column(
        "app_settings",
        sa.Column("tagger_active_backend", sa.String(64), nullable=True),
    )
    op.add_column(
        "app_settings",
        sa.Column("tagger_status", sa.String(24), nullable=True),
    )
    op.add_column(
        "app_settings",
        sa.Column("tagger_target_backend", sa.String(64), nullable=True),
    )
    op.add_column(
        "app_settings",
        sa.Column("tagger_error", sa.Text(), nullable=True),
    )
    op.add_column(
        "app_settings",
        sa.Column("tagger_execution_provider", sa.String(128), nullable=True),
    )
    op.add_column(
        "app_settings",
        sa.Column("tagger_updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "app_settings",
        sa.Column("runtime_config", postgresql.JSONB(), nullable=True),
    )

    op.execute(
        """
        INSERT INTO background_jobs (id, job_type, entity_id, dedupe_key, status, priority)
        SELECT gen_random_uuid(), 'tag_media', id, 'tag_media:' || id::text, 'pending', 10
        FROM media
        WHERE deleted_at IS NULL
          AND lower(tagging_status::text) IN ('pending', 'processing')
        ON CONFLICT (dedupe_key) WHERE status IN ('pending', 'running') DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO background_jobs (id, job_type, entity_id, dedupe_key, status, priority)
        SELECT gen_random_uuid(), 'embedding_backfill', ibi.id, 'embedding_backfill:' || ibi.id::text, 'pending', -1
        FROM import_batch_items ibi
        JOIN import_batches ib ON ib.id = ibi.batch_id
        WHERE lower(ib.type::text) = 'embedding_backfill'
          AND lower(ibi.status::text) IN ('pending', 'processing')
        ON CONFLICT (dedupe_key) WHERE status IN ('pending', 'running') DO NOTHING
        """
    )


def downgrade():
    op.drop_column("app_settings", "runtime_config")
    op.drop_column("app_settings", "tagger_updated_at")
    op.drop_column("app_settings", "tagger_execution_provider")
    op.drop_column("app_settings", "tagger_error")
    op.drop_column("app_settings", "tagger_target_backend")
    op.drop_column("app_settings", "tagger_status")
    op.drop_column("app_settings", "tagger_active_backend")

    op.drop_index("ix_background_jobs_running_heartbeat", table_name="background_jobs")
    op.drop_index("ix_background_jobs_pending_schedule", table_name="background_jobs")
    op.drop_index("uq_background_jobs_active_dedupe_key", table_name="background_jobs")
    op.drop_index("ix_background_jobs_entity_id", table_name="background_jobs")
    op.drop_table("background_jobs")
