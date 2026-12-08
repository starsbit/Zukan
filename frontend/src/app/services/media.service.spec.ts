import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { MediaService } from './media.service';
import { API_BASE_URL } from './web/api.config';
import { MediaType, TaggingStatus, ProcessingStatus } from '../models/media';

function makeMedia(id: string, overrides: Record<string, unknown> = {}) {
  return {
    id,
    filename: `${id}.jpg`,
    original_filename: `${id}.jpg`,
    media_type: MediaType.IMAGE,
    metadata: {
      file_size: 1024,
      width: 100,
      height: 100,
      duration_seconds: null,
      frame_count: null,
      mime_type: 'image/jpeg',
      captured_at: '2026-01-01T00:00:00Z',
    },
    version: 1,
    uploaded_at: '2026-01-01T00:00:00Z',
    deleted_at: null,
    tags: [],
    ocr_text_override: null,
    is_nsfw: false,
    tagging_status: TaggingStatus.DONE,
    tagging_error: null,
    thumbnail_status: ProcessingStatus.DONE,
    poster_status: ProcessingStatus.NOT_APPLICABLE,
    ocr_text: null,
    is_favorited: false,
    ...overrides,
  };
}

describe('MediaService', () => {
  let service: MediaService;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: API_BASE_URL, useValue: '' },
      ],
    });
    service = TestBed.inject(MediaService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    http.verify();
  });

  describe('update()', () => {
    it('sends PATCH /api/v1/media/{id}', () => {
      const updated = { ...makeMedia('m1'), tags: ['cat'], tag_details: [], external_refs: [], entities: [], related_posts: [] };
      let result: unknown;
      service.update('m1', { tags: ['cat'] }).subscribe((res) => (result = res));
      const req = http.expectOne('/api/v1/media/m1');
      expect(req.request.method).toBe('PATCH');
      expect(req.request.body).toEqual({ tags: ['cat'] });
      req.flush(updated);
      expect(result).toEqual(updated);
    });
  });

  describe('delete()', () => {
    it('sends DELETE /api/v1/media/{id}', () => {
      service.delete('m1').subscribe();
      const req = http.expectOne('/api/v1/media/m1');
      expect(req.request.method).toBe('DELETE');
      req.flush(null, { status: 204, statusText: 'No Content' });
    });
  });

  describe('restore()', () => {
    it('sends POST /api/v1/media/{id}/restore', () => {
      service.restore('m1').subscribe();
      const req = http.expectOne('/api/v1/media/m1/restore');
      expect(req.request.method).toBe('POST');
      req.flush(null, { status: 204, statusText: 'No Content' });
    });
  });

  describe('purge()', () => {
    it('sends DELETE /api/v1/media/{id}/purge', () => {
      service.purge('m1').subscribe();
      const req = http.expectOne('/api/v1/media/m1/purge');
      expect(req.request.method).toBe('DELETE');
      req.flush(null, { status: 204, statusText: 'No Content' });
    });
  });

  describe('batchDelete()', () => {
    it('sends POST /api/v1/media/actions/delete', () => {
      service.batchDelete(['m1', 'm3']).subscribe();
      const req = http.expectOne('/api/v1/media/actions/delete');
      expect(req.request.method).toBe('POST');
      expect(req.request.body).toEqual({ media_ids: ['m1', 'm3'] });
      req.flush({ processed: 2, skipped: 0 });
    });
  });

  describe('batchUpdateEntities()', () => {
    it('sends the batch entity payload to the dedicated endpoint', () => {
      service.batchUpdateEntities({ media_ids: ['m1'], character_names: ["Jeanne D'Arc (Fate)"] }).subscribe();

      const req = http.expectOne('/api/v1/media/entities');
      expect(req.request.method).toBe('PATCH');
      expect(req.request.body).toEqual({ media_ids: ['m1'], character_names: ["Jeanne D'Arc (Fate)"] });
      req.flush({ processed: 1, skipped: 0 });
    });
  });

  describe('batchPurge()', () => {
    it('sends POST /api/v1/media/actions/purge', () => {
      service.batchPurge(['m1', 'm2']).subscribe();
      const req = http.expectOne('/api/v1/media/actions/purge');
      expect(req.request.method).toBe('POST');
      expect(req.request.body).toEqual({ media_ids: ['m1', 'm2'] });
      req.flush({ processed: 2, skipped: 0 });
    });
  });

  describe('upload()', () => {
    it('sends POST /api/v1/media with FormData', () => {
      const file = new File(['data'], 'test.jpg', { type: 'image/jpeg' });
      const mock = {
        batch_id: 'b1', batch_url: '/batches/b1', batch_items_url: '/batches/b1/items',
        poll_after_seconds: 1, webhooks_supported: false,
        accepted: 1, duplicates: 0, errors: 0, results: [],
      };

      service.upload([file]).subscribe(res => expect(res).toEqual(mock));
      const req = http.expectOne('/api/v1/media');
      expect(req.request.method).toBe('POST');
      expect(req.request.body).toBeInstanceOf(FormData);
      req.flush(mock);
    });
  });

  describe('download()', () => {
    it('sends POST /api/v1/media/download and returns blob', () => {
      const blob = new Blob(['data'], { type: 'application/zip' });
      service.download(['m1', 'm2']).subscribe(res => expect(res).toBeInstanceOf(Blob));
      const req = http.expectOne('/api/v1/media/download');
      expect(req.request.method).toBe('POST');
      expect(req.request.body).toEqual({ media_ids: ['m1', 'm2'] });
      req.flush(blob);
    });
  });

  describe('createDownloadUrl()', () => {
    it('requests a download link and resolves it to a browser URL', () => {
      let url: string | undefined;
      service.createDownloadUrl(['m1', 'm2']).subscribe(res => (url = res));
      const req = http.expectOne('/api/v1/media/download-links');
      expect(req.request.method).toBe('POST');
      expect(req.request.body).toEqual({ media_ids: ['m1', 'm2'] });
      req.flush({ url: '/api/v1/media/download-links/tok', expires_at: '2026-01-01T00:00:00Z' });
      expect(url).toBe('/api/v1/media/download-links/tok');
    });
  });

  describe('asset URL builders', () => {
    it('builds unversioned and versioned preview, file, thumbnail, and poster URLs', () => {
      expect(service.buildPreviewUrl('m1')).toBe('/api/v1/media/m1/preview');
      expect(service.buildPreviewUrl('m1', 3)).toBe('/api/v1/media/m1/preview?v=3');

      expect(service.buildFileUrl('m1')).toBe('/api/v1/media/m1/file');
      expect(service.buildFileUrl('m1', 4)).toBe('/api/v1/media/m1/file?v=4');

      expect(service.buildThumbnailUrl('m1')).toBe('/api/v1/media/m1/thumbnail');
      expect(service.buildThumbnailUrl('m1', 2)).toBe('/api/v1/media/m1/thumbnail?v=2');

      expect(service.buildPosterUrl('m1')).toBe('/api/v1/media/m1/poster');
      expect(service.buildPosterUrl('m1', 5)).toBe('/api/v1/media/m1/poster?v=5');
    });
  });

  describe('get()', () => {
    it('sends GET /api/v1/media/{id}', () => {
      const detail = { ...makeMedia('m1'), tag_details: [], external_refs: [], entities: [], related_posts: [] };
      service.get('m1').subscribe(res => expect(res).toEqual(detail));
      const req = http.expectOne('/api/v1/media/m1');
      expect(req.request.method).toBe('GET');
      req.flush(detail);
    });
  });

  describe('queueTaggingJob()', () => {
    it('sends POST /api/v1/media/{id}/tagging-jobs', () => {
      const mock = { queued: 1 };
      service.queueTaggingJob('m1').subscribe(res => expect(res).toEqual(mock));
      const req = http.expectOne('/api/v1/media/m1/tagging-jobs');
      expect(req.request.method).toBe('POST');
      req.flush(mock);
    });
  });

  describe('batchQueueTaggingJobs()', () => {
    it('queues tagging through the batch endpoint', () => {
      service.batchQueueTaggingJobs(['m1', 'm2']).subscribe((result) => {
        expect(result).toEqual({ queued: 2 });
      });

      const req = http.expectOne('/api/v1/media/tagging-jobs');
      expect(req.request.method).toBe('POST');
      expect(req.request.body).toEqual({ media_ids: ['m1', 'm2'] });
      req.flush({ queued: 2 });
    });
  });

  describe('getCharacterSuggestions()', () => {
    it('sends GET /api/v1/media/character-suggestions with q', () => {
      const mock = [{ name: 'hatsune_miku', media_count: 5 }];
      service.getCharacterSuggestions('miku').subscribe(res => expect(res).toEqual(mock));
      const req = http.expectOne(r => r.url === '/api/v1/media/character-suggestions');
      expect(req.request.params.get('q')).toBe('miku');
      req.flush(mock);
    });
  });

  describe('getSeriesSuggestions()', () => {
    it('sends GET /api/v1/media/series-suggestions with q', () => {
      const mock = [{ name: 'fate_stay_night', media_count: 5 }];
      service.getSeriesSuggestions('fate').subscribe(res => expect(res).toEqual(mock));
      const req = http.expectOne(r => r.url === '/api/v1/media/series-suggestions');
      expect(req.request.params.get('q')).toBe('fate');
      req.flush(mock);
    });
  });
});
