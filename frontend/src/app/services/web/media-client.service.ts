import { inject, Injectable } from '@angular/core';
import { HttpClient, HttpEvent, HttpParams } from '@angular/common/http';
import { concatMap, from, Observable, reduce } from 'rxjs';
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
import { CharacterSuggestion, SeriesSuggestion } from '../../models/tags';
import { MediaTimeline } from '../../models/timeline';
import { LookalikeGroupPage, LookalikeKeepResult, StackRead } from '../../models/lookalikes';
import { normalizeMetadataNameForSubmission } from '../../utils/media-display.utils';

const BULK_CHUNK_SIZE = 500;

function chunkIds(ids: string[]): string[][] {
  const chunks: string[][] = [];
  for (let index = 0; index < ids.length; index += BULK_CHUNK_SIZE) {
    chunks.push(ids.slice(index, index + BULK_CHUNK_SIZE));
  }
  return chunks;
}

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

export type MediaTimelineParams = Omit<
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
>;

export interface UploadParams {
  album_id?: string;
  tags?: string[];
  captured_at?: string;
  captured_at_values?: string[];
  idempotencyKey?: string;
}

const LIST_SCALAR_KEYS: readonly (keyof MediaListParams)[] = [
  'state',
  'album_id',
  'sort_by',
  'sort_order',
  'after',
  'page_size',
  'include_total',
];

const TIMELINE_SCALAR_KEYS: readonly (keyof MediaTimelineParams)[] = [
  'state',
  'album_id',
  'mode',
  'character_mode',
  'series_mode',
  'nsfw',
  'sensitive',
  'status',
  'favorited',
  'ocr_text',
];

const SEARCH_SCALAR_KEYS: readonly (keyof MediaSearchParams)[] = [
  ...TIMELINE_SCALAR_KEYS,
  'sort_by',
  'sort_order',
  'after',
  'page_size',
  'include_total',
  'captured_year',
  'captured_month',
  'captured_day',
  'captured_after',
  'captured_before',
  'captured_before_year',
  'uploaded_year',
  'uploaded_month',
  'uploaded_day',
  'uploaded_after',
  'uploaded_before',
  'uploaded_before_year',
];

const ARRAY_QUERY_FIELDS: ReadonlyArray<{
  key: 'tag' | 'character_name' | 'series_name' | 'exclude_tag' | 'media_type';
  normalize?: (value: string) => string;
}> = [
  { key: 'tag', normalize: normalizeMetadataValue },
  { key: 'character_name', normalize: normalizeEntityValue },
  { key: 'series_name', normalize: normalizeEntityValue },
  { key: 'exclude_tag', normalize: normalizeMetadataValue },
  { key: 'media_type' },
];

@Injectable({ providedIn: 'root' })
export class MediaClientService {
  private readonly http = inject(HttpClient);
  private readonly base = inject(API_BASE_URL);

  list(p: MediaListParams = {}): Observable<MediaCursorPage> {
    const params = buildMediaQueryParams(p, LIST_SCALAR_KEYS, false);
    return this.http.get<MediaCursorPage>(`${this.base}/api/v1/media`, { params });
  }

  search(p: MediaSearchParams = {}): Observable<MediaCursorPage> {
    const params = buildMediaQueryParams(p, SEARCH_SCALAR_KEYS, true);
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
    return this.inChunks(body, (chunk) =>
      this.http.patch<BulkResult>(`${this.base}/api/v1/media`, chunk),
    );
  }

  batchUpdateEntities(body: MediaEntityBatchUpdate): Observable<BulkResult> {
    return this.http.patch<BulkResult>(`${this.base}/api/v1/media/entities`, {
      ...body,
      character_names: normalizeNonEmpty(body.character_names, normalizeEntityValue),
      series_names: normalizeNonEmpty(body.series_names, normalizeEntityValue),
    });
  }

  batchUpdateAnnotations(body: MediaAnnotationBatchUpdate): Observable<BulkResult> {
    return this.http.patch<BulkResult>(`${this.base}/api/v1/media/annotations`, {
      media_ids: body.media_ids,
      add_tags: normalizeNonEmpty(body.add_tags, normalizeMetadataValue) ?? [],
      remove_tags: normalizeNonEmpty(body.remove_tags, normalizeMetadataValue) ?? [],
      add_character_names: normalizeNonEmpty(body.add_character_names, normalizeEntityValue) ?? [],
      remove_character_names:
        normalizeNonEmpty(body.remove_character_names, normalizeEntityValue) ?? [],
      add_series_names: normalizeNonEmpty(body.add_series_names, normalizeEntityValue) ?? [],
      remove_series_names: normalizeNonEmpty(body.remove_series_names, normalizeEntityValue) ?? [],
    });
  }

  batchDelete(body: MediaIdsRequest): Observable<BulkResult> {
    return this.inChunks(body, (chunk) =>
      this.http.post<BulkResult>(`${this.base}/api/v1/media/actions/delete`, chunk),
    );
  }

