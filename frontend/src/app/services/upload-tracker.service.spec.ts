import { signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Subject, filter, map, of } from 'rxjs';
import { describe, afterEach, expect, it, vi } from 'vitest';
import { ServerEvent, ServerEventType } from '../models/events';
import { MediaType, ProcessingStatus, TaggingStatus } from '../models/media';
import { BatchItemStatus, BatchStatus, BatchType, ProcessingStep } from '../models/processing';
import { GalleryStore } from './gallery.store';
import { MediaService } from './media.service';
import { ServerEventsService } from './server-events.service';
import { BatchesClientService } from './web/batches-client.service';
import { UploadTrackerService } from './upload-tracker.service';

const emptyReviewPage = { total: 0, items: [], recommendation_groups: [] };

function createMockServerEvents(initialConnected = false) {
  const connected = signal(initialConnected);
  const events$ = new Subject<ServerEvent>();
  const reconnected$ = new Subject<void>();
  return {
    connected,
    events$,
    reconnected$,
    on: <T>(type: ServerEventType) =>
      events$.pipe(
        filter((event) => event.type === type),
        map((event) => event.data as unknown as T),
      ),
  };
}

describe('UploadTrackerService', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('aggregates duplicate and upload-error counts from upload responses', async () => {
    const get = vi.fn().mockReturnValue(
      of({
        id: 'b1',
        user_id: 'u1',
        type: BatchType.UPLOAD,
        status: BatchStatus.DONE,
        total_items: 1,
        queued_items: 0,
        processing_items: 0,
        done_items: 1,
        failed_items: 0,
        uploaded_at: '2026-03-29T10:00:00Z',
        started_at: '2026-03-29T10:00:01Z',
        finished_at: '2026-03-29T10:00:10Z',
        last_heartbeat_at: '2026-03-29T10:00:10Z',
        app_version: null,
        worker_version: null,
        error_summary: null,
      }),
    );
    const listItems = vi.fn().mockReturnValue(
      of({
        total: 1,
        next_cursor: null,
        has_more: false,
        page_size: 200,
        items: [
          {
            id: 'i1',
            batch_id: 'b1',
            media_id: 'm1',
            source_filename: 'done.jpg',
            status: BatchItemStatus.DONE,
            step: ProcessingStep.THUMBNAIL,
            progress_percent: 100,
            error: null,
            updated_at: '2026-03-29T10:00:10Z',
          },
        ],
      }),
    );

    await TestBed.configureTestingModule({
      providers: [
        UploadTrackerService,
        { provide: ServerEventsService, useValue: createMockServerEvents() },
        {
          provide: BatchesClientService,
          useValue: { get, listItems, listReviewItems: vi.fn(() => of(emptyReviewPage)) },
        },
        {
          provide: GalleryStore,
          useValue: {
            addAcceptedUploads: vi.fn(),
            addPendingUploads: vi.fn(),
            removePendingUploads: vi.fn(),
            patchItem: vi.fn(),
            resolveOptimisticMediaId: vi.fn(),
            clearOptimisticItems: vi.fn(),
          },
        },
        { provide: MediaService, useValue: { get: vi.fn(() => of()) } },
      ],
    }).compileComponents();

    const service = TestBed.inject(UploadTrackerService);
    const requestId = service.registerPendingBatch([
      new File(['a'], 'done.jpg'),
      new File(['b'], 'dup.jpg'),
      new File(['c'], 'bad.jpg'),
    ]);
    service.markBatchUploading(requestId);
    service.registerBatchStarted(
      requestId,
      {
        batch_id: 'b1',
        batch_url: '/api/v1/me/import-batches/b1',
        batch_items_url: '/api/v1/me/import-batches/b1/items',
        poll_after_seconds: 2,
        webhooks_supported: false,
        accepted: 1,
        duplicates: 1,
        errors: 1,
        results: [
          {
            id: 'm1',
            batch_item_id: 'i1',
            original_filename: 'done.jpg',
            status: 'accepted',
            message: null,
          },
          {
            id: 'm2',
            batch_item_id: 'i2',
            original_filename: 'dup.jpg',
            status: 'duplicate',
            message: 'Already exists',
          },
          {
            id: null,
            batch_item_id: null,
            original_filename: 'bad.jpg',
            status: 'error',
            message: 'Rejected by server',
          },
        ],
      },
      [new File(['a'], 'done.jpg')],
    );

    await Promise.resolve();

    expect(service.summary().itemCounts.done).toBe(1);
    expect(service.summary().itemCounts.duplicate).toBe(1);
    expect(service.summary().itemCounts.upload_error).toBe(1);
    expect(service.itemsByFilter().duplicate[0]?.filename).toBe('dup.jpg');
    expect(service.itemsByFilter().upload_error[0]?.filename).toBe('bad.jpg');
  });

  it('tracks review-needed items for completed batches', async () => {
    const get = vi.fn().mockReturnValue(
      of({
        id: 'b1',
        user_id: 'u1',
        type: BatchType.UPLOAD,
        status: BatchStatus.DONE,
        total_items: 1,
        queued_items: 0,
        processing_items: 0,
        done_items: 1,
        failed_items: 0,
        uploaded_at: '2026-03-29T10:00:00Z',
        started_at: '2026-03-29T10:00:01Z',
        finished_at: '2026-03-29T10:00:10Z',
        last_heartbeat_at: '2026-03-29T10:00:10Z',
        app_version: null,
        worker_version: null,
        error_summary: null,
      }),
    );
    const listItems = vi.fn().mockReturnValue(
      of({
        total: 1,
        next_cursor: null,
        has_more: false,
        page_size: 200,
        items: [
          {
            id: 'i1',
            batch_id: 'b1',
            media_id: 'm1',
            source_filename: 'done.jpg',
            status: BatchItemStatus.DONE,
            step: ProcessingStep.TAG,
            progress_percent: 100,
            error: null,
            updated_at: '2026-03-29T10:00:10Z',
          },
        ],
      }),
    );
    const listReviewItems = vi.fn().mockReturnValue(
      of({
        total: 1,
        recommendation_groups: [],
        items: [
          {
            batch_item_id: 'i1',
            source_filename: 'done.jpg',
            missing_character: true,
            missing_series: true,
            entities: [],
            media: {
              id: 'm1',
              filename: 'done.jpg',
              original_filename: 'done.jpg',
              media_type: MediaType.IMAGE,
              metadata: {
                file_size: 1,
                width: 10,
                height: 10,
                duration_seconds: null,
                frame_count: null,
                mime_type: 'image/jpeg',
                captured_at: '2026-03-29T10:00:10Z',
              },
              version: 1,
              uploaded_at: '2026-03-29T10:00:10Z',
              deleted_at: null,
              tags: [],
              ocr_text_override: null,
              is_nsfw: false,
              tagging_status: TaggingStatus.DONE,
              tagging_error: null,
              thumbnail_status: ProcessingStatus.DONE,
              poster_status: ProcessingStatus.NOT_APPLICABLE,
              ocr_text: null,
              is_favorited: false,
            },
          },
        ],
      }),
    );

    await TestBed.configureTestingModule({
      providers: [
        UploadTrackerService,
        { provide: ServerEventsService, useValue: createMockServerEvents() },
        { provide: BatchesClientService, useValue: { get, listItems, listReviewItems } },
        {
          provide: GalleryStore,
          useValue: {
            addAcceptedUploads: vi.fn(),
            addPendingUploads: vi.fn(),
            removePendingUploads: vi.fn(),
            patchItem: vi.fn(),
            resolveOptimisticMediaId: vi.fn(),
            clearOptimisticItems: vi.fn(),
          },
        },
        { provide: MediaService, useValue: { get: vi.fn(() => of()) } },
      ],
    }).compileComponents();

    const service = TestBed.inject(UploadTrackerService);
    const requestId = service.registerPendingBatch([new File(['a'], 'done.jpg')]);
    service.markBatchUploading(requestId);
    service.registerBatchStarted(
      requestId,
      {
        batch_id: 'b1',
        batch_url: '/api/v1/me/import-batches/b1',
        batch_items_url: '/api/v1/me/import-batches/b1/items',
        poll_after_seconds: 2,
        webhooks_supported: false,
        accepted: 1,
        duplicates: 0,
        errors: 0,
        results: [
          {
            id: 'm1',
            batch_item_id: 'i1',
            original_filename: 'done.jpg',
            status: 'accepted',
            message: null,
          },
        ],
      },
      [new File(['a'], 'done.jpg')],
    );

    await Promise.resolve();

    expect(service.summary().reviewItems).toBe(1);
    expect(service.summary().reviewBatchCount).toBe(1);
    expect(service.summary().latestReviewBatchId).toBe('b1');
    expect(service.getBatchReview('b1')?.reviewItems).toHaveLength(1);
    expect(listReviewItems).toHaveBeenCalledWith('b1', { include_recommendations: false });

    service.applyReviewEntityUpdate('b1', {
      mediaIds: ['m1'],
      characterNames: ['Saber'],
      seriesNames: [],
    });

    expect(service.summary().reviewItems).toBe(1);
    expect(service.getBatchReview('b1')?.reviewItems[0]?.missing_character).toBe(false);
    expect(service.getBatchReview('b1')?.reviewItems[0]?.missing_series).toBe(true);

    service.applyReviewEntityUpdate('b1', {
      mediaIds: ['m1'],
      characterNames: [],
      seriesNames: ['Fate/stay night'],
    });

    expect(service.summary().reviewItems).toBe(0);
    expect(service.getBatchReview('b1')?.reviewItems).toHaveLength(0);
  });

  it('polls active batches, merges paged items, and stops after terminal status', async () => {
    vi.useFakeTimers();

    const get = vi
      .fn()
      .mockReturnValueOnce(
        of({
          id: 'b1',
          user_id: 'u1',
          type: BatchType.UPLOAD,
          status: BatchStatus.RUNNING,
          total_items: 3,
          queued_items: 1,
          processing_items: 1,
          done_items: 1,
          failed_items: 0,
          uploaded_at: '2026-03-29T10:00:00Z',
          started_at: '2026-03-29T10:00:01Z',
          finished_at: null,
          last_heartbeat_at: '2026-03-29T10:00:03Z',
          app_version: null,
          worker_version: null,
          error_summary: null,
        }),
      )
      .mockReturnValueOnce(
        of({
          id: 'b1',
          user_id: 'u1',
          type: BatchType.UPLOAD,
          status: BatchStatus.DONE,
          total_items: 3,
          queued_items: 0,
          processing_items: 0,
          done_items: 3,
          failed_items: 0,
          uploaded_at: '2026-03-29T10:00:00Z',
          started_at: '2026-03-29T10:00:01Z',
          finished_at: '2026-03-29T10:00:05Z',
          last_heartbeat_at: '2026-03-29T10:00:05Z',
          app_version: null,
          worker_version: null,
          error_summary: null,
        }),
      );
    const listItems = vi
      .fn()
      .mockReturnValueOnce(
        of({
          total: 3,
          next_cursor: 'cursor-2',
          has_more: true,
          page_size: 200,
          items: [
            {
              id: 'i1',
              batch_id: 'b1',
              media_id: 'm1',
              source_filename: 'one.jpg',
              status: BatchItemStatus.DONE,
              step: ProcessingStep.THUMBNAIL,
              progress_percent: 100,
              error: null,
              updated_at: '2026-03-29T10:00:02Z',
            },
          ],
        }),
      )
      .mockReturnValueOnce(
        of({
          total: 3,
          next_cursor: null,
          has_more: false,
          page_size: 200,
          items: [
            {
              id: 'i2',
              batch_id: 'b1',
              media_id: 'm2',
              source_filename: 'two.jpg',
              status: BatchItemStatus.PROCESSING,
              step: ProcessingStep.TAG,
              progress_percent: 55,
              error: null,
              updated_at: '2026-03-29T10:00:03Z',
            },
            {
              id: 'i3',
              batch_id: 'b1',
              media_id: 'm3',
              source_filename: 'three.jpg',
              status: BatchItemStatus.PENDING,
              step: null,
              progress_percent: null,
              error: null,
              updated_at: '2026-03-29T10:00:03Z',
            },
          ],
        }),
      )
      .mockReturnValueOnce(
        of({
          total: 3,
          next_cursor: null,
          has_more: false,
          page_size: 200,
          items: [
            {
              id: 'i1',
              batch_id: 'b1',
              media_id: 'm1',
              source_filename: 'one.jpg',
              status: BatchItemStatus.DONE,
              step: ProcessingStep.THUMBNAIL,
              progress_percent: 100,
              error: null,
              updated_at: '2026-03-29T10:00:05Z',
            },
            {
              id: 'i2',
              batch_id: 'b1',
              media_id: 'm2',
              source_filename: 'two.jpg',
              status: BatchItemStatus.DONE,
              step: ProcessingStep.TAG,
              progress_percent: 100,
              error: null,
              updated_at: '2026-03-29T10:00:05Z',
            },
            {
              id: 'i3',
              batch_id: 'b1',
              media_id: 'm3',
              source_filename: 'three.jpg',
              status: BatchItemStatus.DONE,
              step: ProcessingStep.INGEST,
              progress_percent: 100,
              error: null,
              updated_at: '2026-03-29T10:00:05Z',
            },
          ],
        }),
      );

    await TestBed.configureTestingModule({
      providers: [
        UploadTrackerService,
        { provide: ServerEventsService, useValue: createMockServerEvents() },
        {
          provide: BatchesClientService,
          useValue: { get, listItems, listReviewItems: vi.fn(() => of(emptyReviewPage)) },
        },
        {
          provide: GalleryStore,
          useValue: {
            addAcceptedUploads: vi.fn(),
            addPendingUploads: vi.fn(),
            removePendingUploads: vi.fn(),
            patchItem: vi.fn(),
            resolveOptimisticMediaId: vi.fn(),
            clearOptimisticItems: vi.fn(),
          },
        },
        { provide: MediaService, useValue: { get: vi.fn(() => of()) } },
      ],
    }).compileComponents();

    const service = TestBed.inject(UploadTrackerService);
    const requestId = service.registerPendingBatch([new File(['a'], 'one.jpg')]);
    service.markBatchUploading(requestId);
    service.registerBatchStarted(
      requestId,
      {
        batch_id: 'b1',
        batch_url: '/api/v1/me/import-batches/b1',
        batch_items_url: '/api/v1/me/import-batches/b1/items',
        poll_after_seconds: 1,
        webhooks_supported: false,
        accepted: 1,
        duplicates: 0,
        errors: 0,
        results: [],
      },
      [new File(['a'], 'one.jpg')],
    );

    await Promise.resolve();
    expect(get).toHaveBeenCalledTimes(1);
    expect(listItems).toHaveBeenCalledTimes(2);
    expect(service.summary().itemCounts.pending).toBe(1);
    expect(service.summary().itemCounts.processing).toBe(1);
    expect(service.itemsByFilter().processing).toHaveLength(1);

    await vi.advanceTimersByTimeAsync(15_000);
    expect(get).toHaveBeenCalledTimes(2);
    expect(listItems).toHaveBeenCalledTimes(3);
    expect(service.summary().itemCounts.done).toBe(3);
    expect(service.hasActiveWork()).toBe(false);

    await vi.advanceTimersByTimeAsync(15_000);
    expect(get).toHaveBeenCalledTimes(2);
  });

  it('surfaces failed upload requests separately from processing failures', async () => {
    await TestBed.configureTestingModule({
      providers: [
        UploadTrackerService,
        { provide: ServerEventsService, useValue: createMockServerEvents() },
        {
          provide: BatchesClientService,
          useValue: {
            get: vi.fn(),
            listItems: vi.fn(),
            listReviewItems: vi.fn(() => of(emptyReviewPage)),
          },
        },
        {
          provide: GalleryStore,
          useValue: {
            addAcceptedUploads: vi.fn(),
            addPendingUploads: vi.fn(),
            removePendingUploads: vi.fn(),
            patchItem: vi.fn(),
            resolveOptimisticMediaId: vi.fn(),
            clearOptimisticItems: vi.fn(),
          },
        },
        { provide: MediaService, useValue: { get: vi.fn(() => of()) } },
      ],
    }).compileComponents();

    const service = TestBed.inject(UploadTrackerService);
    const requestId = service.registerPendingBatch([
      new File(['a'], 'one.jpg'),
      new File(['b'], 'two.jpg'),
    ]);
    service.markBatchUploading(requestId);
    service.registerBatchRequestFailed(
      requestId,
      [new File(['a'], 'one.jpg'), new File(['b'], 'two.jpg')],
      'Network error',
    );

    expect(service.summary().requestCounts.failed).toBe(1);
    expect(service.summary().itemCounts.upload_error).toBe(2);
    expect(service.itemsByFilter().upload_error.map((item) => item.filename)).toEqual([
      'one.jpg',
      'two.jpg',
    ]);
  });

  it('resolves completed media one after another and patches the gallery store', async () => {
    const galleryStore = {
      addAcceptedUploads: vi.fn(),
      addPendingUploads: vi.fn(),
      removePendingUploads: vi.fn(),
      patchItem: vi.fn(),
      resolveOptimisticMediaId: vi.fn(),
      clearOptimisticItems: vi.fn(),
    };
    const get = vi.fn().mockReturnValue(
      of({
        id: 'b1',
        user_id: 'u1',
        type: BatchType.UPLOAD,
        status: BatchStatus.DONE,
        total_items: 2,
        queued_items: 0,
        processing_items: 0,
        done_items: 2,
        failed_items: 0,
        uploaded_at: '2026-03-29T10:00:00Z',
        started_at: '2026-03-29T10:00:01Z',
        finished_at: '2026-03-29T10:00:05Z',
        last_heartbeat_at: '2026-03-29T10:00:05Z',
        app_version: null,
        worker_version: null,
        error_summary: null,
      }),
    );
    const listItems = vi.fn().mockReturnValue(
      of({
        total: 2,
        next_cursor: null,
        has_more: false,
        page_size: 200,
        items: [
          {
            id: 'i1',
            batch_id: 'b1',
            media_id: 'm1',
            source_filename: 'one.jpg',
            status: BatchItemStatus.DONE,
            step: ProcessingStep.THUMBNAIL,
            progress_percent: 100,
            error: null,
            updated_at: '2026-03-29T10:00:04Z',
          },
          {
            id: 'i2',
            batch_id: 'b1',
            media_id: 'm2',
            source_filename: 'two.jpg',
            status: BatchItemStatus.DONE,
            step: ProcessingStep.TAG,
            progress_percent: 100,
            error: null,
            updated_at: '2026-03-29T10:00:05Z',
          },
        ],
      }),
    );
    const mediaService = {
      get: vi.fn((id: string) =>
        of({
          id,
          filename: `${id}.jpg`,
          original_filename: `${id}.jpg`,
          media_type: MediaType.IMAGE,
          metadata: {
            file_size: 100,
            width: 10,
            height: 10,
            duration_seconds: null,
            frame_count: null,
            mime_type: 'image/jpeg',
            captured_at: '2026-03-29T10:00:00Z',
          },
          version: 1,
          uploaded_at: '2026-03-29T10:00:00Z',
          deleted_at: null,
          tags: ['tagged'],
          ocr_text_override: null,
          is_nsfw: false,
          tagging_status: TaggingStatus.DONE,
          tagging_error: null,
          thumbnail_status: ProcessingStatus.DONE,
          poster_status: ProcessingStatus.NOT_APPLICABLE,
          ocr_text: null,
          is_favorited: false,
          tag_details: [],
          external_refs: [],
          entities: [],
          related_posts: [],
        }),
      ),
    };

    await TestBed.configureTestingModule({
      providers: [
        UploadTrackerService,
        { provide: ServerEventsService, useValue: createMockServerEvents() },
        {
          provide: BatchesClientService,
          useValue: { get, listItems, listReviewItems: vi.fn(() => of(emptyReviewPage)) },
        },
        { provide: GalleryStore, useValue: galleryStore },
        { provide: MediaService, useValue: mediaService },
      ],
    }).compileComponents();

    const service = TestBed.inject(UploadTrackerService);
    const requestId = service.registerPendingBatch([
      new File(['a'], 'one.jpg'),
      new File(['b'], 'two.jpg'),
    ]);
    service.markBatchUploading(requestId);
    service.registerBatchStarted(
      requestId,
      {
        batch_id: 'b1',
        batch_url: '/api/v1/me/import-batches/b1',
        batch_items_url: '/api/v1/me/import-batches/b1/items',
        poll_after_seconds: 1,
        webhooks_supported: false,
        accepted: 2,
        duplicates: 0,
        errors: 0,
        results: [
          {
            id: 'm1',
            batch_item_id: 'i1',
            original_filename: 'one.jpg',
            status: 'accepted',
            message: null,
          },
          {
            id: 'm2',
            batch_item_id: 'i2',
            original_filename: 'two.jpg',
            status: 'accepted',
            message: null,
          },
        ],
      },
      [new File(['a'], 'one.jpg'), new File(['b'], 'two.jpg')],
    );

    expect(galleryStore.addAcceptedUploads).toHaveBeenCalledWith(expect.any(Array), 'b1', [
      'm1',
      'm2',
    ], 'request-1');
    expect(galleryStore.addPendingUploads).toHaveBeenCalledWith(expect.any(Array), 'request-1');
    expect(galleryStore.resolveOptimisticMediaId).toHaveBeenNthCalledWith(1, 'b1', 'one.jpg', 'm1');
    expect(galleryStore.resolveOptimisticMediaId).toHaveBeenNthCalledWith(2, 'b1', 'two.jpg', 'm2');
    expect(mediaService.get).toHaveBeenNthCalledWith(1, 'm1');
    expect(mediaService.get).toHaveBeenNthCalledWith(2, 'm2');
    expect(galleryStore.patchItem).toHaveBeenNthCalledWith(
      1,
      expect.objectContaining({ id: 'm1', tags: ['tagged'] }),
    );
    expect(galleryStore.patchItem).toHaveBeenNthCalledWith(
      2,
      expect.objectContaining({ id: 'm2', tags: ['tagged'] }),
    );
  });

  it('tracks retagged media in the island and polls until tagging completes', async () => {
    vi.useFakeTimers();

    const galleryStore = {
      addAcceptedUploads: vi.fn(),
      addPendingUploads: vi.fn(),
      removePendingUploads: vi.fn(),
      patchItem: vi.fn(),
      resolveOptimisticMediaId: vi.fn(),
      clearOptimisticItems: vi.fn(),
    };
    const mediaService = {
      get: vi
        .fn()
        .mockReturnValueOnce(
          of({
            id: 'm1',
            filename: 'one.jpg',
            original_filename: 'one.jpg',
            media_type: MediaType.IMAGE,
            metadata: {
              file_size: 100,
              width: 10,
              height: 10,
              duration_seconds: null,
              frame_count: null,
              mime_type: 'image/jpeg',
              captured_at: '2026-03-29T10:00:00Z',
            },
            version: 1,
            uploaded_at: '2026-03-29T10:00:00Z',
            deleted_at: null,
            tags: [],
            ocr_text_override: null,
            is_nsfw: false,
            tagging_status: TaggingStatus.PROCESSING,
            tagging_error: null,
            thumbnail_status: ProcessingStatus.DONE,
            poster_status: ProcessingStatus.NOT_APPLICABLE,
            ocr_text: null,
            is_favorited: false,
            tag_details: [],
            external_refs: [],
            entities: [],
            related_posts: [],
          }),
        )
        .mockReturnValueOnce(
          of({
            id: 'm1',
            filename: 'one.jpg',
            original_filename: 'one.jpg',
            media_type: MediaType.IMAGE,
            metadata: {
              file_size: 100,
              width: 10,
              height: 10,
              duration_seconds: null,
              frame_count: null,
              mime_type: 'image/jpeg',
              captured_at: '2026-03-29T10:00:00Z',
            },
            version: 1,
            uploaded_at: '2026-03-29T10:00:00Z',
            deleted_at: null,
            tags: [],
            ocr_text_override: null,
            is_nsfw: false,
            tagging_status: TaggingStatus.DONE,
            tagging_error: null,
            thumbnail_status: ProcessingStatus.DONE,
            poster_status: ProcessingStatus.NOT_APPLICABLE,
            ocr_text: null,
            is_favorited: false,
            tag_details: [],
            external_refs: [],
            entities: [],
            related_posts: [],
          }),
        ),
    };

    await TestBed.configureTestingModule({
      providers: [
        UploadTrackerService,
        { provide: ServerEventsService, useValue: createMockServerEvents() },
        {
          provide: BatchesClientService,
          useValue: {
            get: vi.fn(),
            listItems: vi.fn(),
            listReviewItems: vi.fn(() => of(emptyReviewPage)),
          },
        },
        { provide: GalleryStore, useValue: galleryStore },
        { provide: MediaService, useValue: mediaService },
      ],
    }).compileComponents();

    const service = TestBed.inject(UploadTrackerService);
    service.registerRetagging([
      {
        ...{
          id: 'm1',
          filename: 'one.jpg',
          original_filename: 'one.jpg',
          media_type: MediaType.IMAGE,
          metadata: {
            file_size: 100,
            width: 10,
            height: 10,
            duration_seconds: null,
            frame_count: null,
            mime_type: 'image/jpeg',
            captured_at: '2026-03-29T10:00:00Z',
          },
          version: 1,
          uploaded_at: '2026-03-29T10:00:00Z',
          deleted_at: null,
          tags: [],
          ocr_text_override: null,
          is_nsfw: false,
          tagging_status: TaggingStatus.DONE,
          tagging_error: null,
          thumbnail_status: ProcessingStatus.DONE,
          poster_status: ProcessingStatus.NOT_APPLICABLE,
          ocr_text: null,
          is_favorited: false,
        },
      },
    ]);

    expect(service.visible()).toBe(true);
    expect(service.summary().itemCounts.processing).toBe(1);

    await vi.advanceTimersByTimeAsync(15_000);
    expect(service.summary().itemCounts.done).toBe(1);
    expect(service.hasActiveWork()).toBe(false);
    expect(galleryStore.patchItem).toHaveBeenCalled();
  });

  it('reset clears tracked upload state and cancels pending polling', async () => {
    vi.useFakeTimers();

    const get = vi.fn().mockReturnValue(
      of({
        id: 'b1',
        user_id: 'u1',
        type: BatchType.UPLOAD,
        status: BatchStatus.RUNNING,
        total_items: 1,
        queued_items: 1,
        processing_items: 0,
        done_items: 0,
        failed_items: 0,
        uploaded_at: '2026-03-29T10:00:00Z',
        started_at: '2026-03-29T10:00:01Z',
        finished_at: null,
        last_heartbeat_at: '2026-03-29T10:00:03Z',
        app_version: null,
        worker_version: null,
        error_summary: null,
      }),
    );
    const listItems = vi.fn().mockReturnValue(
      of({
        total: 1,
        next_cursor: null,
        has_more: false,
        page_size: 200,
        items: [
          {
            id: 'i1',
            batch_id: 'b1',
            media_id: 'm1',
            source_filename: 'one.jpg',
            status: BatchItemStatus.PENDING,
            step: ProcessingStep.INGEST,
            progress_percent: 0,
            error: null,
            updated_at: '2026-03-29T10:00:03Z',
          },
        ],
      }),
    );

    const galleryStore = {
      addAcceptedUploads: vi.fn(),
      addPendingUploads: vi.fn(),
      removePendingUploads: vi.fn(),
      patchItem: vi.fn(),
      resolveOptimisticMediaId: vi.fn(),
      clearOptimisticItems: vi.fn(),
    };

    await TestBed.configureTestingModule({
      providers: [
        UploadTrackerService,
        { provide: ServerEventsService, useValue: createMockServerEvents() },
        {
          provide: BatchesClientService,
          useValue: { get, listItems, listReviewItems: vi.fn(() => of(emptyReviewPage)) },
        },
        { provide: GalleryStore, useValue: galleryStore },
        { provide: MediaService, useValue: { get: vi.fn(() => of()) } },
      ],
    }).compileComponents();

    const service = TestBed.inject(UploadTrackerService);
    const requestId = service.registerPendingBatch([new File(['a'], 'one.jpg')]);
    service.markBatchUploading(requestId);
    service.registerBatchStarted(
      requestId,
      {
        batch_id: 'b1',
        batch_url: '/api/v1/me/import-batches/b1',
        batch_items_url: '/api/v1/me/import-batches/b1/items',
        poll_after_seconds: 1,
        webhooks_supported: false,
        accepted: 1,
        duplicates: 0,
        errors: 0,
        results: [],
      },
      [new File(['a'], 'one.jpg')],
    );

    await Promise.resolve();
    expect(service.visible()).toBe(true);
    expect(service.summary().totalTrackedItems).toBe(1);

    service.reset();

    expect(service.visible()).toBe(false);
    expect(service.hasTrackedUploads()).toBe(false);
    expect(service.summary().totalTrackedItems).toBe(0);
    expect(galleryStore.clearOptimisticItems).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(15_000);
    expect(get).toHaveBeenCalledTimes(1);
  });

  it('reset clears optimistic gallery uploads so they do not leak across account switches', async () => {
    const galleryStore = {
      addAcceptedUploads: vi.fn(),
      addPendingUploads: vi.fn(),
      removePendingUploads: vi.fn(),
      patchItem: vi.fn(),
      resolveOptimisticMediaId: vi.fn(),
      clearOptimisticItems: vi.fn(),
    };

    await TestBed.configureTestingModule({
      providers: [
        UploadTrackerService,
        { provide: ServerEventsService, useValue: createMockServerEvents() },
        { provide: BatchesClientService, useValue: { get: vi.fn(), listItems: vi.fn(), listReviewItems: vi.fn(() => of(emptyReviewPage)) } },
        { provide: GalleryStore, useValue: galleryStore },
        { provide: MediaService, useValue: { get: vi.fn(() => of()) } },
      ],
    }).compileComponents();

    const service = TestBed.inject(UploadTrackerService);
    service.reset();

    expect(galleryStore.clearOptimisticItems).toHaveBeenCalledTimes(1);
  });

  it('refreshes batches on debounced batch.updated events and skips polling while SSE is connected', async () => {
    vi.useFakeTimers();

    const serverEvents = createMockServerEvents(true);
    const get = vi
      .fn()
      .mockReturnValueOnce(
        of({
          id: 'b1',
          user_id: 'u1',
          type: BatchType.UPLOAD,
          status: BatchStatus.RUNNING,
          total_items: 1,
          queued_items: 0,
          processing_items: 1,
          done_items: 0,
          failed_items: 0,
          uploaded_at: '2026-03-29T10:00:00Z',
          started_at: '2026-03-29T10:00:01Z',
          finished_at: null,
          last_heartbeat_at: '2026-03-29T10:00:02Z',
          app_version: null,
          worker_version: null,
          error_summary: null,
        }),
      )
      .mockReturnValueOnce(
        of({
          id: 'b1',
          user_id: 'u1',
          type: BatchType.UPLOAD,
          status: BatchStatus.DONE,
          total_items: 1,
          queued_items: 0,
          processing_items: 0,
          done_items: 1,
          failed_items: 0,
          uploaded_at: '2026-03-29T10:00:00Z',
          started_at: '2026-03-29T10:00:01Z',
          finished_at: '2026-03-29T10:00:05Z',
          last_heartbeat_at: '2026-03-29T10:00:05Z',
          app_version: null,
          worker_version: null,
          error_summary: null,
        }),
      );
    const listItems = vi.fn().mockReturnValue(
      of({
        total: 1,
        next_cursor: null,
        has_more: false,
        page_size: 200,
        items: [],
      }),
    );

    await TestBed.configureTestingModule({
      providers: [
        UploadTrackerService,
        { provide: ServerEventsService, useValue: serverEvents },
        {
          provide: BatchesClientService,
          useValue: { get, listItems, listReviewItems: vi.fn(() => of(emptyReviewPage)) },
        },
        {
          provide: GalleryStore,
          useValue: {
            addAcceptedUploads: vi.fn(),
            addPendingUploads: vi.fn(),
            removePendingUploads: vi.fn(),
            patchItem: vi.fn(),
            resolveOptimisticMediaId: vi.fn(),
            clearOptimisticItems: vi.fn(),
          },
        },
        { provide: MediaService, useValue: { get: vi.fn(() => of()) } },
      ],
    }).compileComponents();

    const service = TestBed.inject(UploadTrackerService);
    const requestId = service.registerPendingBatch([new File(['a'], 'one.jpg')]);
    service.markBatchUploading(requestId);
    service.registerBatchStarted(
      requestId,
      {
        batch_id: 'b1',
        batch_url: '/api/v1/me/import-batches/b1',
        batch_items_url: '/api/v1/me/import-batches/b1/items',
        poll_after_seconds: 1,
        webhooks_supported: false,
        accepted: 1,
        duplicates: 0,
        errors: 0,
        results: [],
      },
      [new File(['a'], 'one.jpg')],
    );

    expect(get).toHaveBeenCalledTimes(1);

    // No polling occurs while SSE is connected
    await vi.advanceTimersByTimeAsync(30_000);
    expect(get).toHaveBeenCalledTimes(1);

    // Burst batch.updated events coalesce within 150ms into a single refresh
    serverEvents.events$.next({ type: 'batch.updated', data: { batch_id: 'b1', status: 'running' } });
    serverEvents.events$.next({ type: 'batch.updated', data: { batch_id: 'b1', status: 'running' } });
    serverEvents.events$.next({ type: 'batch.updated', data: { batch_id: 'b1', status: 'done' } });
    await vi.advanceTimersByTimeAsync(149);
    expect(get).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1);
    expect(get).toHaveBeenCalledTimes(2);
    expect(service.hasActiveWork()).toBe(false);
  });

  it('refreshes retagged media on debounced media.updated events and on SSE reconnect', async () => {
    vi.useFakeTimers();

    const serverEvents = createMockServerEvents(true);
    const mediaPayload = (taggingStatus: TaggingStatus) => ({
      id: 'm1',
      filename: 'one.jpg',
      original_filename: 'one.jpg',
      media_type: MediaType.IMAGE,
      metadata: {
        file_size: 100,
        width: 10,
        height: 10,
        duration_seconds: null,
        frame_count: null,
        mime_type: 'image/jpeg',
        captured_at: '2026-03-29T10:00:00Z',
      },
      version: 1,
      uploaded_at: '2026-03-29T10:00:00Z',
      deleted_at: null,
      tags: [],
      ocr_text_override: null,
      is_nsfw: false,
      tagging_status: taggingStatus,
      tagging_error: null,
      thumbnail_status: ProcessingStatus.DONE,
      poster_status: ProcessingStatus.NOT_APPLICABLE,
      ocr_text: null,
      is_favorited: false,
      tag_details: [],
      external_refs: [],
      entities: [],
      related_posts: [],
    });

    const mediaService = {
      get: vi
        .fn()
        .mockReturnValueOnce(of(mediaPayload(TaggingStatus.PROCESSING)))
        .mockReturnValueOnce(of(mediaPayload(TaggingStatus.PROCESSING)))
        .mockReturnValueOnce(of(mediaPayload(TaggingStatus.DONE))),
    };

    await TestBed.configureTestingModule({
      providers: [
        UploadTrackerService,
        { provide: ServerEventsService, useValue: serverEvents },
        {
          provide: BatchesClientService,
          useValue: { get: vi.fn(), listItems: vi.fn(), listReviewItems: vi.fn(() => of(emptyReviewPage)) },
        },
        {
          provide: GalleryStore,
          useValue: {
            addAcceptedUploads: vi.fn(),
            addPendingUploads: vi.fn(),
            removePendingUploads: vi.fn(),
            patchItem: vi.fn(),
            resolveOptimisticMediaId: vi.fn(),
            clearOptimisticItems: vi.fn(),
          },
        },
        { provide: MediaService, useValue: mediaService },
      ],
    }).compileComponents();

    const service = TestBed.inject(UploadTrackerService);
    service.registerRetagging([mediaPayload(TaggingStatus.DONE)]);
    expect(mediaService.get).toHaveBeenCalledTimes(1);

    // Zero polling while SSE is connected
    await vi.advanceTimersByTimeAsync(30_000);
    expect(mediaService.get).toHaveBeenCalledTimes(1);

    // Burst media.updated events coalesce into one refresh after 150ms
    serverEvents.events$.next({
      type: 'media.updated',
      data: { media_id: 'm1', tagging_status: 'processing', version: 2 },
    });
    serverEvents.events$.next({
      type: 'media.updated',
      data: { media_id: 'm1', tagging_status: 'processing', version: 3 },
    });
    await vi.advanceTimersByTimeAsync(150);
    expect(mediaService.get).toHaveBeenCalledTimes(2);

    // SSE reconnect catches up active tracked work immediately
    serverEvents.reconnected$.next();
    expect(mediaService.get).toHaveBeenCalledTimes(3);
    expect(service.hasActiveWork()).toBe(false);
  });

  it('activates 15s fallback polling when SSE disconnects and skips ticks while document is hidden', async () => {
    vi.useFakeTimers();

    const serverEvents = createMockServerEvents(true);
    const hiddenSpy = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
    const get = vi.fn().mockReturnValue(
      of({
        id: 'b1',
        user_id: 'u1',
        type: BatchType.UPLOAD,
        status: BatchStatus.RUNNING,
        total_items: 1,
        queued_items: 0,
        processing_items: 1,
        done_items: 0,
        failed_items: 0,
        uploaded_at: '2026-03-29T10:00:00Z',
        started_at: '2026-03-29T10:00:01Z',
        finished_at: null,
        last_heartbeat_at: '2026-03-29T10:00:02Z',
        app_version: null,
        worker_version: null,
        error_summary: null,
      }),
    );
    const listItems = vi.fn().mockReturnValue(
      of({
        total: 1,
        next_cursor: null,
        has_more: false,
        page_size: 200,
        items: [],
      }),
    );

    await TestBed.configureTestingModule({
      providers: [
        UploadTrackerService,
        { provide: ServerEventsService, useValue: serverEvents },
        {
          provide: BatchesClientService,
          useValue: { get, listItems, listReviewItems: vi.fn(() => of(emptyReviewPage)) },
        },
        {
          provide: GalleryStore,
          useValue: {
            addAcceptedUploads: vi.fn(),
            addPendingUploads: vi.fn(),
            removePendingUploads: vi.fn(),
            patchItem: vi.fn(),
            resolveOptimisticMediaId: vi.fn(),
            clearOptimisticItems: vi.fn(),
          },
        },
        { provide: MediaService, useValue: { get: vi.fn(() => of()) } },
      ],
    }).compileComponents();

    const service = TestBed.inject(UploadTrackerService);
    const requestId = service.registerPendingBatch([new File(['a'], 'one.jpg')]);
    service.markBatchUploading(requestId);
    service.registerBatchStarted(
      requestId,
      {
        batch_id: 'b1',
        batch_url: '/api/v1/me/import-batches/b1',
        batch_items_url: '/api/v1/me/import-batches/b1/items',
        poll_after_seconds: 1,
        webhooks_supported: false,
        accepted: 1,
        duplicates: 0,
        errors: 0,
        results: [],
      },
      [new File(['a'], 'one.jpg')],
    );
    TestBed.tick();

    expect(get).toHaveBeenCalledTimes(1);

    // Disconnect SSE -> fallback polling starts
    serverEvents.connected.set(false);
    TestBed.tick();

    // Hidden tab skips tick
    hiddenSpy.mockReturnValue(true);
    await vi.advanceTimersByTimeAsync(15_000);
    expect(get).toHaveBeenCalledTimes(1);

    // Visible tab runs 15s fallback poll
    hiddenSpy.mockReturnValue(false);
    await vi.advanceTimersByTimeAsync(15_000);
    expect(get).toHaveBeenCalledTimes(2);

    // Reconnect stops fallback polling
    serverEvents.connected.set(true);
    TestBed.tick();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(get).toHaveBeenCalledTimes(2);
  });
});
