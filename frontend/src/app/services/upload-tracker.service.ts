import { effect, inject, Injectable, OnDestroy, computed, signal } from '@angular/core';
import {
  EMPTY,
  Subject,
  Subscription,
  catchError,
  concatMap,
  expand,
  forkJoin,
  reduce,
  tap,
} from 'rxjs';
import { BatchUpdatedEvent, MediaUpdatedEvent } from '../models/events';
import { MediaRead, TaggingStatus } from '../models/media';
import {
  ImportBatchItemListResponse,
  ImportBatchItemRead,
  ImportBatchRecommendationGroupRead,
  ImportBatchRead,
  ImportBatchReviewItemRead,
} from '../models/processing';
import {
  UploadStatusDialogItem,
  UploadStatusFilter,
  UploadStatusSummary,
  batchItemFilter,
  batchItemStatusLabel,
  filterLabel,
  isTerminalBatchStatus,
  processingStepLabel,
  taggingStatusFilter,
  taggingStatusLabel,
} from '../models/upload-tracker';
import { BatchUploadResponse } from '../models/uploads';
import { GalleryStore } from './gallery.store';
import { MediaService } from './media.service';
import { ServerEventsService } from './server-events.service';
import { BatchesClientService } from './web/batches-client.service';
import {
  applyReviewEntityUpdateToItems,
  refreshRecommendationGroupsForItems,
  type ReviewEntityUpdate,
} from '../utils/review-items.utils';

const EVENT_DEBOUNCE_MS = 150;
const FALLBACK_POLL_INTERVAL_MS = 15_000;
const ITEMS_PAGE_SIZE = 200;

interface UploadPendingRequest {
  id: string;
  fileNames: string[];
  state: 'queued' | 'uploading' | 'completed' | 'failed';
  createdAt: string;
  error: string | null;
  bytesLoaded: number;
  bytesTotal: number;
}

interface TrackedBatchState {
  id: string;
  createdAt: string;
  requestId: string;
  response: BatchUploadResponse;
  batch: ImportBatchRead | null;
  items: ImportBatchItemRead[];
  reviewItems: ImportBatchReviewItemRead[];
  recommendationGroups: ImportBatchRecommendationGroupRead[];
  reviewTotal: number;
  reviewBaselineTotal: number;
  reviewRefreshing: boolean;
  recommendationsRefreshing: boolean;
  error: string | null;
  refreshing: boolean;
}

interface FailedUploadFile {
  id: string;
  filename: string;
  error: string | null;
  requestId: string;
  createdAt: string;
}

interface TrackedMediaState {
  id: string;
  filename: string;
  taggingStatus: TaggingStatus;
  error: string | null;
  updatedAt: string;
  refreshing: boolean;
}

@Injectable({ providedIn: 'root' })
export class UploadTrackerService implements OnDestroy {
  private readonly batchesClient = inject(BatchesClientService);
  private readonly galleryStore = inject(GalleryStore);
  private readonly mediaService = inject(MediaService);
  private readonly serverEvents = inject(ServerEventsService);

  private readonly pendingRequests = signal<UploadPendingRequest[]>([]);
  private readonly trackedBatches = signal<Record<string, TrackedBatchState>>({});
  private readonly failedUploadFiles = signal<FailedUploadFile[]>([]);
  private readonly trackedMedia = signal<Record<string, TrackedMediaState>>({});
  private readonly dismissed = signal(false);

  private readonly hasActiveServerPollingWork = computed(() =>
    Object.values(this.trackedBatches()).some(
      (batch) => batch.batch === null || !isTerminalBatchStatus(batch.batch.status),
    ) ||
    Object.values(this.trackedMedia()).some(
      (media) =>
        media.taggingStatus === TaggingStatus.PENDING ||
        media.taggingStatus === TaggingStatus.PROCESSING,
    ),
  );

