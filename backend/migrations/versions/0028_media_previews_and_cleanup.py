"""Add media preview/dominant color columns and remove app_announcements."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0028_media_previews_and_cleanup"
down_revision: str | None = "0027_album_nsfw"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("media", sa.Column("preview_path", sa.String(1024), nullable=True))
    op.add_column("media", sa.Column("preview_width", sa.Integer(), nullable=True))
    op.add_column("media", sa.Column("preview_height", sa.Integer(), nullable=True))
    op.add_column("media", sa.Column("dominant_color", sa.String(7), nullable=True))
    op.execute(
        "ALTER TABLE users DROP COLUMN IF EXISTS last_seen_announcement_id CASCADE"
    )
    op.execute("DROP TABLE IF EXISTS app_announcements CASCADE")
    op.execute("DROP TYPE IF EXISTS announcement_severity_enum")


def downgrade():
    announcement_severity_enum = sa.Enum(
        "info", "warning", "critical", name="announcement_severity_enum"
    )
    announcement_severity_enum.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "app_announcements",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("version", sa.String(64), nullable=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "severity",
            postgresql.ENUM(
                "info",
                "warning",
                "critical",
                name="announcement_severity_enum",
                create_type=False,
            ),
            nullable=False,
            server_default="info",
        ),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "last_seen_announcement_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("app_announcements.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.drop_column("media", "dominant_color")
    op.drop_column("media", "preview_height")
    op.drop_column("media", "preview_width")
    op.drop_column("media", "preview_path")
