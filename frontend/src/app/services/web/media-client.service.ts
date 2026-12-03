import { inject, Injectable } from '@angular/core';
import { HttpClient, HttpEvent, HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';
import { API_BASE_URL } from './api.config';
import {
  MediaCursorPage,
  MediaDetail,
  SimilarMediaPage,
  MediaUpdate,
  MediaAnnotationBatchUpdate,
  MediaBatchUpdate,
  MediaEntityBatchUpdate,
  MediaListState,
  TagFilterMode,
  NsfwFilter,
  SensitiveFilter,
} from '../../models/media';
import { BulkResult, DownloadLinkResponse, MediaIdsRequest } from '../../models/common';
import {
  BatchUploadResponse,
  TaggingJobQueuedResponse,
  UrlIngestRequest,
} from '../../models/uploads';
import {
  LibraryClassificationFeedbackBulkCreate,
  LibraryClassificationFeedbackCreate,
  LibraryClassificationFeedbackRead,
  LibraryClassificationSuggestionResponse,
} from '../../models/processing';
import { CharacterSuggestion, MetadataListScope, SeriesSuggestion } from '../../models/tags';
import { MediaTimeline } from '../../models/timeline';
import { normalizeMetadataNameForSubmission } from '../../utils/media-display.utils';

export interface MediaListParams {
  state?: MediaListState;
  album_id?: string;
  sort_by?: 'captured_at' | 'uploaded_at' | 'filename' | 'file_size';
  sort_order?: 'asc' | 'desc';
  after?: string;
  page_size?: number;
  include_total?: boolean;
}

export interface MediaSearchParams {
  state?: MediaListState;
  album_id?: string;
  tag?: string[];
  character_name?: string[];
  series_name?: string[];
  exclude_tag?: string[];
  mode?: TagFilterMode;
  character_mode?: TagFilterMode;
  series_mode?: TagFilterMode;
  nsfw?: NsfwFilter;
  sensitive?: SensitiveFilter;
  status?: string;
  favorited?: boolean;
  media_type?: string[];
  sort_by?: 'captured_at' | 'uploaded_at' | 'filename' | 'file_size';
  sort_order?: 'asc' | 'desc';
  after?: string;
  page_size?: number;
  ocr_text?: string;
  include_total?: boolean;
  captured_year?: number;
  captured_month?: number;
  captured_day?: number;
  captured_after?: string;
  captured_before?: string;
  captured_before_year?: number;
  uploaded_year?: number;
  uploaded_month?: number;
  uploaded_day?: number;
  uploaded_after?: string;
  uploaded_before?: string;
  uploaded_before_year?: number;
}

export interface UploadParams {
  album_id?: string;
  tags?: string[];
  captured_at?: string;
  captured_at_values?: string[];
  idempotencyKey?: string;
}

@Injectable({ providedIn: 'root' })
export class MediaClientService {
  private readonly http = inject(HttpClient);
  private readonly base = inject(API_BASE_URL);

  list(p: MediaListParams = {}): Observable<MediaCursorPage> {
    let params = new HttpParams();
    if (p.state != null) params = params.set('state', p.state);
    if (p.album_id != null) params = params.set('album_id', p.album_id);
    if (p.sort_by != null) params = params.set('sort_by', p.sort_by);
    if (p.sort_order != null) params = params.set('sort_order', p.sort_order);
    if (p.after != null) params = params.set('after', p.after);
    if (p.page_size != null) params = params.set('page_size', p.page_size);
    if (p.include_total != null) params = params.set('include_total', p.include_total);
    return this.http.get<MediaCursorPage>(`${this.base}/api/v1/media`, { params });
  }

  search(p: MediaSearchParams = {}): Observable<MediaCursorPage> {
    let params = new HttpParams();
    if (p.state != null) params = params.set('state', p.state);
    if (p.album_id != null) params = params.set('album_id', p.album_id);
    if (p.tag) p.tag.forEach((t) => (params = params.append('tag', normalizeMetadataValue(t))));
    if (p.character_name)
      p.character_name.forEach(
        (t) => (params = params.append('character_name', normalizeEntityValue(t))),
      );
    if (p.series_name)
      p.series_name.forEach(
        (t) => (params = params.append('series_name', normalizeEntityValue(t))),
      );
    if (p.exclude_tag)
      p.exclude_tag.forEach(
        (t) => (params = params.append('exclude_tag', normalizeMetadataValue(t))),
      );
    if (p.mode != null) params = params.set('mode', p.mode);
    if (p.character_mode != null) params = params.set('character_mode', p.character_mode);
    if (p.series_mode != null) params = params.set('series_mode', p.series_mode);
    if (p.nsfw != null) params = params.set('nsfw', p.nsfw);
    if (p.sensitive != null) params = params.set('sensitive', p.sensitive);
    if (p.status != null) params = params.set('status', p.status);
    if (p.favorited != null) params = params.set('favorited', p.favorited);
    if (p.media_type) p.media_type.forEach((t) => (params = params.append('media_type', t)));
    if (p.sort_by != null) params = params.set('sort_by', p.sort_by);
    if (p.sort_order != null) params = params.set('sort_order', p.sort_order);
    if (p.after != null) params = params.set('after', p.after);
    if (p.page_size != null) params = params.set('page_size', p.page_size);
    if (p.ocr_text != null) params = params.set('ocr_text', p.ocr_text);
    if (p.include_total != null) params = params.set('include_total', p.include_total);
    if (p.captured_year != null) params = params.set('captured_year', p.captured_year);
    if (p.captured_month != null) params = params.set('captured_month', p.captured_month);
    if (p.captured_day != null) params = params.set('captured_day', p.captured_day);
    if (p.captured_after != null) params = params.set('captured_after', p.captured_after);
    if (p.captured_before != null) params = params.set('captured_before', p.captured_before);
    if (p.captured_before_year != null)
      params = params.set('captured_before_year', p.captured_before_year);
    if (p.uploaded_year != null) params = params.set('uploaded_year', p.uploaded_year);
    if (p.uploaded_month != null) params = params.set('uploaded_month', p.uploaded_month);
    if (p.uploaded_day != null) params = params.set('uploaded_day', p.uploaded_day);
    if (p.uploaded_after != null) params = params.set('uploaded_after', p.uploaded_after);
    if (p.uploaded_before != null) params = params.set('uploaded_before', p.uploaded_before);
    if (p.uploaded_before_year != null)
      params = params.set('uploaded_before_year', p.uploaded_before_year);
    return this.http.get<MediaCursorPage>(`${this.base}/api/v1/media/search`, { params });
  }

  upload(files: File[], p: UploadParams = {}): Observable<HttpEvent<BatchUploadResponse>> {
    const form = new FormData();
    files.forEach((f) => form.append('files', f));
    if (p.album_id != null) form.append('album_id', p.album_id);
    if (p.tags) p.tags.forEach((t) => form.append('tags', normalizeMetadataValue(t)));
    if (p.captured_at != null) form.append('captured_at', p.captured_at);
    if (p.captured_at_values)
      p.captured_at_values.forEach((v) => form.append('captured_at_values', v));
    const headers: Record<string, string> = {};
    if (p.idempotencyKey) headers['Idempotency-Key'] = p.idempotencyKey;
    return this.http.post<BatchUploadResponse>(`${this.base}/api/v1/media`, form, {
      headers,
      reportProgress: true,
      observe: 'events',
    });
  }

  ingestUrl(body: UrlIngestRequest): Observable<BatchUploadResponse> {
    return this.http.post<BatchUploadResponse>(`${this.base}/api/v1/media/ingest-url`, body);
  }

  batchUpdate(body: MediaBatchUpdate): Observable<BulkResult> {
    return this.http.patch<BulkResult>(`${this.base}/api/v1/media`, body);
  }

  batchUpdateEntities(body: MediaEntityBatchUpdate): Observable<BulkResult> {
    return this.http.patch<BulkResult>(`${this.base}/api/v1/media/entities`, {
      ...body,
      character_names: body.character_names?.map((name) => normalizeEntityValue(name)).filter((name) => !!name),
      series_names: body.series_names?.map((name) => normalizeEntityValue(name)).filter((name) => !!name),
    });
  }

  batchUpdateAnnotations(body: MediaAnnotationBatchUpdate): Observable<BulkResult> {
    return this.http.patch<BulkResult>(`${this.base}/api/v1/media/annotations`, {
      media_ids: body.media_ids,
      add_tags: body.add_tags?.map((tag) => normalizeMetadataValue(tag)).filter((tag) => !!tag) ?? [],
      remove_tags: body.remove_tags?.map((tag) => normalizeMetadataValue(tag)).filter((tag) => !!tag) ?? [],
      add_character_names: body.add_character_names?.map((name) => normalizeEntityValue(name)).filter((name) => !!name) ?? [],
      remove_character_names: body.remove_character_names?.map((name) => normalizeEntityValue(name)).filter((name) => !!name) ?? [],
      add_series_names: body.add_series_names?.map((name) => normalizeEntityValue(name)).filter((name) => !!name) ?? [],
      remove_series_names: body.remove_series_names?.map((name) => normalizeEntityValue(name)).filter((name) => !!name) ?? [],
    });
  }

  batchDelete(body: MediaIdsRequest): Observable<BulkResult> {
    return this.http.post<BulkResult>(`${this.base}/api/v1/media/actions/delete`, body);
  }

  batchPurge(body: MediaIdsRequest): Observable<BulkResult> {
    return this.http.post<BulkResult>(`${this.base}/api/v1/media/actions/purge`, body);
  }

  emptyTrash(): Observable<void> {
    return this.http.post<void>(`${this.base}/api/v1/media/actions/empty-trash`, null);
  }

  download(body: MediaIdsRequest): Observable<Blob> {
    return this.http.post(`${this.base}/api/v1/media/download`, body, {
      responseType: 'blob',
    });
  }

  createDownloadLink(body: MediaIdsRequest): Observable<DownloadLinkResponse> {
    return this.http.post<DownloadLinkResponse>(`${this.base}/api/v1/media/download-links`, body);
  }

  /** Absolute URL for a path returned by the API (e.g. a download link). */
  apiUrl(path: string): string {
    return `${this.base}${path}`;
  }

  getTimeline(
    p: Omit<
      MediaSearchParams,
      | 'after'
      | 'page_size'
      | 'include_total'
      | 'captured_year'
      | 'captured_month'
      | 'captured_day'
      | 'captured_after'
      | 'captured_before'
      | 'captured_before_year'
      | 'uploaded_year'
      | 'uploaded_month'
      | 'uploaded_day'
      | 'uploaded_after'
      | 'uploaded_before'
      | 'uploaded_before_year'
    > = {},
  ): Observable<MediaTimeline> {
    let params = new HttpParams();
    if (p.state != null) params = params.set('state', p.state);
    if (p.album_id != null) params = params.set('album_id', p.album_id);
    if (p.tag) p.tag.forEach((t) => (params = params.append('tag', normalizeMetadataValue(t))));
    if (p.character_name)
      p.character_name.forEach(
        (t) => (params = params.append('character_name', normalizeEntityValue(t))),
      );
    if (p.series_name)
      p.series_name.forEach(
        (t) => (params = params.append('series_name', normalizeEntityValue(t))),
      );
    if (p.exclude_tag)
      p.exclude_tag.forEach(
        (t) => (params = params.append('exclude_tag', normalizeMetadataValue(t))),
      );
    if (p.mode != null) params = params.set('mode', p.mode);
    if (p.character_mode != null) params = params.set('character_mode', p.character_mode);
    if (p.series_mode != null) params = params.set('series_mode', p.series_mode);
    if (p.nsfw != null) params = params.set('nsfw', p.nsfw);
    if (p.sensitive != null) params = params.set('sensitive', p.sensitive);
    if (p.status != null) params = params.set('status', p.status);
    if (p.favorited != null) params = params.set('favorited', p.favorited);
    if (p.media_type) p.media_type.forEach((t) => (params = params.append('media_type', t)));
    if (p.ocr_text != null) params = params.set('ocr_text', p.ocr_text);
    return this.http.get<MediaTimeline>(`${this.base}/api/v1/media/timeline`, { params });
  }

  getCharacterSuggestions(q: string, limit = 20, scope?: MetadataListScope): Observable<CharacterSuggestion[]> {
    let params = new HttpParams().set('q', normalizeEntityValue(q)).set('limit', limit);
    if (scope != null) params = params.set('scope', scope);
    return this.http.get<CharacterSuggestion[]>(
      `${this.base}/api/v1/media/character-suggestions`,
      { params },
    );
  }

  getSeriesSuggestions(q: string, limit = 20, scope?: MetadataListScope): Observable<SeriesSuggestion[]> {
    let params = new HttpParams().set('q', normalizeEntityValue(q)).set('limit', limit);
    if (scope != null) params = params.set('scope', scope);
    return this.http.get<SeriesSuggestion[]>(
      `${this.base}/api/v1/media/series-suggestions`,
      { params },
    );
  }

  recordLibraryClassificationFeedback(
    body: LibraryClassificationFeedbackCreate,
  ): Observable<LibraryClassificationFeedbackRead> {
    return this.http.post<LibraryClassificationFeedbackRead>(
      `${this.base}/api/v1/media/library-classification-feedback`,
      body,
    );
  }

  recordLibraryClassificationFeedbackBulk(
    body: LibraryClassificationFeedbackBulkCreate,
  ): Observable<BulkResult> {
    return this.http.post<BulkResult>(
      `${this.base}/api/v1/media/library-classification-feedback/bulk`,
      body,
    );
  }

  getLibraryClassificationSuggestions(id: string): Observable<LibraryClassificationSuggestionResponse> {
    return this.http.get<LibraryClassificationSuggestionResponse>(
      `${this.base}/api/v1/media/${id}/library-classification-suggestions`,
    );
  }

  get(id: string): Observable<MediaDetail> {
    return this.http.get<MediaDetail>(`${this.base}/api/v1/media/${id}`);
  }

  getSimilar(id: string, after: string | null = null): Observable<SimilarMediaPage> {
    const params = after ? new HttpParams().set('after', after) : undefined;
    return this.http.get<SimilarMediaPage>(`${this.base}/api/v1/media/${id}/similar`, { params });
  }

  update(id: string, body: MediaUpdate): Observable<MediaDetail> {
    return this.http.patch<MediaDetail>(`${this.base}/api/v1/media/${id}`, normalizeMediaUpdate(body));
  }

  delete(id: string): Observable<void> {
    return this.http.delete<void>(`${this.base}/api/v1/media/${id}`);
  }

  restore(id: string): Observable<void> {
    return this.http.post<void>(`${this.base}/api/v1/media/${id}/restore`, null);
  }

  purge(id: string): Observable<void> {
    return this.http.delete<void>(`${this.base}/api/v1/media/${id}/purge`);
  }

  queueTaggingJob(id: string): Observable<TaggingJobQueuedResponse> {
    return this.http.post<TaggingJobQueuedResponse>(
      `${this.base}/api/v1/media/${id}/tagging-jobs`,
      null,
    );
  }

  batchQueueTaggingJobs(body: MediaIdsRequest): Observable<TaggingJobQueuedResponse> {
    return this.http.post<TaggingJobQueuedResponse>(
      `${this.base}/api/v1/media/tagging-jobs`,
      body,
    );
  }

  getFile(id: string): Observable<Blob> {
    return this.http.get(`${this.base}/api/v1/media/${id}/file`, { responseType: 'blob' });
  }

  getThumbnail(id: string): Observable<Blob> {
    return this.http.get(`${this.base}/api/v1/media/${id}/thumbnail`, { responseType: 'blob' });
  }

  getPoster(id: string): Observable<Blob> {
    return this.http.get(`${this.base}/api/v1/media/${id}/poster`, { responseType: 'blob' });
  }
}

function normalizeMetadataValue(value: string): string {
  return normalizeMetadataNameForSubmission(value) || value.trim();
}

function normalizeEntityValue(value: string): string {
  return value.trim();
}

function normalizeMediaUpdate(body: MediaUpdate): MediaUpdate {
  return {
    ...body,
    tags: body.tags?.map((tag) => normalizeMetadataValue(tag)),
    entities: body.entities?.map((entity) => ({
      ...entity,
      name: normalizeEntityValue(entity.name),
    })),
  };
}