  private readonly batchDebounceTimers = new Map<string, ReturnType<typeof setTimeout>>();
  private readonly mediaDebounceTimers = new Map<string, ReturnType<typeof setTimeout>>();
  private readonly pendingBatchRefresh = new Set<string>();
  private readonly pendingMediaRefresh = new Set<string>();
  private readonly refreshSubscriptions = new Map<string, Subscription>();
  private readonly mediaPollSubscriptions = new Map<string, Subscription>();
  private readonly resolvedMediaIds = new Set<string>();
  private readonly mediaRefreshQueue = new Subject<string>();
  private readonly subscriptions = new Subscription();
  private fallbackPollTimerId: ReturnType<typeof setTimeout> | null = null;
  private nextRequestId = 0;
  private nextErrorId = 0;

  constructor() {
    this.subscriptions.add(
      this.mediaRefreshQueue
        .pipe(
          concatMap((mediaId) =>
            this.mediaService.get(mediaId).pipe(
              tap((media) => this.galleryStore.patchItem(media)),
              catchError(() => EMPTY),
            ),
          ),
        )
        .subscribe(),
    );

    this.subscriptions.add(
      this.serverEvents.on<BatchUpdatedEvent>('batch.updated').subscribe((event) => {
        if (this.trackedBatches()[event.batch_id]) {
          this.scheduleDebouncedRefresh(
            this.batchDebounceTimers,
            event.batch_id,
            () => this.refreshBatch(event.batch_id),
          );
        }
      }),
    );

    this.subscriptions.add(
      this.serverEvents.on<MediaUpdatedEvent>('media.updated').subscribe((event) => {
        if (this.trackedMedia()[event.media_id]) {
          this.scheduleDebouncedRefresh(
            this.mediaDebounceTimers,
            event.media_id,
            () => this.refreshTrackedMedia(event.media_id),
          );
        }
      }),
    );

    this.subscriptions.add(
      this.serverEvents.reconnected$.subscribe(() => {
        this.refreshAllActiveWork();
      }),
    );

    effect(() => {
      this.serverEvents.connected();
      this.hasActiveServerPollingWork();
      this.syncFallbackPolling();
    });
  }

  readonly itemsByFilter = computed<Record<UploadStatusFilter, UploadStatusDialogItem[]>>(() => {
    const grouped: Record<UploadStatusFilter, UploadStatusDialogItem[]> = {
      pending: [],
      processing: [],
      done: [],
      failed: [],
      skipped: [],
      duplicate: [],
      upload_error: [],
    };

    for (const batch of Object.values(this.trackedBatches())) {
      for (const item of batch.items) {
        const filter = batchItemFilter(item.status);
        grouped[filter].push({
          id: item.id,
          filter,
          filename: item.source_filename,
          error: item.error,
          previewMediaId: item.media_id,
          batchId: item.batch_id,
          statusLabel: batchItemStatusLabel(item.status),
          stepLabel: processingStepLabel(item.step),
          progressPercent: item.progress_percent,
          updatedAt: item.updated_at,
        });
      }

      for (const result of batch.response.results) {
        const resultTimestamp =
          batch.batch?.last_heartbeat_at ??
          batch.batch?.finished_at ??
          batch.batch?.started_at ??
          batch.batch?.created_at ??
          batch.createdAt;

        if (result.status === 'duplicate') {
          grouped.duplicate.push({
            id: `duplicate:${batch.id}:${result.batch_item_id ?? result.original_filename}`,
            filter: 'duplicate',
            filename: result.original_filename,
            error: result.message,
            previewMediaId: result.id,
            batchId: batch.id,
            statusLabel: 'Duplicate',
            stepLabel: null,
            progressPercent: null,
            updatedAt: resultTimestamp,
          });
        }

        if (result.status === 'error') {
          grouped.upload_error.push({
            id: `upload-error:${batch.id}:${result.batch_item_id ?? result.original_filename}`,
            filter: 'upload_error',
            filename: result.original_filename,
            error: result.message,
            previewMediaId: null,
            batchId: batch.id,
            statusLabel: 'Upload error',
            stepLabel: null,
            progressPercent: null,
            updatedAt: resultTimestamp,
          });
        }
      }
    }

    for (const media of Object.values(this.trackedMedia())) {
      grouped[taggingStatusFilter(media.taggingStatus)].push({
        id: `media:${media.id}`,
        filter: taggingStatusFilter(media.taggingStatus),
        filename: media.filename,
        error: media.error,
        previewMediaId: media.id,
        batchId: null,
        statusLabel: taggingStatusLabel(media.taggingStatus),
        stepLabel: 'Tagging',
        progressPercent: null,
        updatedAt: media.updatedAt,
      });
    }

    for (const failed of this.failedUploadFiles()) {
      grouped.upload_error.push({
        id: failed.id,
        filter: 'upload_error',
        filename: failed.filename,
        error: failed.error,
        previewMediaId: null,
        batchId: null,
        statusLabel: 'Upload error',
        stepLabel: null,
        progressPercent: null,
        updatedAt: failed.createdAt,
      });
    }

    for (const filter of Object.keys(grouped) as UploadStatusFilter[]) {
      grouped[filter] = grouped[filter]
        .slice()
        .sort((left, right) => (right.updatedAt ?? '').localeCompare(left.updatedAt ?? ''));
    }

    return grouped;
  });

