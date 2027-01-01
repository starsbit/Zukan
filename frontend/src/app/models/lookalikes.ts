import { MediaRead } from './media';

export interface LookalikeGroup {
  key: string;
  items: MediaRead[];
  suggested_keep_id: string;
  same_dimensions: boolean;
  max_distance: number;
}

export interface LookalikeGroupPage {
  total_groups: number;
  total_items: number;
  pending_fingerprints: number;
  offset: number;
  limit: number;
  groups: LookalikeGroup[];
}

export interface LookalikeKeepResult {
  kept_id: string;
  trashed: number;
  albums_merged: number;
  sources_merged: number;
  favorite_merged: boolean;
}

export interface StackRead {
  cover_id: string;
  items: MediaRead[];
}
