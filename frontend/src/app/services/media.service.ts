import { inject, Injectable, OnDestroy } from '@angular/core';
import { HttpEvent, HttpEventType, HttpResponse } from '@angular/common/http';
import {
  filter,
  finalize,
  map,
  Observable,
  of,
  shareReplay,
  tap,
} from 'rxjs';
import { MediaClientService, UploadParams } from './web/media-client.service';
import { BlobUrlCache } from '../utils/blob-url.utils';
import {
  MediaDetail,
  SimilarMediaPage,
  MediaEntityBatchUpdate,
  MediaUpdate,
} from '../models/media';
import { BatchUploadResponse, TaggingJobQueuedResponse, UrlIngestRequest } from '../models/uploads';
import { BulkResult } from '../models/common';
import { CharacterSuggestion, MetadataListScope, SeriesSuggestion } from '../models/tags';
import {
  LibraryClassificationFeedbackBulkCreate,
  LibraryClassificationFeedbackCreate,
  LibraryClassificationFeedbackRead,
  LibraryClassificationSuggestionResponse,
} from '../models/processing';

@Injectable({ providedIn: 'root' })
export class MediaService implements OnDestroy {
  private readonly client = inject(MediaClientService);

  private readonly thumbnailCache = new BlobUrlCache(1000);
  private readonly posterCache = new BlobUrlCache(120);
  private readonly fileCache = new BlobUrlCache(120);
  private readonly thumbnailRequests = new Map<string, Observable<string>>();
  private readonly posterRequests = new Map<string, Observable<string>>();
  private readonly fileRequests = new Map<string, Observable<string>>();
  // The profile avatar gets its own object URL outside the thumbnail LRU, so
  // gallery scrolling can never evict (and revoke) it while the navbar shows it.
  private avatar: { id: string; url: string } | null = null;
  private avatarRequest: { id: string; request: Observable<string> } | null = null;

  get(id: string): Observable<MediaDetail> {
    return this.client.get(id);
  }

  getSimilar(id: string, after: string | null = null): Observable<SimilarMediaPage> {
    return this.client.getSimilar(id, after);
  }

  update(id: string, body: MediaUpdate): Observable<MediaDetail> {
    return this.client.update(id, body);
  }

  recordLibraryClassificationFeedback(
    body: LibraryClassificationFeedbackCreate,
  ): Observable<LibraryClassificationFeedbackRead> {
    return this.client.recordLibraryClassificationFeedback(body);
  }

  recordLibraryClassificationFeedbackBulk(
    body: LibraryClassificationFeedbackBulkCreate,
  ): Observable<BulkResult> {
    return this.client.recordLibraryClassificationFeedbackBulk(body);
  }

  getLibraryClassificationSuggestions(id: string): Observable<LibraryClassificationSuggestionResponse> {
    return this.client.getLibraryClassificationSuggestions(id);
  }

  delete(id: string): Observable<void> {
    return this.client.delete(id);
  }

  restore(id: string): Observable<void> {
    return this.client.restore(id);
  }

  purge(id: string): Observable<void> {
    return this.client.purge(id).pipe(
      tap(() => this.evictCaches(id)),
    );
  }

  batchDelete(ids: string[]): Observable<BulkResult> {
    return this.client.batchDelete({ media_ids: ids });
  }

  batchPurge(ids: string[]): Observable<BulkResult> {
    return this.client.batchPurge({ media_ids: ids }).pipe(
      tap(() => {
        ids.forEach((id) => this.evictCaches(id));
      }),
    );
  }

  batchDismissMetadataReview(ids: string[], dismissed: boolean): Observable<BulkResult> {
    return this.client.batchUpdate({ media_ids: ids, metadata_review_dismissed: dismissed });
  }

  batchUpdateEntities(body: MediaEntityBatchUpdate): Observable<BulkResult> {
    return this.client.batchUpdateEntities(body);
  }

  upload(files: File[], params?: UploadParams): Observable<BatchUploadResponse> {
    return this.client.upload(files, params).pipe(
      filter((event): event is HttpResponse<BatchUploadResponse> => event.type === HttpEventType.Response),
      map((event) => event.body!),
    );
  }