  readonly hasTrackedUploads = computed(
    () =>
      this.pendingRequests().length > 0 ||
      Object.keys(this.trackedBatches()).length > 0 ||
      Object.keys(this.trackedMedia()).length > 0 ||
      this.failedUploadFiles().length > 0,
  );

  readonly hasActiveWork = computed(() => {
    const requestCounts = this.pendingRequests();
    if (
      requestCounts.some((request) => request.state === 'queued' || request.state === 'uploading')
    ) {
      return true;
    }

    return (
      Object.values(this.trackedBatches()).some((batch) => {
        if (batch.refreshing || batch.batch === null) {
          return true;
        }

        return !isTerminalBatchStatus(batch.batch.status);
      }) ||
      Object.values(this.trackedMedia()).some(
        (media) =>
          media.refreshing ||
          media.taggingStatus === TaggingStatus.PENDING ||
          media.taggingStatus === TaggingStatus.PROCESSING,
      )
    );
  });

  readonly visible = computed(
    () => this.hasTrackedUploads() && (!this.dismissed() || this.hasActiveWork()),
  );
  readonly reviewBatches = computed(() =>
    Object.values(this.trackedBatches())
      .filter((batch) => batch.reviewItems.length > 0 || batch.reviewBaselineTotal > 0)
      .slice()
      .sort((left, right) => {
        const rightTimestamp = right.batch?.created_at ?? right.createdAt;
        const leftTimestamp = left.batch?.created_at ?? left.createdAt;
        return rightTimestamp.localeCompare(leftTimestamp);
      }),
  );

