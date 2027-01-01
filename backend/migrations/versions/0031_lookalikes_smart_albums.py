"""Look-alike detection (phash index, stacks, ignored pairs), OCR revision, smart albums."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0031_lookalikes_smart_albums"
down_revision: str | None = "0030_search_indexes"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_media_phash", "media", ["phash"])
    op.add_column(
        "media",
        sa.Column(
            "stack_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("media.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_media_stack_id", "media", ["stack_id"])
    op.add_column("media", sa.Column("ocr_version", sa.String(32), nullable=True))
    op.create_table(
        "media_lookalike_ignores",
        sa.Column(
            "media_a_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("media.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "media_b_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("media.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("media_a_id < media_b_id", name="ck_lookalike_ignore_order"),
    )
    op.create_index(
        "ix_media_lookalike_ignores_media_b_id",
        "media_lookalike_ignores",
        ["media_b_id"],
    )
    op.add_column(
        "albums",
        sa.Column("smart_query", postgresql.JSONB(), nullable=True),
    )


def downgrade():
    op.drop_column("albums", "smart_query")
    op.drop_index(
        "ix_media_lookalike_ignores_media_b_id", table_name="media_lookalike_ignores"
    )
    op.drop_table("media_lookalike_ignores")
    op.drop_column("media", "ocr_version")
    op.drop_index("ix_media_stack_id", table_name="media")
    op.drop_column("media", "stack_id")
    op.drop_index("ix_media_phash", table_name="media")
