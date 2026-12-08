from __future__ import annotations
import pytest
from backend.app.models.notifications import Notification, NotificationType
from backend.app.repositories.notifications import NotificationRepository


@pytest.mark.asyncio
async def test_notification_repository_queries(db_session):
    n1 = Notification(type=NotificationType.batch_done, title="done", body="ok", is_read=False)
    n2 = Notification(type=NotificationType.welcome, title="hi", body="ok", is_read=True)
    db_session.add_all([n1, n2])
    await db_session.flush()

    repo = NotificationRepository(db_session)
    assert (await repo.get_by_id(n1.id)).id == n1.id
    assert await repo.count_for_user(is_read=False) == 1
    unread = await repo.get_unread_for_user()
    assert [n.id for n in unread] == [n1.id]
