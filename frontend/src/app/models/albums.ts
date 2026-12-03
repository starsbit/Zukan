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
  media_count: number;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface AlbumCreate {
  name: string;
  description?: string | null;
  is_nsfw?: boolean;
}

export interface AlbumUpdate {
  name?: string | null;
  description?: string | null;
  cover_media_id?: string | null;
  is_nsfw?: boolean | null;
  version?: number | null;
}

export type AlbumListResponse = CursorPage<AlbumRead> & { total: number };
