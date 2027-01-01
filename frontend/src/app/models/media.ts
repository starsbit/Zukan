import { CursorPage } from './common';
import { EntityRead, ExternalRefRead, ExternalRefCreate, EntityCreate } from './relations';

export enum MediaType {
  IMAGE = 'image',
  GIF = 'gif',
  VIDEO = 'video',
}

export enum TaggingStatus {
  PENDING = 'pending',
  PROCESSING = 'processing',
  DONE = 'done',
  FAILED = 'failed',
}

export enum ProcessingStatus {
  PENDING = 'pending',
  PROCESSING = 'processing',
  DONE = 'done',
  FAILED = 'failed',
  NOT_APPLICABLE = 'not_applicable',
}

export enum MediaListState {
  ACTIVE = 'active',
  TRASHED = 'trashed',
}

export enum TagFilterMode {
  AND = 'and',
  OR = 'or',
}

export enum NsfwFilter {
  DEFAULT = 'default',
  ONLY = 'only',
  INCLUDE = 'include',
}

export enum SensitiveFilter {
  DEFAULT = 'default',
  ONLY = 'only',
  INCLUDE = 'include',
}

export interface MediaMetadata {
  file_size: number | null;
  width: number | null;
  height: number | null;
  duration_seconds: number | null;
  frame_count: number | null;
  mime_type: string | null;
  captured_at: string;
}

export interface TagWithConfidence {
  name: string;
  category: number;
  category_name: string;
  category_key: string;
  confidence: number;
}

export interface MediaRead {
  id: string;
  file_status?: 'available' | 'missing' | 'changed';
  /** Cover of the look-alike stack this media is stacked under. */
  stack_id?: string | null;
  /** Active variants stacked under this media (0 unless it is a stack cover). */
  stack_count?: number;
  filename: string;
  original_filename: string | null;
  media_type: MediaType;
  metadata: MediaMetadata;
  version: number;
  uploaded_at: string;
  deleted_at: string | null;
  tags: string[];
  ocr_text_override: string | null;
  metadata_review_dismissed?: boolean;
  is_nsfw: boolean;
  is_sensitive?: boolean;
  is_nsfw_override?: boolean | null;
  is_sensitive_override?: boolean | null;
  tagging_status: TaggingStatus;
  tagging_error: string | null;
  thumbnail_status: ProcessingStatus;
  poster_status: ProcessingStatus;
  ocr_text: string | null;
  is_favorited: boolean;
  preview_width?: number | null;
  preview_height?: number | null;
  dominant_color?: string | null;
  has_preview?: boolean;
  client_preview_url?: string | null;
  client_is_optimistic?: boolean;
  client_batch_id?: string | null;
  client_source_filename?: string | null;
}

export interface MediaDetail extends MediaRead {
  tag_details: TagWithConfidence[];
  external_refs: ExternalRefRead[];
  entities: EntityRead[];
  related_posts: RelatedMediaRead[];
}

export interface RelatedMediaRead extends MediaRead {
  similarity: number;
}

export interface SimilarMediaPage {
  items: RelatedMediaRead[];
  next_cursor: string | null;
  has_more: boolean;
  page_size: number;
}

export interface MediaMetadataUpdate {
  captured_at: string | null;
}

export interface MediaUpdate {
  tags?: string[] | null;
  entities?: EntityCreate[] | null;
  metadata?: MediaMetadataUpdate | null;
  deleted?: boolean | null;
  favorited?: boolean | null;
  metadata_review_dismissed?: boolean | null;
  ocr_text_override?: string | null;
  is_nsfw_override?: boolean | null;
  is_sensitive_override?: boolean | null;
  external_refs?: ExternalRefCreate[] | null;
  version?: number | null;
}

export type MediaCursorPage = CursorPage<MediaRead>;

export interface MediaListParams {
  after?: string;
  page_size?: number;
  sort_by?: string;
  sort_order?: 'asc' | 'desc';
  state?: MediaListState;
  tags?: string[];
  tag_mode?: TagFilterMode;
  nsfw_filter?: NsfwFilter;
  sensitive_filter?: SensitiveFilter;
  include_total?: boolean;
  search?: string;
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

export interface MediaBatchUpdate {
  media_ids: string[];
  deleted?: boolean | null;
  favorited?: boolean | null;
  metadata_review_dismissed?: boolean | null;
}

export interface MediaEntityBatchUpdate {
  media_ids: string[];
  character_names?: string[] | null;
  series_names?: string[] | null;
}

export interface MediaAnnotationBatchUpdate {
  media_ids: string[];
  add_tags?: string[];
  remove_tags?: string[];
  add_character_names?: string[];
  remove_character_names?: string[];
  add_series_names?: string[];
  remove_series_names?: string[];
}
