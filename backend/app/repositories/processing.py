import uuid
from datetime import datetime
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.config import settings
from sqlalchemy.orm import selectinload
from backend.app.models.auth import User
from backend.app.models.media import Media, MediaTag, TaggingStatus
from backend.app.models.relations import MediaEntity, MediaEntityType
from backend.app.models.processing import (
    BatchStatus,
    BatchType,
    ImportBatch,
    ImportBatchItem,
)
from backend.app.utils.media_classification import (
    effective_nsfw_expr,
    effective_sensitive_expr,
)


class ImportBatchRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_id(self, batch_id: uuid.UUID) -> ImportBatch | None:
        return (
            await self.db.execute(select(ImportBatch).where(ImportBatch.id == batch_id))
        ).scalar_one_or_none()

    async def get_by_id_for_user(self, batch_id: uuid.UUID) -> ImportBatch | None:
        return (
            await self.db.execute(select(ImportBatch).where(ImportBatch.id == batch_id))
        ).scalar_one_or_none()

    async def list_for_user(self, *, offset: int, limit: int) -> list[ImportBatch]:
        return (
            (
                await self.db.execute(
                    select(ImportBatch)
                    .order_by(ImportBatch.created_at.desc())
                    .offset(offset)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )

    async def count_for_user(self) -> int:
        return (
            await self.db.execute(select(func.count()).select_from(ImportBatch))
        ).scalar_one()

    async def list_by_status(self, status: BatchStatus) -> list[ImportBatch]:
        return (
            (
                await self.db.execute(
                    select(ImportBatch)
                    .where(ImportBatch.status == status)
                    .order_by(ImportBatch.created_at.desc())
                )
            )
            .scalars()
            .all()
        )

    async def get_latest_for_user_by_type(
        self, batch_type: BatchType
    ) -> ImportBatch | None:
        return (
            await self.db.execute(
                select(ImportBatch)
                .where(ImportBatch.type == batch_type)
                .order_by(ImportBatch.created_at.desc(), ImportBatch.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def list_running(self) -> list[ImportBatch]:
        return (
            await self.db.execute(
                select(ImportBatch).where(ImportBatch.status == BatchStatus.running)
            )
        ).scalars().all()


class ImportBatchItemRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_id(self, item_id: uuid.UUID) -> ImportBatchItem | None:
        return (
            await self.db.execute(
                select(ImportBatchItem).where(ImportBatchItem.id == item_id)
            )
        ).scalar_one_or_none()

    async def list_for_batch(self, batch_id: uuid.UUID, *, offset: int, limit: int) -> list[ImportBatchItem]:
        return (
            await self.db.execute(
                select(ImportBatchItem)
                .where(ImportBatchItem.batch_id == batch_id)
                .offset(offset)
                .limit(limit)
            )
        ).scalars().all()

    async def count_for_batch(self, batch_id: uuid.UUID) -> int:
        return (
            await self.db.execute(
                select(func.count()).select_from(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id)
            )
        ).scalar_one()

    async def get_for_media(self, media_id: uuid.UUID) -> list[ImportBatchItem]:
        return (
            await self.db.execute(
                select(ImportBatchItem).where(ImportBatchItem.media_id == media_id)
            )
        ).scalars().all()

    async def get_pending_for_batch(self, batch_id: uuid.UUID) -> list[ImportBatchItem]:
        from backend.app.models.processing import ItemStatus
        return (
            await self.db.execute(
                select(ImportBatchItem).where(
                    ImportBatchItem.batch_id == batch_id,
                    ImportBatchItem.status == ItemStatus.pending,
                )
            )
        ).scalars().all()

    async def list_all_review_candidates_for_user(
        self, *, batch_types: list[BatchType] | None = None
    ) -> list[ImportBatchItem]:
        has_character = _media_has_named_entity(MediaEntityType.character)
        has_series = _media_has_named_entity(MediaEntityType.series)
        stmt = (
            select(ImportBatchItem)
            .join(ImportBatch, ImportBatch.id == ImportBatchItem.batch_id)
            .join(Media, Media.id == ImportBatchItem.media_id)
            .options(
                selectinload(ImportBatchItem.media).selectinload(Media.entities),
                selectinload(ImportBatchItem.media)
                .selectinload(Media.media_tags)
                .selectinload(MediaTag.tag),
                selectinload(ImportBatchItem.batch),
            )
            .where(
                ImportBatchItem.media_id.is_not(None),
                Media.deleted_at.is_(None),
                Media.tagging_status == TaggingStatus.DONE,
                Media.metadata_review_dismissed.is_(False),
                *_user_classification_filters(),
                or_(~has_character, ~has_series),
            )
            .order_by(ImportBatchItem.updated_at.desc(), ImportBatchItem.id.desc())
        )
        if batch_types:
            stmt = stmt.where(ImportBatch.type.in_(batch_types))
        return (await self.db.execute(stmt)).scalars().all()

    async def list_review_candidates_for_batch(
        self, batch_id: uuid.UUID
    ) -> list[ImportBatchItem]:
        has_character = _media_has_named_entity(MediaEntityType.character)
        has_series = _media_has_named_entity(MediaEntityType.series)
        stmt = (
            select(ImportBatchItem)
            .join(ImportBatch, ImportBatch.id == ImportBatchItem.batch_id)
            .join(Media, Media.id == ImportBatchItem.media_id)
            .options(
                selectinload(ImportBatchItem.media).selectinload(Media.entities),
                selectinload(ImportBatchItem.media)
                .selectinload(Media.media_tags)
                .selectinload(MediaTag.tag),
            )
            .where(
                ImportBatchItem.batch_id == batch_id,
                ImportBatchItem.media_id.is_not(None),
                Media.deleted_at.is_(None),
                Media.tagging_status == TaggingStatus.DONE,
                Media.metadata_review_dismissed.is_(False),
                *_user_classification_filters(),
                or_(~has_character, ~has_series),
            )
            .order_by(ImportBatchItem.updated_at.desc(), ImportBatchItem.id.desc())
        )
        return (await self.db.execute(stmt)).scalars().all()

    async def list_review_summary_for_user(
        self,
    ) -> list[tuple[uuid.UUID, datetime, int]]:
        has_character = (
            select(MediaEntity.id)
            .where(
                MediaEntity.media_id == Media.id,
                MediaEntity.entity_type == MediaEntityType.character,
                func.length(func.btrim(MediaEntity.name)) > 0,
            )
            .limit(1)
            .exists()
        )
        has_series = (
            select(MediaEntity.id)
            .where(
                MediaEntity.media_id == Media.id,
                MediaEntity.entity_type == MediaEntityType.series,
                func.length(func.btrim(MediaEntity.name)) > 0,
            )
            .limit(1)
            .exists()
        )
        stmt = (
            select(
                ImportBatch.id,
                ImportBatch.created_at,
                func.count(ImportBatchItem.id).label("unresolved_count"),
            )
            .join(ImportBatchItem, ImportBatch.id == ImportBatchItem.batch_id)
            .join(Media, Media.id == ImportBatchItem.media_id)
            .where(
                ImportBatch.type == BatchType.upload,
                Media.deleted_at.is_(None),
                Media.tagging_status == TaggingStatus.DONE,
                Media.metadata_review_dismissed.is_(False),
                *_user_classification_filters(),
                or_(~has_character, ~has_series),
            )
            .group_by(ImportBatch.id, ImportBatch.created_at)
            .order_by(ImportBatch.created_at.desc(), ImportBatch.id.desc())
        )
        return [
            (row.id, row.created_at, int(row.unresolved_count))
            for row in (await self.db.execute(stmt)).all()
        ]


def _media_has_named_entity(entity_type: MediaEntityType):
    return (
        select(MediaEntity.id)
        .where(
            MediaEntity.media_id == Media.id,
            MediaEntity.entity_type == entity_type,
            func.length(func.btrim(MediaEntity.name)) > 0,
        )
        .limit(1)
        .exists()
    )


def _user_classification_filters():
    if settings.demo_mode:
        return (effective_nsfw_expr().is_(False), effective_sensitive_expr().is_(False))
    show_nsfw_subq = select(User.show_nsfw).limit(1).scalar_subquery()
    show_sensitive_subq = select(User.show_sensitive).limit(1).scalar_subquery()
    return (
        or_(show_nsfw_subq.is_(True), effective_nsfw_expr().is_(False)),
        or_(show_sensitive_subq.is_(True), effective_sensitive_expr().is_(False)),
    )
