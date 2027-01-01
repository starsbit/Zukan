import { inject, Injectable } from '@angular/core';
import { HttpEvent, HttpEventType, HttpResponse } from '@angular/common/http';
import {
  filter,
  map,
  Observable,
} from 'rxjs';
import { API_BASE_URL } from './web/api.config';
import { MediaClientService, UploadParams } from './web/media-client.service';
import {
  MediaDetail,
  SimilarMediaPage,
  MediaEntityBatchUpdate,
  MediaUpdate,
} from '../models/media';
import { BatchUploadResponse, TaggingJobQueuedResponse, UrlIngestRequest } from '../models/uploads';
import { BulkResult, DownloadLinkResponse } from '../models/common';
import { CharacterSuggestion, SeriesSuggestion } from '../models/tags';
import { StackRead } from '../models/lookalikes';
import {
  LibraryClassificationFeedbackBulkCreate,
  LibraryClassificationFeedbackCreate,
  LibraryClassificationFeedbackRead,
  LibraryClassificationSuggestionResponse,
} from '../models/processing';

type MediaAssetKind = 'preview' | 'file' | 'thumbnail' | 'poster';

@Injectable({ providedIn: 'root' })
export class MediaService {
  private readonly client = inject(MediaClientService);
  private readonly base = inject(API_BASE_URL);

  get(id: string): Observable<MediaDetail> {
    return this.client.get(id);
  }

  getSimilar(id: string, after: string | null = null): Observable<SimilarMediaPage> {
    return this.client.getSimilar(id, after);
  }

  getStack(id: string): Observable<StackRead> {
    return this.client.getStack(id);
  }

  unstack(id: string): Observable<BulkResult> {
    return this.client.unstack(id);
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
    return this.client.purge(id);
  }

  batchDelete(ids: string[]): Observable<BulkResult> {
    return this.client.batchDelete({ media_ids: ids });
  }

  batchPurge(ids: string[]): Observable<BulkResult> {
    return this.client.batchPurge({ media_ids: ids });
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

  /**
   * Resolve a short-lived link that streams a ZIP of the given media. The
   * browser downloads it natively (progress, straight to disk) instead of
   * buffering the whole archive in memory as a Blob.
   */
  createDownloadUrl(ids: string[]): Observable<string> {
    return this.client
      .createDownloadLink({ media_ids: ids })
      .pipe(map((link: DownloadLinkResponse) => this.client.apiUrl(link.url)));
  }

  queueTaggingJob(id: string): Observable<TaggingJobQueuedResponse> {
    return this.client.queueTaggingJob(id);
  }

  batchQueueTaggingJobs(ids: string[]): Observable<TaggingJobQueuedResponse> {
    return this.client.batchQueueTaggingJobs({ media_ids: ids });
  }

  getCharacterSuggestions(q: string, limit?: number): Observable<CharacterSuggestion[]> {
    return this.client.getCharacterSuggestions(q, limit);
  }

  getSeriesSuggestions(q: string, limit?: number): Observable<SeriesSuggestion[]> {
    return this.client.getSeriesSuggestions(q, limit);
  }

  buildPreviewUrl(id: string, version?: number | null): string {
    return this.buildAssetUrl(id, 'preview', version);
  }

  buildFileUrl(id: string, version?: number | null): string {
    return this.buildAssetUrl(id, 'file', version);
  }

  buildThumbnailUrl(id: string, version?: number | null): string {
    return this.buildAssetUrl(id, 'thumbnail', version);
  }

  buildPosterUrl(id: string, version?: number | null): string {
    return this.buildAssetUrl(id, 'poster', version);
  }

  private buildAssetUrl(
    id: string,
    kind: MediaAssetKind,
    version?: number | null,
  ): string {
    const suffix = version != null ? `?v=${version}` : '';
    return `${this.base}/api/v1/media/${id}/${kind}${suffix}`;
  }
}
