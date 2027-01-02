"""Look-alike media: duplicate/variant groups from perceptual hashes, and stacks.

Groups are built on request from ``media.phash`` (cheap: one indexed column
for the whole library, then multi-index hashing in Python). A group is a
connected set of media whose pHashes are within ``max_distance`` bits of each
other, minus pairs the owner marked as "not duplicates".

A stack keeps a variant set together: stacked media point at the cover
(``media.stack_id``) and are hidden from browsing while the cover is active.
"""

from __future__ import annotations

import logging
import uuid
from itertools import combinations

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.errors.error import AppError
from backend.app.errors.media import lookalike_invalid, media_not_found, stack_invalid
from backend.app.models.albums import AlbumMedia
from backend.app.models.auth import User
from backend.app.models.lookalikes import MediaLookalikeIgnore
from backend.app.models.media import Media
from backend.app.models.media_interactions import UserFavorite
from backend.app.models.relations import MediaExternalRef
from backend.app.repositories import media_filters
from backend.app.repositories.media_interactions import UserFavoriteRepository
from backend.app.schemas import (
    LookalikeGroup,
    LookalikeGroupPage,
    LookalikeKeepResult,
    NsfwFilter,
    SensitiveFilter,
    StackRead,
)
from backend.app.services.media.lifecycle import MediaLifecycleService
from backend.app.services.media.query import MediaQueryService
from backend.app.utils.fingerprint import close_phash_pairs
from backend.app.utils.media_projections import enrich_media

logger = logging.getLogger(__name__)

DEFAULT_MAX_DISTANCE = 4
MAX_DISTANCE_LIMIT = 10
IGNORE_INSERT_CHUNK = 5000


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[uuid.UUID, uuid.UUID] = {}

    def find(self, item: uuid.UUID) -> uuid.UUID:
        parent = self.parent.setdefault(item, item)
        while parent != item:
            grand = self.parent.setdefault(parent, parent)
            self.parent[item] = grand
            item, parent = parent, grand
        return item

    def union(self, left: uuid.UUID, right: uuid.UUID) -> None:
        a, b = self.find(left), self.find(right)
        if a != b:
            self.parent[max(a, b)] = min(a, b)


