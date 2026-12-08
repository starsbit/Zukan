export interface BatchUpdatedEvent {
  batch_id: string;
  status: string;
}

export interface MediaUpdatedEvent {
  media_id: string;
  tagging_status: string;
  version: number;
}

export interface BackfillUpdatedEvent {
  batch_id: string;
  status: string;
  processed: number;
  total: number;
}

export interface TaggerUpdatedEvent {
  active: string;
  status: 'loading' | 'ready' | 'failed';
  target: string | null;
  error: string | null;
  execution_provider: string | null;
}

export interface StorageUpdatedEvent {
  scanning: boolean;
  available: boolean;
  migration_status: string | null;
}

export type ServerEventType =
  | 'batch.updated'
  | 'media.updated'
  | 'backfill.updated'
  | 'tagger.updated'
  | 'storage.updated';

export interface ServerEventPayloadMap {
  'batch.updated': BatchUpdatedEvent;
  'media.updated': MediaUpdatedEvent;
  'backfill.updated': BackfillUpdatedEvent;
  'tagger.updated': TaggerUpdatedEvent;
  'storage.updated': StorageUpdatedEvent;
}

export type ServerEvent =
  | { type: 'batch.updated'; data: BatchUpdatedEvent }
  | { type: 'media.updated'; data: MediaUpdatedEvent }
  | { type: 'backfill.updated'; data: BackfillUpdatedEvent }
  | { type: 'tagger.updated'; data: TaggerUpdatedEvent }
  | { type: 'storage.updated'; data: StorageUpdatedEvent };

export const SERVER_EVENT_TYPES: readonly ServerEventType[] = [
  'batch.updated',
  'media.updated',
  'backfill.updated',
  'tagger.updated',
  'storage.updated',
];
