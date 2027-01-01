import { CursorPage } from './common';

export interface AlbumPreviewMedia {
  id: string;
}

export interface AlbumRead {
  id: string;
  name: string;
  description: string | null;
  cover_media_id: string | null;
  preview_media: AlbumPreviewMedia[];
  /** Everything in an NSFW album counts as NSFW; hidden from lists when NSFW is hidden. */
  is_nsfw?: boolean;
  /** Saved search of a smart album (GET /media/search parameters); null for normal albums. */
  smart_query?: SmartAlbumQuery | null;
  media_count: number;
  version: number;
  created_at: string;
  updated_at: string;
}

/** The same parameter names as GET /media/search. */
export type SmartAlbumQuery = Record<string, string | string[] | number | boolean>;

export interface AlbumCreate {
  name: string;
  description?: string | null;
  is_nsfw?: boolean;
  smart_query?: SmartAlbumQuery | null;
}

export interface AlbumUpdate {
  name?: string | null;
  description?: string | null;
  cover_media_id?: string | null;
  is_nsfw?: boolean | null;
  smart_query?: SmartAlbumQuery | null;
  version?: number | null;
}

export type AlbumListResponse = CursorPage<AlbumRead> & { total: number };