  uploadWithProgress(files: File[], params?: UploadParams): Observable<HttpEvent<BatchUploadResponse>> {
    return this.client.upload(files, params);
  }

  ingestUrl(body: UrlIngestRequest): Observable<BatchUploadResponse> {
    return this.client.ingestUrl(body);
  }

  download(ids: string[]): Observable<Blob> {
    return this.client.download({ media_ids: ids });
  }

  queueTaggingJob(id: string): Observable<TaggingJobQueuedResponse> {
    return this.client.queueTaggingJob(id);
  }

  batchQueueTaggingJobs(ids: string[]): Observable<TaggingJobQueuedResponse> {
    return this.client.batchQueueTaggingJobs({ media_ids: ids });
  }

  getCharacterSuggestions(q: string, limit?: number, scope?: MetadataListScope): Observable<CharacterSuggestion[]> {
    return this.client.getCharacterSuggestions(q, limit, scope);
  }

  getSeriesSuggestions(q: string, limit?: number, scope?: MetadataListScope): Observable<SeriesSuggestion[]> {
    return this.client.getSeriesSuggestions(q, limit, scope);
  }

  getThumbnailUrl(id: string): Observable<string> {
    return this.getCachedBlobUrl(
      id,
      this.thumbnailCache,
      this.thumbnailRequests,
      (mediaId) => this.client.getThumbnail(mediaId),
    );
  }

  getAvatarUrl(id: string): Observable<string> {
    if (this.avatar?.id === id) return of(this.avatar.url);
    if (this.avatarRequest?.id === id) return this.avatarRequest.request;

    const request = this.client.getThumbnail(id).pipe(
      map(blob => {
        const url = URL.createObjectURL(blob);
        if (this.avatarRequest?.id !== id) {
          // A newer avatar was requested meanwhile; don't keep this one.
          URL.revokeObjectURL(url);
          return url;
        }
        if (this.avatar) URL.revokeObjectURL(this.avatar.url);
        this.avatar = { id, url };
        return url;
      }),
      finalize(() => {
        if (this.avatarRequest?.id === id) this.avatarRequest = null;
      }),
      shareReplay(1),
    );
    this.avatarRequest = { id, request };
    return request;
  }

  getPosterUrl(id: string): Observable<string> {
    return this.getCachedBlobUrl(
      id,
      this.posterCache,
      this.posterRequests,
      (mediaId) => this.client.getPoster(mediaId),
    );
  }

  getCachedFileUrl(id: string): Observable<string> {
    return this.getCachedBlobUrl(
      id,
      this.fileCache,
      this.fileRequests,
      (mediaId) => this.client.getFile(mediaId),
    );
  }

  retainCachedFileUrl(url: string): void {
    this.fileCache.retain(url);
  }

  releaseCachedFileUrl(url: string): void {
    this.fileCache.release(url);
  }

  invalidateCachedFileUrl(id: string): void {
    this.fileCache.delete(id);
  }

  getFileUrl(id: string): Observable<string> {
    return this.client.getFile(id).pipe(
      map(blob => URL.createObjectURL(blob)),
    );
  }

  ngOnDestroy(): void {
    this.thumbnailCache.clear();
    this.posterCache.clear();
    this.fileCache.clear();
    if (this.avatar) URL.revokeObjectURL(this.avatar.url);
    this.avatar = null;
  }

  private getCachedBlobUrl(
    id: string,
    cache: BlobUrlCache,
    requests: Map<string, Observable<string>>,
    fetchBlob: (mediaId: string) => Observable<Blob>,
  ): Observable<string> {
    const cached = cache.get(id);
    if (cached) {
      return of(cached);
    }

    const pending = requests.get(id);
    if (pending) {
      return pending;
    }

    const request = fetchBlob(id).pipe(
      map((blob) => cache.set(id, blob)),
      finalize(() => requests.delete(id)),
      shareReplay(1),
    );
    requests.set(id, request);
    return request;
  }

  private evictCaches(id: string): void {
    this.thumbnailCache.delete(id);
    this.posterCache.delete(id);
    this.fileCache.delete(id);
  }
}
