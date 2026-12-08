from __future__ import annotations
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import pytest
from backend.app.errors.error import AppError
from backend.app.models.library_classification import LibraryClassificationFeedbackAction
from backend.app.services.admin import AdminService
from backend.tests.services.conftest import RowResult

@pytest.mark.asyncio
async def test_get_admin_stats_returns_repo_counts(fake_db):
    service = AdminService(fake_db)
    with patch('backend.app.services.admin.MediaRepository') as media_repo_cls:
        media_repo = media_repo_cls.return_value
        media_repo.count_active = AsyncMock(return_value=7)
        media_repo.sum_file_size = AsyncMock(return_value=99)
        media_repo.count_by_tagging_status = AsyncMock(side_effect=[2, 1])
        media_repo.count_trashed = AsyncMock(return_value=4)
        stats = await service.get_admin_stats()
    assert stats.total_media == 7
    assert stats.total_storage_bytes == 99
    assert stats.pending_tagging == 2
    assert stats.failed_tagging == 1
    assert stats.trashed_media == 4

@pytest.mark.asyncio
async def test_retag_all_media_marks_pending_and_queues(fake_db, user):
    service = AdminService(fake_db)
    media1 = SimpleNamespace(id=uuid.uuid4(), tagging_status='done', version=1)
    media2 = SimpleNamespace(id=uuid.uuid4(), tagging_status='failed', version=1)
    with (
        patch('backend.app.services.admin.MediaRepository') as media_repo_cls,
        patch('backend.app.services.admin.enqueue_job', AsyncMock()) as enqueue_mock,
        patch('backend.app.services.admin.publish_event', AsyncMock()) as publish_mock,
    ):
        media_repo_cls.return_value.get_active_media = AsyncMock(return_value=[media1, media2])
        count = await service.retag_all_media()
    assert count == 2
    assert media1.tagging_status == 'pending'
    assert media2.tagging_status == 'pending'
    assert enqueue_mock.await_count == 2
    assert publish_mock.await_count == 2

@pytest.mark.asyncio
async def test_get_library_classification_metrics_summarizes_feedback(fake_db, user):
    service = AdminService(fake_db)
    fake_db.execute = AsyncMock(return_value=RowResult([('prototype', LibraryClassificationFeedbackAction.accepted, 8), ('prototype', LibraryClassificationFeedbackAction.rejected, 2), ('exact_phash', LibraryClassificationFeedbackAction.auto_applied, 3)]))
    metrics = await service.get_library_classification_metrics(model_version='clip_onnx_v1')
    assert metrics.model_version == 'clip_onnx_v1'
    assert metrics.reviewed == 10
    assert metrics.accepted == 8
    assert metrics.rejected == 2
    assert metrics.auto_applied == 3
    assert metrics.acceptance_rate == 0.8
    assert metrics.rejection_rate == 0.2
    assert metrics.by_source[0].source == 'prototype'
    assert metrics.by_source[0].acceptance_rate == 0.8