  batchPurge(body: MediaIdsRequest): Observable<BulkResult> {
    return this.inChunks(body, (chunk) =>
      this.http.post<BulkResult>(`${this.base}/api/v1/media/actions/purge`, chunk),
    );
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

  getTimeline(p: MediaTimelineParams = {}): Observable<MediaTimeline> {
    const params = buildMediaQueryParams(p, TIMELINE_SCALAR_KEYS, true);
    return this.http.get<MediaTimeline>(`${this.base}/api/v1/media/timeline`, { params });
  }

  getCharacterSuggestions(
    q: string,
    limit = 20,
  ): Observable<CharacterSuggestion[]> {
    return this.getEntitySuggestions<CharacterSuggestion>(
      'character-suggestions',
      q,
      limit,
    );
  }

  getSeriesSuggestions(
    q: string,
    limit = 20,
  ): Observable<SeriesSuggestion[]> {
    return this.getEntitySuggestions<SeriesSuggestion>('series-suggestions', q, limit);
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

  getLookalikes(offset = 0, limit = 20, maxDistance?: number): Observable<LookalikeGroupPage> {
    let params = new HttpParams().set('offset', offset).set('limit', limit);
    if (maxDistance != null) params = params.set('max_distance', maxDistance);
    return this.http.get<LookalikeGroupPage>(`${this.base}/api/v1/media/lookalikes`, { params });
  }

  keepLookalikes(keepIds: string[], trashIds: string[]): Observable<LookalikeKeepResult> {
    return this.http.post<LookalikeKeepResult>(`${this.base}/api/v1/media/lookalikes/keep`, {
      keep_ids: keepIds,
      trash_ids: trashIds,
    });
  }

  ignoreLookalikes(mediaIds: string[]): Observable<BulkResult> {
    return this.http.post<BulkResult>(`${this.base}/api/v1/media/lookalikes/ignore`, {
      media_ids: mediaIds,
    });
  }

  createStack(coverId: string, mediaIds: string[]): Observable<StackRead> {
    return this.http.post<StackRead>(`${this.base}/api/v1/media/stacks`, {
      cover_id: coverId,
      media_ids: mediaIds,
    });
  }

  getStack(id: string): Observable<StackRead> {
    return this.http.get<StackRead>(`${this.base}/api/v1/media/${id}/stack`);
  }

  unstack(id: string): Observable<BulkResult> {
    return this.http.delete<BulkResult>(`${this.base}/api/v1/media/${id}/stack`);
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
    if (body.media_ids.length <= BULK_CHUNK_SIZE) {
      return this.http.post<TaggingJobQueuedResponse>(`${this.base}/api/v1/media/tagging-jobs`, body);
    }
    return from(chunkIds(body.media_ids)).pipe(
      concatMap((ids) =>
        this.http.post<TaggingJobQueuedResponse>(`${this.base}/api/v1/media/tagging-jobs`, {
          ...body,
          media_ids: ids,
        }),
      ),
      reduce((acc, result) => ({ queued: acc.queued + result.queued }), { queued: 0 }),
    );
  }

  // The bulk endpoints accept at most BULK_CHUNK_SIZE ids per request (422 above that),
  // so larger selections go out as consecutive requests and the results are summed.
  private inChunks<T extends { media_ids: string[] }>(
    body: T,
    send: (chunk: T) => Observable<BulkResult>,
  ): Observable<BulkResult> {
    if (body.media_ids.length <= BULK_CHUNK_SIZE) {
      return send(body);
    }
    return from(chunkIds(body.media_ids)).pipe(
      concatMap((ids) => send({ ...body, media_ids: ids })),
      reduce(
        (acc, result) => ({
          processed: acc.processed + result.processed,
          skipped: acc.skipped + result.skipped,
        }),
        { processed: 0, skipped: 0 },
      ),
    );
  }

  private getEntitySuggestions<T>(
    endpoint: string,
    q: string,
    limit: number,
  ): Observable<T[]> {
    const params = new HttpParams().set('q', normalizeEntityValue(q)).set('limit', limit);
    return this.http.get<T[]>(`${this.base}/api/v1/media/${endpoint}`, { params });
  }
}

function buildMediaQueryParams<T extends object>(
  source: T,
  scalarKeys: readonly (keyof T)[],
  includeArrayFilters: boolean,
): HttpParams {
  let params = new HttpParams();
  for (const key of scalarKeys) {
    const value = source[key];
    if (value != null) {
      params = params.set(String(key), String(value));
    }
  }

  if (includeArrayFilters) {
    const searchSource = source as MediaSearchParams;
    for (const { key, normalize } of ARRAY_QUERY_FIELDS) {
      const values = searchSource[key];
      if (!values) {
        continue;
      }
      for (const value of values) {
        params = params.append(key, normalize ? normalize(value) : value);
      }
    }
  }
  return params;
}

function normalizeNonEmpty(
  values: string[] | null | undefined,
  normalize: (value: string) => string,
): string[] | undefined {
  return values?.map((value) => normalize(value)).filter(Boolean);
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