  readonly summary = computed<UploadStatusSummary>(() => {
    const mutableRequestCounts: Record<'queued' | 'uploading' | 'completed' | 'failed', number> = {
      queued: 0,
      uploading: 0,
      completed: 0,
      failed: 0,
    };
    for (const request of this.pendingRequests()) {
      mutableRequestCounts[request.state] += 1;
    }

    const itemCounts: Record<UploadStatusFilter, number> = {
      pending: 0,
      processing: 0,
      done: 0,
      failed: 0,
      skipped: 0,
      duplicate: 0,
      upload_error: 0,
    };

    let latestBatch: ImportBatchRead | null = null;
    let latestBatchTimestamp = '';
    for (const batch of Object.values(this.trackedBatches())) {
      const candidateTimestamp = batch.batch?.created_at ?? batch.createdAt;
      if (batch.batch && candidateTimestamp >= latestBatchTimestamp) {
        latestBatch = batch.batch;
        latestBatchTimestamp = candidateTimestamp;
      }

      if (batch.batch) {
        itemCounts.pending += batch.batch.queued_items;
        itemCounts.processing += batch.batch.processing_items;
        itemCounts.done += batch.batch.done_items;
        itemCounts.failed += batch.batch.failed_items;
      }

      itemCounts.duplicate += batch.response.duplicates;
      itemCounts.upload_error += batch.response.errors;
    }

    for (const media of Object.values(this.trackedMedia())) {
      itemCounts[taggingStatusFilter(media.taggingStatus)] += 1;
    }

    itemCounts.skipped = this.itemsByFilter().skipped.length;
    itemCounts.upload_error += this.failedUploadFiles().length;

    const reviewItems = Object.values(this.trackedBatches()).reduce(
      (sum, batch) => sum + batch.reviewItems.length,
      0,
    );
    const totalTrackedItems = Object.values(itemCounts).reduce((sum, count) => sum + count, 0);
    const completedItems =
      itemCounts.done +
      itemCounts.failed +
      itemCounts.skipped +
      itemCounts.duplicate +
      itemCounts.upload_error;
    const progressPercent =
      totalTrackedItems > 0 ? Math.round((completedItems / totalTrackedItems) * 100) : 0;

    const uploadBytesTotal = this.pendingRequests().reduce((sum, r) => sum + r.bytesTotal, 0);
    const uploadBytesLoaded = this.pendingRequests().reduce((sum, r) => sum + r.bytesLoaded, 0);
    const uploadProgressPercent =
      uploadBytesTotal > 0
        ? Math.round(Math.min((uploadBytesLoaded / uploadBytesTotal) * 100, 100))
        : null;

    return {
      requestCounts: mutableRequestCounts,
      itemCounts,
      reviewItems,
      reviewBatchCount: this.reviewBatches().length,
      latestReviewBatchId: this.reviewBatches()[0]?.id ?? null,
      totalTrackedItems,
      completedItems,
      progressPercent,
      uploadProgressPercent,
      activeBatchCount: Object.values(this.trackedBatches()).filter(
        (batch) => batch.batch === null || !isTerminalBatchStatus(batch.batch.status),
      ).length,
      hasActiveWork: this.hasActiveWork(),
      latestBatch,
    };
  });

  readonly countChips = computed(() =>
    (Object.keys(this.summary().itemCounts) as UploadStatusFilter[])
      .map((filter) => ({
        filter,
        label: filterLabel(filter),
        count: this.summary().itemCounts[filter],
      }))
      .filter((item) => item.count > 0),
  );

  getBatchReview(batchId: string): TrackedBatchState | null {
    return this.trackedBatches()[batchId] ?? null;
  }

  registerPendingBatch(files: File[]): string {
    const requestId = `request-${(this.nextRequestId += 1)}`;
    this.dismissed.set(false);
    this.pendingRequests.update((requests) => [
      ...requests,
      {
        id: requestId,
        fileNames: files.map((file) => file.name),
        state: 'queued',
        createdAt: new Date().toISOString(),
        error: null,
        bytesLoaded: 0,
        bytesTotal: files.reduce((sum, file) => sum + file.size, 0),
      },
    ]);
    this.galleryStore.addPendingUploads(files, requestId);
    return requestId;
  }

  updateUploadProgress(requestId: string, loaded: number, total: number): void {
    this.pendingRequests.update((requests) => requests.map((request) =>
      request.id === requestId
        ? {
            ...request,
            bytesLoaded: loaded,
            bytesTotal: total > 0 ? total : request.bytesTotal,
          }
        : request,
    ));
  }

  markBatchUploading(requestId: string): void {
    this.pendingRequests.update((requests) => requests.map((request) =>
      request.id === requestId ? { ...request, state: 'uploading' } : request,
    ));
  }

