"""Add pg_trgm extension, generated search columns, and GIN/B-tree search indexes."""

from alembic import op
import sqlalchemy as sa

revision: str = "0030_search_indexes"
down_revision: str | None = "0029_background_jobs"
branch_labels = None
depends_on = None

_SEARCH_INDEXES: tuple[tuple[str, str], ...] = (
    (
        "ix_tags_normalized_name",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_tags_normalized_name ON tags (normalized_name)",
    ),
    (
        "ix_tags_normalized_name_trgm",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_tags_normalized_name_trgm ON tags USING gin (normalized_name gin_trgm_ops)",
    ),
    (
        "ix_tags_name_trgm",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_tags_name_trgm ON tags USING gin (name gin_trgm_ops)",
    ),
    (
        "ix_owned_entities_normalized_name_trgm",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_owned_entities_normalized_name_trgm ON owned_entities USING gin (normalized_name gin_trgm_ops)",
    ),
    (
        "ix_owned_entities_name_trgm",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_owned_entities_name_trgm ON owned_entities USING gin (name gin_trgm_ops)",
    ),
    (
        "ix_media_entities_type_normalized_name_media_id",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_media_entities_type_normalized_name_media_id ON media_entities (entity_type, normalized_name, media_id)",
    ),
    (
        "ix_media_entities_normalized_name_trgm",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_media_entities_normalized_name_trgm ON media_entities USING gin (normalized_name gin_trgm_ops)",
    ),
    (
        "ix_media_ocr_searchable_trgm",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_media_ocr_searchable_trgm ON media USING gin (ocr_searchable gin_trgm_ops)",
    ),
)


def _create_index_concurrently(index_name: str, create_sql: str) -> None:
    bind = op.get_bind()
    is_valid = bind.execute(
        sa.text(
            """
            SELECT i.indisvalid
            FROM pg_index i
            JOIN pg_class c ON c.oid = i.indexrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = current_schema()
              AND c.relname = :index_name
            """
        ),
        {"index_name": index_name},
    ).scalar_one_or_none()
    if is_valid is False:
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}")
    op.execute(create_sql)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(
        "ALTER TABLE tags ADD COLUMN IF NOT EXISTS normalized_name TEXT GENERATED ALWAYS AS (btrim(regexp_replace(lower(coalesce(name, '')), '[^a-z0-9]+', '_', 'g'), '_')) STORED NOT NULL"
    )
    op.execute(
        "ALTER TABLE media_entities ADD COLUMN IF NOT EXISTS normalized_name TEXT GENERATED ALWAYS AS (btrim(regexp_replace(lower(coalesce(name, '')), '[^a-z0-9]+', '_', 'g'), '_')) STORED NOT NULL"
    )
    op.execute(
        "ALTER TABLE media ADD COLUMN IF NOT EXISTS ocr_searchable TEXT GENERATED ALWAYS AS (lower(coalesce(nullif(ocr_text_override, ''), ocr_text, ''))) STORED NOT NULL"
    )

    with op.get_context().autocommit_block():
        for index_name, create_sql in _SEARCH_INDEXES:
            _create_index_concurrently(index_name, create_sql)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for index_name, _ in reversed(_SEARCH_INDEXES):
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}")

    op.execute("ALTER TABLE media DROP COLUMN IF EXISTS ocr_searchable")
    op.execute("ALTER TABLE media_entities DROP COLUMN IF EXISTS normalized_name")
    op.execute("ALTER TABLE tags DROP COLUMN IF EXISTS normalized_name")