def _pair(a: uuid.UUID, b: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    return (a, b) if a < b else (b, a)


def _pixels(media: Media) -> int:
    return int(media.width or 0) * int(media.height or 0)


def pick_best(rows: list[Media], favorites: set[uuid.UUID], sourced: set[uuid.UUID]) -> Media:
    """The copy worth keeping: favorited, then biggest picture, then biggest file,
    then one with a known source, then the oldest upload."""
    return sorted(
        rows,
        key=lambda m: (
            m.id not in favorites,
            -_pixels(m),
            -int(m.file_size or 0),
            m.id not in sourced,
            m.uploaded_at,
            m.id,
        ),
    )[0]


class LookalikeService:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._query = MediaQueryService(db)

    # ------------------------------------------------------------------ groups

    def _candidate_stmt(self, user: User):
        stmt = select(Media.id, Media.phash).where(
            Media.deleted_at.is_(None),
            Media.phash.is_not(None),
        )
        stmt = media_filters.apply_stack_filter(stmt)
        stmt = media_filters.apply_nsfw_list_filter(stmt, user, NsfwFilter.DEFAULT)
        return media_filters.apply_sensitive_list_filter(
            stmt, user, SensitiveFilter.DEFAULT
        )

    async def _ignored_pairs(self) -> set[tuple[uuid.UUID, uuid.UUID]]:
        rows = (
            await self._db.execute(
                select(MediaLookalikeIgnore.media_a_id, MediaLookalikeIgnore.media_b_id)
            )
        ).all()
        return {(a, b) for a, b in rows}

    async def compute_groups(
        self, user: User, max_distance: int = DEFAULT_MAX_DISTANCE
    ) -> list[tuple[list[uuid.UUID], int]]:
        """All look-alike groups as (member ids, largest linking distance)."""
        max_distance = max(0, min(int(max_distance), MAX_DISTANCE_LIMIT))
        rows = (await self._db.execute(self._candidate_stmt(user))).all()
        ignored = await self._ignored_pairs()
        uf = _UnionFind()
        group_distance: dict[uuid.UUID, int] = {}
        edges: list[tuple[uuid.UUID, uuid.UUID, int]] = []
        for left, right, distance in close_phash_pairs(
            ((row.id, row.phash) for row in rows), max_distance
        ):
            if _pair(left, right) in ignored:
                continue
            uf.union(left, right)
            edges.append((left, right, distance))
        members: dict[uuid.UUID, list[uuid.UUID]] = {}
        for item in uf.parent:
            members.setdefault(uf.find(item), []).append(item)
        for left, _, distance in edges:
            root = uf.find(left)
            group_distance[root] = max(group_distance.get(root, 0), distance)
        groups = [
            (sorted(ids), group_distance.get(root, 0))
            for root, ids in members.items()
            if len(ids) > 1
        ]
        groups.sort(key=lambda g: (-len(g[0]), g[0][0]))
        return groups

    async def list_groups(
        self,
        user: User,
        *,
        offset: int = 0,
        limit: int = 20,
        max_distance: int = DEFAULT_MAX_DISTANCE,
    ) -> LookalikeGroupPage:
        groups = await self.compute_groups(user, max_distance)
        page = groups[offset : offset + limit]
        page_ids = [media_id for ids, _ in page for media_id in ids]
        rows_by_id: dict[uuid.UUID, Media] = {}
        favorites: set[uuid.UUID] = set()
        sourced: set[uuid.UUID] = set()
        stack_counts: dict[uuid.UUID, int] = {}
        if page_ids:
            rows = await self._query.get_media_by_ids(page_ids)
            rows_by_id = {row.id: row for row in rows}
            favorites = await UserFavoriteRepository(self._db).get_favorited_ids(page_ids)
            sourced = set(
                (
                    await self._db.execute(
                        select(MediaExternalRef.media_id)
                        .where(MediaExternalRef.media_id.in_(page_ids))
                        .distinct()
                    )
                )
                .scalars()
                .all()
            )
            stack_counts = await self._query.get_stack_counts(page_ids)
        result: list[LookalikeGroup] = []
        for ids, distance in page:
            rows = [rows_by_id[i] for i in ids if i in rows_by_id]
            if len(rows) < 2:
                continue
            best = pick_best(rows, favorites, sourced)
            rows.sort(key=lambda m: (m.id != best.id, -_pixels(m), -int(m.file_size or 0)))
            result.append(
                LookalikeGroup(
                    key=str(ids[0]),
                    items=enrich_media(rows, favorites, {}, stack_counts),
                    suggested_keep_id=best.id,
                    same_dimensions=len({(m.width, m.height) for m in rows}) == 1,
                    max_distance=distance,
                )
            )
        pending = (
            await self._db.execute(
                select(func.count(Media.id)).where(
                    Media.deleted_at.is_(None), Media.phash.is_(None)
                )
            )
        ).scalar_one()
        return LookalikeGroupPage(
            total_groups=len(groups),
            total_items=sum(len(ids) for ids, _ in groups),
            pending_fingerprints=int(pending or 0),
            offset=offset,
            limit=limit,
            groups=result,
        )

    # ----------------------------------------------------------------- actions

    async def _active_rows(self, media_ids: list[uuid.UUID]) -> list[Media]:
        rows = await self._query.get_media_by_ids(list(dict.fromkeys(media_ids)))
        return [row for row in rows if row.deleted_at is None]

    async def keep(
        self, user: User, keep_ids: list[uuid.UUID], trash_ids: list[uuid.UUID]
    ) -> LookalikeKeepResult:
        """Trash ``trash_ids`` after moving their albums, favorite and sources
        onto the first kept media, so nothing but the file itself is lost."""
        kept_rows = await self._active_rows(keep_ids)
        if not kept_rows:
            raise AppError(
                status_code=404, code=media_not_found, detail="Nothing to keep was found"
            )
        kept_by_id = {row.id: row for row in kept_rows}
        target = kept_by_id.get(keep_ids[0]) or kept_rows[0]
        trash_rows = [
            row for row in await self._active_rows(trash_ids) if row.id not in kept_by_id
        ]
        if not trash_rows:
            raise AppError(
                status_code=422,
                code=lookalike_invalid,
                detail="No active media to trash",
            )
        trash_set = {row.id for row in trash_rows}

        # Albums: add the target wherever a trashed copy was.
        album_rows = (
            await self._db.execute(
                select(AlbumMedia.album_id, AlbumMedia.position).where(
                    AlbumMedia.media_id.in_(trash_set)
                )
            )
        ).all()
        target_albums = set(
            (
                await self._db.execute(
                    select(AlbumMedia.album_id).where(AlbumMedia.media_id == target.id)
                )
            )
            .scalars()
            .all()
        )
        albums_merged = 0
        for album_id, position in album_rows:
            if album_id in target_albums:
                continue
            self._db.add(AlbumMedia(album_id=album_id, media_id=target.id, position=position))
            target_albums.add(album_id)
            albums_merged += 1

        # Sources (e.g. the X post a copy came from).
        target_refs = {
            (ref.provider, ref.external_id)
            for ref in (
                await self._db.execute(
                    select(MediaExternalRef).where(MediaExternalRef.media_id == target.id)
                )
            )
            .scalars()
            .all()
        }
        sources_merged = 0
        for ref in (
            await self._db.execute(
                select(MediaExternalRef).where(MediaExternalRef.media_id.in_(trash_set))
            )
        ).scalars():
            key = (ref.provider, ref.external_id)
            if key in target_refs:
                continue
            self._db.add(
                MediaExternalRef(
                    media_id=target.id,
                    provider=ref.provider,
                    external_id=ref.external_id,
                    url=ref.url,
                )
            )
            target_refs.add(key)
            sources_merged += 1

        # Favorite.
        favorite_repo = UserFavoriteRepository(self._db)
        favorite_merged = False
        trashed_favorites = await favorite_repo.get_favorited_ids(list(trash_set))
        if trashed_favorites and not await favorite_repo.get_favorited_ids([target.id]):
            self._db.add(UserFavorite(media_id=target.id))
            favorite_merged = True

        # Stacks: variants stacked under a trashed copy move to the target.
        await self._db.execute(
            update(Media)
            .where(Media.stack_id.in_(trash_set), Media.id != target.id)
            .values(stack_id=target.id)
            .execution_options(synchronize_session="fetch")
        )
        if target.stack_id in trash_set:
            target.stack_id = None
        for row in trash_rows:
            row.stack_id = None
        await self._db.flush()

        result = await MediaLifecycleService(self._db, self._query).bulk_delete_media(
            [row.id for row in trash_rows], user
        )
        logger.info(
            "Resolved look-alikes kept=%s trashed=%s albums=%s sources=%s favorite=%s",
            target.id,
            result.processed,
            albums_merged,
            sources_merged,
            favorite_merged,
        )
        return LookalikeKeepResult(
            kept_id=target.id,
            trashed=result.processed,
            albums_merged=albums_merged,
            sources_merged=sources_merged,
            favorite_merged=favorite_merged,
        )

    async def ignore(self, media_ids: list[uuid.UUID]) -> int:
        ids = sorted(set(media_ids))
        if len(ids) < 2:
            raise AppError(
                status_code=422,
                code=lookalike_invalid,
                detail="Give at least two different media",
            )
        existing = {row.id for row in await self._query.get_media_by_ids(ids)}
        ids = [media_id for media_id in ids if media_id in existing]
        pairs = [
            {"media_a_id": a, "media_b_id": b} for a, b in combinations(ids, 2)
        ]
        # A group of a few hundred has more pairs than one statement can bind.
        for start in range(0, len(pairs), IGNORE_INSERT_CHUNK):
            await self._db.execute(
                pg_insert(MediaLookalikeIgnore)
                .values(pairs[start : start + IGNORE_INSERT_CHUNK])
                .on_conflict_do_nothing()
            )
        await self._db.commit()
        return len(pairs)

    # ------------------------------------------------------------------ stacks

    async def create_stack(
        self, user: User, cover_id: uuid.UUID, media_ids: list[uuid.UUID]
    ) -> StackRead:
        cover = await self._db.get(Media, cover_id)
        if cover is None or cover.deleted_at is not None:
            raise AppError(status_code=404, code=media_not_found, detail="Cover not found")
        member_ids = [media_id for media_id in dict.fromkeys(media_ids) if media_id != cover_id]
        rows = await self._active_rows(member_ids)
        if not rows:
            raise AppError(
                status_code=422, code=stack_invalid, detail="No active media to stack"
            )
        row_ids = {row.id for row in rows}
        # The cover leaves any stack it was in; stacks that were under members
        # (or under the old cover) all merge into the new one.
        old_cover_id = cover.stack_id
        cover.stack_id = None
        regroup = row_ids | ({old_cover_id} if old_cover_id else set())
        await self._db.execute(
            update(Media)
            .where(
                or_(Media.id.in_(regroup), Media.stack_id.in_(regroup)),
                Media.id != cover.id,
            )
            .values(stack_id=cover.id)
            .execution_options(synchronize_session="fetch")
        )
        await self._db.commit()
        logger.info("Stacked media cover=%s members=%s", cover.id, len(row_ids))
        return await self.get_stack(user, cover.id)

    async def get_stack(self, user: User, media_id: uuid.UUID) -> StackRead:
        media = await self._query.get_visible_media(media_id, user)
        cover_id = media.stack_id or media.id
        cover = media if cover_id == media.id else await self._db.get(Media, cover_id)
        if cover is None:
            cover, cover_id = media, media.id
        members = list(
            (
                await self._db.execute(
                    select(Media)
                    .where(Media.stack_id == cover_id, Media.deleted_at.is_(None))
                    .order_by(Media.uploaded_at.asc(), Media.id.asc())
                )
            )
            .scalars()
            .all()
        )
        # A cover in the trash no longer fronts the stack; only show it when asked for.
        rows = [cover, *members] if cover.deleted_at is None or cover is media else members
        ids = [row.id for row in rows]
        favorites = await UserFavoriteRepository(self._db).get_favorited_ids(ids)
        stack_counts = await self._query.get_stack_counts([cover_id])
        return StackRead(
            cover_id=cover_id, items=enrich_media(rows, favorites, {}, stack_counts)
        )

    async def unstack(self, user: User, media_id: uuid.UUID) -> int:
        """Dissolve the stack ``media_id`` covers, or take it out of its stack."""
        media = await self._query.get_visible_media(media_id, user)
        if media.stack_id is not None:
            media.stack_id = None
            await self._db.commit()
            return 1
        result = await self._db.execute(
            update(Media)
            .where(Media.stack_id == media.id)
            .values(stack_id=None)
            .execution_options(synchronize_session="fetch")
        )
        await self._db.commit()
        return int(result.rowcount or 0)