  registerBatchStarted(requestId: string, response: BatchUploadResponse, files: File[]): void {
    const now = new Date().toISOString();
    this.dismissed.set(false);
    this.pendingRequests.update((requests) =>
      requests.map((request) =>
        request.id === requestId
          ? { ...request, state: 'completed', error: null, bytesLoaded: request.bytesTotal }
          : request,
      ),
    );
    this.trackedBatches.update((current) => ({
      ...current,
      [response.batch_id]: {
        id: response.batch_id,
        createdAt: now,
        requestId,
        response: {
          ...response,
          results:
            response.results.length > 0
              ? response.results
              : files.map((file) => ({
                  id: null,
                  batch_item_id: null,
                  original_filename: file.name,
                  status: 'accepted' as const,
                  message: null,
                })),
        },
        batch: null,
        items: [],
        reviewItems: [],
        recommendationGroups: [],
        reviewTotal: 0,
        reviewBaselineTotal: 0,
        reviewRefreshing: false,
        recommendationsRefreshing: false,
        error: null,
        refreshing: false,
      },
    }));
    const acceptedResults = (
      response.results.length > 0
        ? response.results
        : files.map((file) => ({
            id: null,
            batch_item_id: null,
            original_filename: file.name,
            status: 'accepted' as const,
            message: null,
          }))
    ).filter((result) => result.status === 'accepted');
    const pendingFiles = [...files];
    const acceptedFiles = acceptedResults
      .map((result) => {
        const matchIndex = pendingFiles.findIndex((file) => file.name === result.original_filename);
        const index = matchIndex >= 0 ? matchIndex : 0;
        return pendingFiles.splice(index, 1)[0];
      })
      .filter((file): file is File => !!file);
    this.galleryStore.addAcceptedUploads(
      acceptedFiles,
      response.batch_id,
      acceptedResults.map((result) => result.id),
      requestId,
    );
    this.refreshBatch(response.batch_id);
    this.syncFallbackPolling();
  }

  registerUrlIngestStarted(response: BatchUploadResponse): void {
    const now = new Date().toISOString();
    this.dismissed.set(false);
    this.trackedBatches.update((current) => ({
      ...current,
      [response.batch_id]: {
        id: response.batch_id,
        createdAt: now,
        requestId: `url-ingest-${response.batch_id}`,
        response,
        batch: null,
        items: [],
        reviewItems: [],
        recommendationGroups: [],
        reviewTotal: 0,
        reviewBaselineTotal: 0,
        reviewRefreshing: false,
        recommendationsRefreshing: false,
        error: null,
        refreshing: false,
      },
    }));
    this.refreshBatch(response.batch_id);
    this.syncFallbackPolling();
  }

  registerUrlIngestFailed(url: string, error: string): void {
    const createdAt = new Date().toISOString();
    this.dismissed.set(false);
    this.failedUploadFiles.update((entries) => [
      ...entries,
      {
        id: `failed-file-${(this.nextErrorId += 1)}`,
        filename: url,
        error,
        requestId: 'url-ingest-rejected',
        createdAt,
      },
    ]);
  }

  /** Drop local cards of uploads that will not finish (failed, or the page was left). */
  discardPendingUploads(requestId: string): void {
    this.galleryStore.removePendingUploads(requestId);
  }

  registerBatchRequestFailed(requestId: string, files: File[], error: string): void {
    this.discardPendingUploads(requestId);
    const createdAt = new Date().toISOString();
    this.dismissed.set(false);
    this.pendingRequests.update((requests) =>
      requests.map((request) =>
        request.id === requestId ? { ...request, state: 'failed', error } : request,
      ),
    );
    this.failedUploadFiles.update((entries) => [
      ...entries,
      ...files.map((file) => ({
        id: `failed-file-${(this.nextErrorId += 1)}`,
        filename: file.name,
        error,
        requestId,
        createdAt,
      })),
    ]);
  }

  registerRejectedFiles(files: File[], error: string): void {
    if (files.length === 0) {
      return;
    }

    const createdAt = new Date().toISOString();
    this.dismissed.set(false);
    this.failedUploadFiles.update((entries) => [
      ...entries,
      ...files.map((file) => ({
        id: `failed-file-${(this.nextErrorId += 1)}`,
        filename: file.name,
        error,
        requestId: 'selection-rejected',
        createdAt,
      })),
    ]);
  }

