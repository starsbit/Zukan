import {
  MediaDetail,
  MediaRead,
  MediaType,
  MediaUpdate,
  ProcessingStatus,
  RelatedMediaRead,
} from '../../../models/media';
import { MediaEntityType } from '../../../models/relations';
import {
  formatConfidence,
  formatDateTime,
  formatDimensions,
  formatDuration,
  formatFileSize,
  formatMetadataName,
  formatMediaType,
  formatProcessingStatus,
  humanizeBackendLabel,
} from '../../../utils/media-display.utils';

export interface InspectorField {
  label: string;
  value: string;
}

export interface MetadataDraft {
  tags: string[];
  characterNames: string[];
  seriesNames: string[];
  ocrTextOverride: string;
  nsfwOverride: boolean | null;
  sensitiveOverride: boolean | null;
}

export interface EntityDisplayItem {
  name: string;
  label: string;
  details: string;
}

export interface ExternalRefDisplayItem {
  label: string;
  value: string;
  url: string | null;
}

export const CLASSIFICATION_OVERRIDE_OPTIONS: ReadonlyArray<{
  label: string;
  value: boolean | null;
}> = [
  { label: 'Automatic', value: null },
  { label: 'Yes', value: true },
  { label: 'No', value: false },
];

export function createEmptyMetadataDraft(): MetadataDraft {
  return {
    tags: [],
    characterNames: [],
    seriesNames: [],
    ocrTextOverride: '',
    nsfwOverride: null,
    sensitiveOverride: null,
  };
}

export function normalizeChipValue(value: string | null | undefined): string | null {
  const normalized = value?.trim() ?? '';
  return normalized ? normalized : null;
}

export function dedupeNames(values: string[]): string[] {
  return Array.from(new Set(values.map((value) => value.trim()).filter(Boolean)));
}

export function buildMetadataDraftFromMedia(media: MediaRead | MediaDetail): MetadataDraft {
  const detail = media as MediaDetail;
  const characterNames = dedupeNames(
    (detail.entities ?? [])
      .filter((entity) => entity.entity_type === MediaEntityType.CHARACTER)
      .map((entity) => entity.name),
  );
  const seriesNames = dedupeNames(
    (detail.entities ?? [])
      .filter((entity) => entity.entity_type === MediaEntityType.SERIES)
      .map((entity) => entity.name),
  );
  return {
    tags: [...media.tags],
    characterNames,
    seriesNames,
    ocrTextOverride: media.ocr_text_override ?? '',
    nsfwOverride: media.is_nsfw_override ?? null,
    sensitiveOverride: media.is_sensitive_override ?? null,
  };
}

export function buildInspectorMetadataFields(media: MediaRead | MediaDetail): InspectorField[] {
  return [
    { label: 'Filename', value: media.filename },
    { label: 'Original filename', value: media.original_filename ?? '' },
    { label: 'Media type', value: formatMediaType(media.media_type) },
    { label: 'MIME type', value: media.metadata.mime_type ?? '' },
    { label: 'Dimensions', value: formatDimensions(media.metadata.width, media.metadata.height) },
    { label: 'File size', value: formatFileSize(media.metadata.file_size) },
    { label: 'Duration', value: formatDuration(media.metadata.duration_seconds) },
    {
      label: 'Frame count',
      value: media.metadata.frame_count == null ? '' : `${media.metadata.frame_count}`,
    },
    { label: 'Captured at', value: formatDateTime(media.metadata.captured_at) },
    { label: 'Added at', value: formatDateTime(media.uploaded_at) },
    { label: 'NSFW', value: media.is_nsfw ? 'Yes' : 'No' },
    { label: 'Sensitive', value: media.is_sensitive ? 'Yes' : 'No' },
    { label: 'Tagging status', value: formatProcessingStatus(media.tagging_status) },
    { label: 'Thumbnail status', value: formatProcessingStatus(media.thumbnail_status) },
    { label: 'Poster status', value: formatProcessingStatus(media.poster_status) },
  ].filter((field) => field.value);
}

export function buildInspectorUploadFields(media: MediaRead | MediaDetail): InspectorField[] {
  return [{ label: 'Uploaded at', value: formatDateTime(media.uploaded_at) }].filter(
    (field) => field.value,
  );
}

export function buildEntityDisplayItems(
  detail: MediaDetail | null,
  entityType: MediaEntityType,
): EntityDisplayItem[] {
  return (detail?.entities ?? [])
    .filter((entity) => entity.entity_type === entityType)
    .map((entity) => ({
      name: entity.name,
      label: formatMetadataName(entity.name),
      details: [
        entity.role ? humanizeBackendLabel(entity.role) : '',
        entity.source ? humanizeBackendLabel(entity.source) : '',
        entity.confidence == null ? '' : `Confidence ${formatConfidence(entity.confidence)}`,
      ]
        .filter(Boolean)
        .join(' • '),
    }));
}

export function buildExternalRefItems(detail: MediaDetail | null): ExternalRefDisplayItem[] {
  return (detail?.external_refs ?? []).map((ref) => ({
    label: humanizeBackendLabel(ref.provider),
    value: ref.external_id ?? ref.url ?? '',
    url: ref.url,
  }));
}

export function buildMediaUpdatePayload(draft: MetadataDraft, version: number): MediaUpdate {
  const ocrTextOverride = draft.ocrTextOverride.trim();
  return {
    tags: [...draft.tags],
    entities: [
      ...draft.characterNames.map((name) => ({
        entity_type: MediaEntityType.CHARACTER,
        name,
      })),
      ...draft.seriesNames.map((name) => ({
        entity_type: MediaEntityType.SERIES,
        name,
      })),
    ],
    ocr_text_override: ocrTextOverride ? ocrTextOverride : null,
    is_nsfw_override: draft.nsfwOverride,
    is_sensitive_override: draft.sensitiveOverride,
    version,
  };
}

export function resolveRelatedPreviewUrls(
  posts: RelatedMediaRead[],
  buildPosterUrl: (id: string, version?: number | null) => string,
  buildThumbnailUrl: (id: string, version?: number | null) => string,
): { urls: Record<string, string>; failed: Record<string, boolean> } {
  const urls: Record<string, string> = {};
  const failed: Record<string, boolean> = {};

  for (const post of posts) {
    if (post.media_type !== MediaType.IMAGE && post.poster_status === ProcessingStatus.DONE) {
      urls[post.id] = buildPosterUrl(post.id, post.version);
    } else if (post.thumbnail_status === ProcessingStatus.DONE) {
      urls[post.id] = buildThumbnailUrl(post.id, post.version);
    } else {
      failed[post.id] = true;
    }
  }

  return { urls, failed };
}
