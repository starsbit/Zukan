"""Albums can be marked NSFW; index album_media.media_id for membership lookups."""

from alembic import op
import sqlalchemy as sa

revision = "0027_album_nsfw"
down_revision = "0026_library_ingest"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "albums",
        sa.Column("is_nsfw", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_album_media_media_id", "album_media", ["media_id"])


def downgrade():
    op.drop_index("ix_album_media_media_id", table_name="album_media")
    op.drop_column("albums", "is_nsfw")