  dismiss(): void {
    this.dismissed.set(true);
  }

  refreshBatchReview(batchId: string): void {
    const batch = this.trackedBatches()[batchId];
    if (!batch || batch.reviewRefreshing) {
      return;
    }

    this.patchBatch(batchId, { reviewRefreshing: true });
    this.batchesClient.listReviewItems(batchId, { include_recommendations: false }).subscribe({
      next: (response) => {
        const previousBaseline = this.trackedBatches()[batchId]?.reviewBaselineTotal ?? 0;
        this.patchBatch(batchId, {
          reviewItems: response.items,
          reviewTotal: response.total,
          reviewBaselineTotal: Math.max(previousBaseline, response.total),
          reviewRefreshing: false,
        });
      },
      error: () => {
        this.patchBatch(batchId, { reviewRefreshing: false });
      },
    });
  }

  refreshBatchRecommendations(batchId: string, forceRefresh = false): void {
    const batch = this.trackedBatches()[batchId];
    if (!batch || batch.recommendationsRefreshing) {
      return;
    }

    this.patchBatch(batchId, { recommendationsRefreshing: true });
    this.batchesClient.listReviewItems(batchId, { include_recommendations: true, force_refresh: forceRefresh }).subscribe({
      next: (response) => {
        const previousBaseline = this.trackedBatches()[batchId]?.reviewBaselineTotal ?? 0;
        this.patchBatch(batchId, {
          reviewItems: response.items,
          recommendationGroups: response.recommendation_groups,
          reviewTotal: response.total,
          reviewBaselineTotal: Math.max(previousBaseline, response.total),
          recommendationsRefreshing: false,
        });
      },
      error: () => {
        this.patchBatch(batchId, { recommendationsRefreshing: false });
      },
    });
  }

  applyReviewEntityUpdate(batchId: string, update: ReviewEntityUpdate): void {
    const batch = this.trackedBatches()[batchId];
    if (!batch || update.mediaIds.length === 0) {
      return;
    }

    const targetIds = new Set(update.mediaIds);
    if (!batch.reviewItems.some((item) => targetIds.has(item.media.id))) {
      return;
    }

    const result = applyReviewEntityUpdateToItems(batch.reviewItems, update);

    this.patchBatch(batchId, {
      reviewItems: result.items,
      recommendationGroups: refreshRecommendationGroupsForItems(batch.recommendationGroups, result.items),
      reviewTotal: Math.max(batch.reviewTotal - result.resolvedCount, 0),
      reviewRefreshing: false,
    });
  }

  dismissReviewItems(batchId: string, mediaIds: string[]): void {
    const batch = this.trackedBatches()[batchId];
    if (!batch || mediaIds.length === 0) {
      return;
    }

    const dismissedIds = new Set(mediaIds);
    const nextItems = batch.reviewItems.filter((item) => !dismissedIds.has(item.media.id));
    const dismissedCount = batch.reviewItems.length - nextItems.length;
    if (dismissedCount === 0) {
      return;
    }

    this.patchBatch(batchId, {
      reviewItems: nextItems,
      recommendationGroups: refreshRecommendationGroupsForItems(batch.recommendationGroups, nextItems),
      reviewTotal: Math.max(batch.reviewTotal - dismissedCount, 0),
      reviewRefreshing: false,
    });
  }

  reset(): void {
    this.clearFallbackTimer();
    this.clearDebounceTimers(this.batchDebounceTimers);
    this.clearDebounceTimers(this.mediaDebounceTimers);
    this.pendingBatchRefresh.clear();
    this.pendingMediaRefresh.clear();

    for (const subscription of this.refreshSubscriptions.values()) {
      subscription.unsubscribe();
    }
    for (const subscription of this.mediaPollSubscriptions.values()) {
      subscription.unsubscribe();
    }

    this.refreshSubscriptions.clear();
    this.mediaPollSubscriptions.clear();
    this.resolvedMediaIds.clear();
    this.galleryStore.clearOptimisticItems();
    this.pendingRequests.set([]);
    this.trackedBatches.set({});
    this.failedUploadFiles.set([]);
    this.trackedMedia.set({});
    this.dismissed.set(false);
  }

