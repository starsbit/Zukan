import uuid
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.models.notifications import Notification


class NotificationRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_id(self, notification_id: uuid.UUID) -> Notification | None:
        return (
            await self.db.execute(
                select(Notification).where(Notification.id == notification_id)
            )
        ).scalar_one_or_none()

    async def get_by_id_for_user(
        self, notification_id: uuid.UUID
    ) -> Notification | None:
        return (
            await self.db.execute(
                select(Notification).where(Notification.id == notification_id)
            )
        ).scalar_one_or_none()

    async def list_for_user(
        self, *, is_read: bool | None = None, offset: int, limit: int
    ) -> list[Notification]:
        stmt = select(Notification).where()
        if is_read is not None:
            stmt = stmt.where(Notification.is_read == is_read)
        return (
            (
                await self.db.execute(
                    stmt.order_by(Notification.created_at.desc())
                    .offset(offset)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )

    async def count_for_user(self, *, is_read: bool | None = None) -> int:
        stmt = select(func.count()).select_from(Notification).where()
        if is_read is not None:
            stmt = stmt.where(Notification.is_read == is_read)
        return (await self.db.execute(stmt)).scalar_one()

    async def get_unread_for_user(self) -> list[Notification]:
        return (
            (
                await self.db.execute(
                    select(Notification).where(Notification.is_read == False)
                )
            )
            .scalars()
            .all()
        )
