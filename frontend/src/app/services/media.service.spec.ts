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
    favorite_count: 0,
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
    it('sends DELETE /api/v1/media/{id}/purge and evicts cached blob URLs', () => {
      vi.spyOn(URL, 'createObjectURL')
        .mockReturnValueOnce('blob:thumb-m1')
        .mockReturnValueOnce('blob:file-m1');
      const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

      service.getThumbnailUrl('m1').subscribe();
      http.expectOne('/api/v1/media/m1/thumbnail').flush(new Blob(['thumb']));
      service.getCachedFileUrl('m1').subscribe();
      http.expectOne('/api/v1/media/m1/file').flush(new Blob(['file']));

      service.purge('m1').subscribe();
      const req = http.expectOne('/api/v1/media/m1/purge');
      expect(req.request.method).toBe('DELETE');
      req.flush(null, { status: 204, statusText: 'No Content' });

      expect(revoke).toHaveBeenCalledWith('blob:thumb-m1');
      expect(revoke).toHaveBeenCalledWith('blob:file-m1');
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
    it('sends POST /api/v1/media/actions/purge and evicts cached file URLs', () => {
      vi.spyOn(URL, 'createObjectURL')
        .mockReturnValueOnce('blob:file-m1')
        .mockReturnValueOnce('blob:file-m2');
      const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

      service.getCachedFileUrl('m1').subscribe();
      http.expectOne('/api/v1/media/m1/file').flush(new Blob(['img1']));
      service.getCachedFileUrl('m2').subscribe();
      http.expectOne('/api/v1/media/m2/file').flush(new Blob(['img2']));

      service.batchPurge(['m1', 'm2']).subscribe();
      const req = http.expectOne('/api/v1/media/actions/purge');
      expect(req.request.method).toBe('POST');
      expect(req.request.body).toEqual({ media_ids: ['m1', 'm2'] });
      req.flush({ processed: 2, skipped: 0 });

      expect(revoke).toHaveBeenCalledWith('blob:file-m1');
      expect(revoke).toHaveBeenCalledWith('blob:file-m2');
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

  describe('getAvatarUrl()', () => {
    it('keeps the avatar URL out of the thumbnail cache and reuses it', () => {
      const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:http://localhost/avatar');

      let first: string | undefined;
      service.getAvatarUrl('m1').subscribe(url => (first = url));
      http.expectOne('/api/v1/media/m1/thumbnail').flush(new Blob(['img'], { type: 'image/jpeg' }));
      expect(first).toBe('blob:http://localhost/avatar');

      let second: string | undefined;
      service.getAvatarUrl('m1').subscribe(url => (second = url));
      http.expectNone('/api/v1/media/m1/thumbnail');
      expect(second).toBe('blob:http://localhost/avatar');

      // A gallery thumbnail for the same media gets its own URL.
      create.mockReturnValue('blob:http://localhost/thumb');
      let thumb: string | undefined;
      service.getThumbnailUrl('m1').subscribe(url => (thumb = url));
      http.expectOne('/api/v1/media/m1/thumbnail').flush(new Blob(['img'], { type: 'image/jpeg' }));
      expect(thumb).toBe('blob:http://localhost/thumb');
    });

    it('revokes the previous avatar URL when the avatar changes', () => {
      vi.spyOn(URL, 'createObjectURL')
        .mockReturnValueOnce('blob:http://localhost/a1')
        .mockReturnValueOnce('blob:http://localhost/a2');
      const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

      service.getAvatarUrl('m1').subscribe();
      http.expectOne('/api/v1/media/m1/thumbnail').flush(new Blob(['img']));
      expect(revoke).not.toHaveBeenCalled();

      service.getAvatarUrl('m2').subscribe();
      http.expectOne('/api/v1/media/m2/thumbnail').flush(new Blob(['img']));
      expect(revoke).toHaveBeenCalledWith('blob:http://localhost/a1');
    });
  });

  describe('getThumbnailUrl()', () => {
    it('fetches blob and returns object URL', () => {
      const mockUrl = 'blob:http://localhost/thumb1';
      vi.spyOn(URL, 'createObjectURL').mockReturnValue(mockUrl);

      let result: string | undefined;
      service.getThumbnailUrl('m1').subscribe(url => (result = url));
      http.expectOne('/api/v1/media/m1/thumbnail')
        .flush(new Blob(['img'], { type: 'image/jpeg' }));

      expect(result).toBe(mockUrl);
    });

    it('returns cached URL on second call without HTTP request', () => {
      const mockUrl = 'blob:http://localhost/thumb1';
      vi.spyOn(URL, 'createObjectURL').mockReturnValue(mockUrl);

      service.getThumbnailUrl('m1').subscribe();
      http.expectOne('/api/v1/media/m1/thumbnail')
        .flush(new Blob(['img'], { type: 'image/jpeg' }));

      let result: string | undefined;
      service.getThumbnailUrl('m1').subscribe(url => (result = url));
      http.expectNone('/api/v1/media/m1/thumbnail');
      expect(result).toBe(mockUrl);
    });

    it('deduplicates concurrent thumbnail requests for the same media id', () => {
      vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:http://localhost/thumb1');

      let first: string | undefined;
      let second: string | undefined;

      service.getThumbnailUrl('m1').subscribe((url) => (first = url));
      service.getThumbnailUrl('m1').subscribe((url) => (second = url));

      const requests = http.match('/api/v1/media/m1/thumbnail');
      expect(requests).toHaveLength(1);

      requests[0].flush(new Blob(['img'], { type: 'image/jpeg' }));

      expect(first).toBe('blob:http://localhost/thumb1');
      expect(second).toBe('blob:http://localhost/thumb1');
    });
  });

  describe('getPosterUrl()', () => {
    it('fetches blob and returns object URL', () => {
      const mockUrl = 'blob:http://localhost/poster1';
      vi.spyOn(URL, 'createObjectURL').mockReturnValue(mockUrl);

      let result: string | undefined;
      service.getPosterUrl('m1').subscribe(url => (result = url));
      http.expectOne('/api/v1/media/m1/poster')
        .flush(new Blob(['img'], { type: 'image/jpeg' }));

      expect(result).toBe(mockUrl);
    });
  });

  describe('getCachedFileUrl()', () => {
    it('caches file blob URLs and deduplicates concurrent requests', () => {
      vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:http://localhost/file-m1');

      let first: string | undefined;
      let second: string | undefined;
      service.getCachedFileUrl('m1').subscribe((url) => (first = url));
      service.getCachedFileUrl('m1').subscribe((url) => (second = url));

      const requests = http.match('/api/v1/media/m1/file');
      expect(requests).toHaveLength(1);
      requests[0].flush(new Blob(['data'], { type: 'image/jpeg' }));

      expect(first).toBe('blob:http://localhost/file-m1');
      expect(second).toBe('blob:http://localhost/file-m1');

      let cached: string | undefined;
      service.getCachedFileUrl('m1').subscribe((url) => (cached = url));
      http.expectNone('/api/v1/media/m1/file');
      expect(cached).toBe('blob:http://localhost/file-m1');
    });

    it('evicts the least-recently-used file URL beyond 120 entries and revokes on destroy', () => {
      let seq = 0;
      vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:file-${++seq}`);
      const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

      for (let i = 1; i <= 121; i += 1) {
        service.getCachedFileUrl(`m${i}`).subscribe();
        http.expectOne(`/api/v1/media/m${i}/file`).flush(new Blob(['data']));
      }

      expect(revoke).toHaveBeenCalledTimes(1);
      expect(revoke).toHaveBeenCalledWith('blob:file-1');

      service.ngOnDestroy();
      expect(revoke).toHaveBeenCalledTimes(121);
    });

    it('keeps pinned cached file URLs alive across >120 overflow until released', () => {
      let seq = 0;
      vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:file-${++seq}`);
      const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

      let pinnedUrl: string | undefined;
      service.getCachedFileUrl('m1').subscribe((url) => (pinnedUrl = url));
      http.expectOne('/api/v1/media/m1/file').flush(new Blob(['data']));
      expect(pinnedUrl).toBe('blob:file-1');
      service.retainCachedFileUrl(pinnedUrl!);

      for (let i = 2; i <= 122; i += 1) {
        service.getCachedFileUrl(`m${i}`).subscribe();
        http.expectOne(`/api/v1/media/m${i}/file`).flush(new Blob(['data']));
      }

      expect(revoke).toHaveBeenCalledTimes(1);
      expect(revoke).toHaveBeenCalledWith('blob:file-2');
      expect(revoke).not.toHaveBeenCalledWith('blob:file-1');

      service.releaseCachedFileUrl('blob:file-1');
      expect(revoke).toHaveBeenCalledWith('blob:file-1');
    });

    it('invalidateCachedFileUrl evicts the cached entry and triggers a fresh fetch next time', () => {
      vi.spyOn(URL, 'createObjectURL')
        .mockReturnValueOnce('blob:file-old')
        .mockReturnValueOnce('blob:file-new');
      const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

      service.getCachedFileUrl('m1').subscribe();
      http.expectOne('/api/v1/media/m1/file').flush(new Blob(['old']));

      service.invalidateCachedFileUrl('m1');
      expect(revoke).toHaveBeenCalledWith('blob:file-old');

      let refreshedUrl: string | undefined;
      service.getCachedFileUrl('m1').subscribe((url) => (refreshedUrl = url));
      http.expectOne('/api/v1/media/m1/file').flush(new Blob(['new']));
      expect(refreshedUrl).toBe('blob:file-new');
    });
  });

  describe('getFileUrl()', () => {
    it('fetches blob and returns a new object URL each call', () => {
      vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:file-url');

      service.getFileUrl('m1').subscribe();
      http.expectOne('/api/v1/media/m1/file')
        .flush(new Blob(['data'], { type: 'image/jpeg' }));

      service.getFileUrl('m1').subscribe();
      http.expectOne('/api/v1/media/m1/file')
        .flush(new Blob(['data'], { type: 'image/jpeg' }));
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