  registerRetagging(mediaItems: MediaRead[]): void {
    if (mediaItems.length === 0) {
      return;
    }

    const now = new Date().toISOString();
    this.dismissed.set(false);
    this.trackedMedia.update((entries) => ({
      ...entries,
      ...Object.fromEntries(mediaItems.map((media) => [
        media.id,
        {
          id: media.id,
          filename: media.original_filename ?? media.filename,
          taggingStatus: TaggingStatus.PENDING,
          error: null,
          updatedAt: now,
          refreshing: false,
        } satisfies TrackedMediaState,
      ])),
    }));

    mediaItems.forEach((media) => this.refreshTrackedMedia(media.id));
    this.syncFallbackPolling();
  }

  ngOnDestroy(): void {
    this.reset();
    this.subscriptions.unsubscribe();
  }

  private refreshBatch(batchId: string): void {
    const batch = this.trackedBatches()[batchId];
    if (!batch) {
      return;
    }
    if (batch.refreshing) {
      this.pendingBatchRefresh.add(batchId);
      return;
    }

    this.patchBatch(batchId, { refreshing: true, error: null });

    const subscription = forkJoin({
      batch: this.batchesClient.get(batchId),
      items: this.loadAllBatchItems(batchId),
    }).subscribe({
      next: ({ batch: batchRead, items }) => {
        const previousItems = this.trackedBatches()[batchId]?.items ?? [];
        this.patchBatch(batchId, {
          batch: batchRead,
          items,
          refreshing: false,
          error: null,
        });
        this.queueResolvedMedia(previousItems, items);
        this.refreshBatchReview(batchId);

        if (this.pendingBatchRefresh.delete(batchId)) {
          this.refreshBatch(batchId);
        }
        this.syncFallbackPolling();
      },
      error: (err: { error?: { detail?: string } }) => {
        const message = err.error?.detail ?? 'Unable to refresh upload status.';
        this.patchBatch(batchId, { refreshing: false, error: message });
        if (this.pendingBatchRefresh.delete(batchId)) {
          this.refreshBatch(batchId);
        }
        this.syncFallbackPolling();
      },
    });

    this.refreshSubscriptions.get(batchId)?.unsubscribe();
    this.refreshSubscriptions.set(batchId, subscription);
  }

  private loadAllBatchItems(batchId: string) {
    return this.batchesClient.listItems(batchId, { page_size: ITEMS_PAGE_SIZE }).pipe(
      expand((page: ImportBatchItemListResponse) => {
        if (!page.has_more || !page.next_cursor) {
          return EMPTY;
        }

        return this.batchesClient.listItems(batchId, {
          after: page.next_cursor,
          page_size: ITEMS_PAGE_SIZE,
        });
      }),
      reduce((items, page) => [...items, ...page.items], [] as ImportBatchItemRead[]),
    );
  }

  private queueResolvedMedia(previousItems: ImportBatchItemRead[], nextItems: ImportBatchItemRead[]): void {
    const previousById = new Map(previousItems.map((item) => [item.id, item.status]));

    for (const item of nextItems) {
      if (item.status !== 'done' || !item.media_id) {
        continue;
      }

      if (previousById.get(item.id) === 'done' || this.resolvedMediaIds.has(item.media_id)) {
        continue;
      }

      this.galleryStore.resolveOptimisticMediaId(item.batch_id, item.source_filename, item.media_id);
      this.resolvedMediaIds.add(item.media_id);
      this.mediaRefreshQueue.next(item.media_id);
    }
  }

