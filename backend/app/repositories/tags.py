from __future__ import annotations
import uuid
from dataclasses import dataclass
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from backend.app.models.auth import User
from backend.app.models.media import Media
from backend.app.models.tags import MediaTag, Tag
from backend.app.utils.pagination import apply_cursor_where_expr
from backend.app.utils.search import (
    escape_like_pattern,
    normalize_metadata_search,
    normalized_token_sequence_like_patterns,
)


@dataclass
class TagListRow:
    id: int
    name: str
    category: int
    media_count: int


class TagRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_id(self, tag_id: int) -> Tag | None:
        return (await self.db.execute(select(Tag).where(Tag.id == tag_id))).scalar_one_or_none()

    async def get_by_name(self, name: str) -> Tag | None:
        return (
            await self.db.execute(select(Tag).where(Tag.name == name))
        ).scalar_one_or_none()

    async def get_by_names(self, names: list[str]) -> dict[str, Tag]:
        tags = (
            (
                await self.db.execute(
                    select(Tag)
                    .where(Tag.name.in_(names))
                    .execution_options(populate_existing=True)
                )
            )
            .scalars()
            .all()
        )
        return {tag.name: tag for tag in tags}

    def _base_accessible_tag_stmt(
        self,
        user: User,
        *,
        category: int | None,
        query: str | None,
    ):
        stmt = (
            select(
                Tag.id.label("id"),
                Tag.name.label("name"),
                Tag.category.label("category"),
                func.count(func.distinct(Media.id)).label("media_count"),
            )
            .join(MediaTag, MediaTag.tag_id == Tag.id)
            .join(Media, Media.id == MediaTag.media_id)
            .where(Media.deleted_at.is_(None))
            .group_by(Tag.id, Tag.name, Tag.category)
        )
        if category is not None:
            stmt = stmt.where(Tag.category == category)
        if query:
            normalized_query = normalize_metadata_search(query)
            conditions = []
            if normalized_query:
                conditions.append(Tag.normalized_name == normalized_query)
                conditions.extend(
                    (
                        Tag.normalized_name.like(pattern, escape="\\")
                        for pattern in normalized_token_sequence_like_patterns(
                            normalized_query
                        )
                    )
                )
            else:
                conditions.append(
                    Tag.name.ilike(f"%{escape_like_pattern(query)}%", escape="\\")
                )
            stmt = stmt.where(or_(*conditions))
        return stmt

    async def count_accessible(
        self,
        user: User,
        *,
        category: int | None,
        query: str | None,
    ) -> int:
        base_stmt = self._base_accessible_tag_stmt(
            user, category=category, query=query
        )
        return (
            await self.db.execute(select(func.count()).select_from(base_stmt.subquery()))
        ).scalar_one()

    async def list_accessible_page(
        self,
        user: User,
        *,
        category: int | None,
        query: str | None,
        sort_by: str = "media_count",
        sort_order: str = "desc",
        after_val: str | int | None = None,
        after_id: int | None = None,
        limit: int = 100,
    ) -> list[TagListRow]:
        subq = self._base_accessible_tag_stmt(
            user, category=category, query=query
        ).subquery()
        stmt = select(subq.c.id, subq.c.name, subq.c.category, subq.c.media_count)
        sort_expr = subq.c.name if sort_by == "name" else subq.c.media_count
        if after_val is not None and after_id is not None:
            stmt = apply_cursor_where_expr(
                stmt,
                sort_expr=sort_expr,
                id_expr=subq.c.id,
                sort_order=sort_order,
                cursor_val=after_val,
                cursor_id=after_id,
            )
        order_exprs = (
            (sort_expr.asc(), subq.c.id.asc())
            if sort_order == "asc"
            else (sort_expr.desc(), subq.c.id.desc())
        )
        rows = (await self.db.execute(stmt.order_by(*order_exprs).limit(limit))).all()
        return [
            TagListRow(
                id=row.id,
                name=row.name,
                category=row.category,
                media_count=row.media_count,
            )
            for row in rows
        ]

    async def list_accessible(
        self,
        user: User,
        *,
        category: int | None,
        query: str | None,
    ):
        stmt = self._base_accessible_tag_stmt(user, category=category, query=query)
        rows = (await self.db.execute(stmt)).all()
        return [
            TagListRow(id=row.id, name=row.name, category=row.category, media_count=row.media_count)
            for row in rows
        ]

    async def count(self, base_stmt) -> int:
        return (await self.db.execute(select(func.count()).select_from(base_stmt.subquery()))).scalar_one()

    async def list(self, *, base_stmt, order_expr, offset: int, limit: int) -> list[Tag]:
        return (await self.db.execute(base_stmt.order_by(order_expr).offset(offset).limit(limit))).scalars().all()

    async def get_media_tags_with_tag(self, media_id: uuid.UUID) -> list[MediaTag]:
        return (
            await self.db.execute(
                select(MediaTag).options(selectinload(MediaTag.tag)).where(MediaTag.media_id == media_id)
            )
        ).scalars().all()

    async def set_media_tag_links(
        self,
        media,
        tag_payloads: list[tuple[str, int, float]],
        *,
        source: str = "auto",
        model_version: str | None = None,
        preserve_manual: bool = True,
    ) -> list[str]:
        """Make ``tag_payloads`` the tags of ``media``; new links get ``source``.

        An "auto" write (the tagger) leaves manual tags alone unless
        ``preserve_manual`` is off. Returns the names it left alone.
        """
        preserved: list[str] = []
        touched_tag_ids: set[int] = set()
        desired_payloads: list[tuple[str, int, float]] = []
        desired_by_name: dict[str, tuple[int, float]] = {}
        for name, category, confidence in tag_payloads:
            if name in desired_by_name:
                continue
            desired_payloads.append((name, category, confidence))
            desired_by_name[name] = (category, confidence)
        existing_media_tags = await self.get_media_tags_with_tag(media.id)
        existing_by_name = {item.tag.name: item for item in existing_media_tags}
        for name, media_tag in existing_by_name.items():
            if (
                source == "auto"
                and preserve_manual
                and getattr(media_tag.source, "value", media_tag.source) == "manual"
            ):
                preserved.append(name)
                continue
            if name in desired_by_name:
                desired_category, desired_confidence = desired_by_name[name]
                if media_tag.tag.category == 0 and desired_category != 0:
                    media_tag.tag.category = desired_category
                media_tag.confidence = desired_confidence
                touched_tag_ids.add(media_tag.tag_id)
                continue
            touched_tag_ids.add(media_tag.tag_id)
            await self.db.delete(media_tag)
        await self.db.flush()
        missing_payloads = sorted(
            [
                (name, category)
                for name, category, _ in desired_payloads
                if name not in existing_by_name
            ],
            key=lambda item: item[0],
        )
        missing_names = [name for name, _ in missing_payloads]
        existing_tag_rows: dict[str, tuple[int, int]] = {}
        existing_tags: dict[str, Tag] = {}
        if missing_names:
            tag_insert = insert(Tag).values(
                [
                    {"name": name, "category": category, "media_count": 0}
                    for name, category in missing_payloads
                ]
            )
            tag_rows = (
                await self.db.execute(
                    tag_insert.on_conflict_do_update(
                        constraint="uq_tags_name",
                        set_={
                            "category": case(
                                (
                                    and_(
                                        Tag.category == 0,
                                        tag_insert.excluded.category != 0,
                                    ),
                                    tag_insert.excluded.category,
                                ),
                                else_=Tag.category,
                            )
                        },
                    ).returning(Tag.id, Tag.name, Tag.category)
                )
            ).all()
            existing_tag_rows = {
                row.name: (int(row.id), int(row.category)) for row in tag_rows
            }
            existing_tags = await self.get_by_names(missing_names)
        for name, category, confidence in desired_payloads:
            if name in existing_by_name:
                continue
            tag = existing_tags.get(name)
            tag_row = existing_tag_rows.get(name)
            if tag is None and tag_row is None:
                raise RuntimeError(
                    f"Failed to create or load tag {name!r} for owner {None}"
                )
            if tag is not None:
                if tag.category == 0 and category != 0:
                    tag.category = category
                tag_id = tag.id
            else:
                tag_id, _tag_category = tag_row
            touched_tag_ids.add(tag_id)
            self.db.add(
                MediaTag(
                    media_id=media.id,
                    tag_id=tag_id,
                    confidence=confidence,
                    source=source,
                    model_version=model_version,
                )
            )
        await self.db.flush()
        await self.recount_tag_ids(touched_tag_ids)
        return preserved

    async def recount_tag_ids(self, tag_ids: set[int]) -> None:
        """Store how many media carry each tag and drop tags nothing uses.

        Media in the trash count too, as they do in the media_tags triggers and
        the startup repair: the delete trigger removes a tag together with its
        links once the stored count reaches zero, and trashed media would come
        back without it. Listings count active media on their own.
        """
        if not tag_ids:
            return

        counts = {
            int(row.tag_id): int(row.media_count)
            for row in (
                await self.db.execute(
                    select(
                        MediaTag.tag_id.label("tag_id"),
                        func.count(MediaTag.media_id).label("media_count"),
                    )
                    .where(MediaTag.tag_id.in_(tag_ids))
                    .group_by(MediaTag.tag_id)
                )
            ).all()
        }

        tags = (
            await self.db.execute(select(Tag).where(Tag.id.in_(tag_ids)))
        ).scalars().all()
        for tag in tags:
            tag.media_count = counts.get(tag.id, 0)
            if tag.media_count <= 0:
                await self.db.delete(tag)


def _aggregate_accessible_tag_rows(rows) -> list[TagListRow]:
    grouped: dict[str, list] = {}
    for row in rows:
        grouped.setdefault(row.name, []).append(row)

    aggregated: list[TagListRow] = []
    for name, items in grouped.items():
        representative = min(items, key=lambda item: item.id)
        category = _aggregate_category(items)
        media_count = sum(int(item.media_count) for item in items)
        aggregated.append(
            TagListRow(
                id=representative.id,
                name=name,
                category=category,
                media_count=media_count,
            )
        )
    return aggregated


def _aggregate_category(rows) -> int:
    non_general_counts: dict[int, int] = {}
    for row in rows:
        if row.category == 0:
            continue
        non_general_counts[row.category] = non_general_counts.get(row.category, 0) + int(row.media_count)

    if not non_general_counts:
        return 0

    return sorted(non_general_counts.items(), key=lambda item: (-item[1], item[0]))[0][0]