  private refreshTrackedMedia(mediaId: string): void {
    const media = this.trackedMedia()[mediaId];
    if (!media) {
      return;
    }
    if (media.refreshing) {
      this.pendingMediaRefresh.add(mediaId);
      return;
    }

    this.patchTrackedMedia(mediaId, { refreshing: true });

    const subscription = this.mediaService.get(mediaId).subscribe({
      next: (updatedMedia) => {
        this.galleryStore.patchItem(updatedMedia);
        this.patchTrackedMedia(mediaId, {
          filename: updatedMedia.original_filename ?? updatedMedia.filename,
          taggingStatus: updatedMedia.tagging_status,
          error: updatedMedia.tagging_error,
          updatedAt: new Date().toISOString(),
          refreshing: false,
        });

        if (this.pendingMediaRefresh.delete(mediaId)) {
          this.refreshTrackedMedia(mediaId);
        }
        this.syncFallbackPolling();
      },
      error: () => {
        this.patchTrackedMedia(mediaId, { refreshing: false });
        if (this.pendingMediaRefresh.delete(mediaId)) {
          this.refreshTrackedMedia(mediaId);
        }
        this.syncFallbackPolling();
      },
    });

    this.mediaPollSubscriptions.get(mediaId)?.unsubscribe();
    this.mediaPollSubscriptions.set(mediaId, subscription);
  }

  private refreshAllActiveWork(): void {
    for (const batch of Object.values(this.trackedBatches())) {
      if (batch.batch === null || !isTerminalBatchStatus(batch.batch.status)) {
        this.refreshBatch(batch.id);
      }
    }

    for (const media of Object.values(this.trackedMedia())) {
      if (
        media.taggingStatus === TaggingStatus.PENDING ||
        media.taggingStatus === TaggingStatus.PROCESSING
      ) {
        this.refreshTrackedMedia(media.id);
      }
    }
  }

  private syncFallbackPolling(): void {
    const shouldPoll = this.hasActiveServerPollingWork() && !this.serverEvents.connected();
    if (shouldPoll) {
      this.ensureFallbackTimer();
    } else {
      this.clearFallbackTimer();
    }
  }

  private ensureFallbackTimer(): void {
    if (this.fallbackPollTimerId !== null) {
      return;
    }

    this.fallbackPollTimerId = setTimeout(() => {
      this.fallbackPollTimerId = null;
      if (!this.hasActiveServerPollingWork() || this.serverEvents.connected()) {
        return;
      }

      if (typeof document === 'undefined' || !document.hidden) {
        this.refreshAllActiveWork();
      }
      this.syncFallbackPolling();
    }, FALLBACK_POLL_INTERVAL_MS);
  }

  private clearFallbackTimer(): void {
    if (this.fallbackPollTimerId !== null) {
      clearTimeout(this.fallbackPollTimerId);
      this.fallbackPollTimerId = null;
    }
  }

  private scheduleDebouncedRefresh(
    timers: Map<string, ReturnType<typeof setTimeout>>,
    key: string,
    callback: () => void,
  ): void {
    const existing = timers.get(key);
    if (existing !== undefined) {
      clearTimeout(existing);
    }

    const timerId = setTimeout(() => {
      timers.delete(key);
      callback();
    }, EVENT_DEBOUNCE_MS);
    timers.set(key, timerId);
  }

  private clearDebounceTimers(timers: Map<string, ReturnType<typeof setTimeout>>): void {
    for (const timerId of timers.values()) {
      clearTimeout(timerId);
    }
    timers.clear();
  }

  private patchTrackedMedia(mediaId: string, patch: Partial<TrackedMediaState>): void {
    this.trackedMedia.update((current) => {
      const existing = current[mediaId];
      if (!existing) {
        return current;
      }

      return {
        ...current,
        [mediaId]: {
          ...existing,
          ...patch,
        },
      };
    });
  }

  private patchBatch(batchId: string, patch: Partial<TrackedBatchState>): void {
    this.trackedBatches.update((current) => {
      const existing = current[batchId];
      if (!existing) {
        return current;
      }

      return {
        ...current,
        [batchId]: {
          ...existing,
          ...patch,
        },
      };
    });
  }
}
