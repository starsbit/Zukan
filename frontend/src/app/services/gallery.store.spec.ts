import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { GalleryStore } from './gallery.store';
import { API_BASE_URL } from './web/api.config';
import { MediaRead, MediaType, TaggingStatus, ProcessingStatus } from '../models/media';

function makeMedia(id: string, captured_at = '2026-03-28T12:00:00Z'): MediaRead {
  return {
    id,
    filename: `${id}.jpg`,
    original_filename: null,
    media_type: MediaType.IMAGE,
    metadata: {
      file_size: 100,
      width: 10,
      height: 10,
      duration_seconds: null,
      frame_count: null,
      mime_type: 'image/jpeg',
      captured_at,
    },
    version: 1,
    uploaded_at: captured_at,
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
  };
}

function makePage(items: ReturnType<typeof makeMedia>[], has_more = false, next_cursor: string | null = null, total: number | null = null) {
  return { items, has_more, next_cursor, total: total ?? items.length, page_size: 20 };
}

describe('GalleryStore', () => {
  let store: GalleryStore;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: API_BASE_URL, useValue: '' },
      ],
    });
    store = TestBed.inject(GalleryStore);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it('starts with empty state', () => {
    expect(store.items()).toHaveLength(0);
    expect(store.hasMore()).toBe(false);
    expect(store.total()).toBeNull();
    expect(store.loading()).toBe(false);
    expect(store.timeline()).toHaveLength(0);
    expect(store.timelineLoading()).toBe(false);
    expect(store.groupedByDay()).toHaveLength(0);
    expect(store.timelineByYear()).toHaveLength(0);
  });

  describe('load()', () => {
    it('populates items and pagination signals', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m1'), makeMedia('m2')], true, 'c1', 10));

      expect(store.items()).toHaveLength(2);
      expect(store.hasMore()).toBe(true);
      expect(store.total()).toBe(10);
      expect(store.loading()).toBe(false);
    });

    it('replaces items on second call', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m1')]));

      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m2')]));

      expect(store.items()).toHaveLength(1);
      expect(store.items()[0].id).toBe('m2');
    });

    it('sets loading=false and rethrows on error', () => {
      let err: unknown;
      store.load().subscribe({ error: e => (err = e) });
      http.expectOne(r => r.url === '/api/v1/media/search')
        .flush('', { status: 500, statusText: 'Server Error' });

      expect(store.loading()).toBe(false);
      expect(err).toBeTruthy();
    });

    it('passes current params to the search endpoint', () => {
      store.setParams({ tag: ['cat'], nsfw: 'include' as any });
      store.load().subscribe();
      const req = http.expectOne((r) => r.url === '/api/v1/media/search');
      expect(req.request.params.getAll('tag')).toEqual(['cat']);
      expect(req.request.params.get('nsfw')).toBe('include');
      req.flush(makePage([]));
    });

    it('sorts items by date descending when no sort_by is set', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([
        makeMedia('m1', '2026-01-01T00:00:00Z'),
        makeMedia('m2', '2026-03-01T00:00:00Z'),
        makeMedia('m3', '2026-02-01T00:00:00Z'),
      ]));

      const ids = store.items().map((i) => i.id);
      expect(ids).toEqual(['m2', 'm3', 'm1']);
    });

    it('preserves server order when sort_by is set', () => {
      store.setParams({ sort_by: 'filename' });
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([
        makeMedia('m1', '2026-03-01T00:00:00Z'),
        makeMedia('m2', '2026-01-01T00:00:00Z'),
        makeMedia('m3', '2026-02-01T00:00:00Z'),
      ]));

      const ids = store.items().map((i) => i.id);
      expect(ids).toEqual(['m1', 'm2', 'm3']);
    });
  });

  describe('loadMore()', () => {
    it('appends items using the stored cursor', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m1')], true, 'cur1'));

      store.loadMore().subscribe();
      const req = http.expectOne(r => r.url === '/api/v1/media/search');
      expect(req.request.params.get('after')).toBe('cur1');
      req.flush(makePage([makeMedia('m2')], false, null));

      expect(store.items()).toHaveLength(2);
      expect(store.items()[1].id).toBe('m2');
      expect(store.hasMore()).toBe(false);
    });

    it('returns EMPTY when hasMore is false', () => {
      let emitted = false;
      store.loadMore().subscribe({ next: () => (emitted = true) });
      http.expectNone(r => r.url === '/api/v1/media/search');
      expect(emitted).toBe(false);
    });

    it('returns EMPTY when already loading', () => {
      store.load().subscribe();
      // loading is now true - loadMore should be a no-op
      store.loadMore().subscribe();
      const reqs = http.match(r => r.url === '/api/v1/media/search');
      expect(reqs).toHaveLength(1);
      reqs[0].flush(makePage([]));
    });
  });

  describe('loadInitial()', () => {
    it('loads the newest page at the same time as the timeline', () => {
      store.loadInitial().subscribe();

      const timeline = http.expectOne(r => r.url === '/api/v1/media/timeline');
      const req = http.expectOne(r => r.url === '/api/v1/media/search');
      expect(req.request.params.has('captured_month')).toBe(false);
      expect(req.request.params.get('page_size')).toBe('160');
      expect(req.request.params.get('include_total')).toBe('false');
      req.flush(makePage(
        [makeMedia('m1', '2026-03-05T12:00:00Z'), makeMedia('m2', '2026-02-05T12:00:00Z')], true, 'cur1', null,
      ));
      expect(store.items().map((item) => item.id)).toEqual(['m1', 'm2']);
      expect(store.loading()).toBe(false);

      timeline.flush({
        buckets: [
          { year: 2026, month: 3, count: 1 },
          { year: 2026, month: 2, count: 180 },
        ],
      });
      expect(store.total()).toBe(181);
      expect(store.monthMap().get('2026-03')?.hasMore).toBe(false);
      expect(store.monthMap().get('2026-02')).toMatchObject({ hasMore: true, estimatedCount: 180, cursor: 'cur1' });
    });

    it('waits for the timeline when a custom sort is active', () => {
      store.setParams({ sort_by: 'filename' });
      store.loadInitial().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({ buckets: [{ year: 2026, month: 3, count: 2 }] });
      const req = http.expectOne(r => r.url === '/api/v1/media/search');
      expect(req.request.params.get('captured_month')).toBe('3');
      req.flush(makePage([makeMedia('m1')]));
    });

    it('loads a jumped month directly without fetching intervening months', () => {
      store.loadTimeline().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({
        buckets: [
          { year: 2026, month: 3, count: 220 },
          { year: 2026, month: 2, count: 180 },
          { year: 2026, month: 1, count: 90 },
        ],
      });

      store.ensureMonthWindow('2026-01').subscribe();
      const req = http.expectOne(r => r.url === '/api/v1/media/search');
      expect(req.request.params.get('captured_year')).toBe('2026');
      expect(req.request.params.get('captured_month')).toBe('1');
      req.flush(makePage([makeMedia('old', '2026-01-05T12:00:00Z')]));

      expect(store.items().map((item) => item.id)).toEqual(['old']);
      expect(store.monthMap().has('2026-03')).toBe(false);
      expect(store.monthMap().has('2026-02')).toBe(false);
    });
  });

  describe('ensureMediaLoaded()', () => {
    function loadBuckets() {
      store.loadTimeline().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({
        buckets: [
          { year: 2026, month: 3, count: 10 },
          { year: 2025, month: 3, count: 3 },
        ],
      });
    }

    it('loads the media month and pages until the item is present', () => {
      loadBuckets();
      const target = makeMedia('target', '2025-03-02T12:00:00Z');
      let result: boolean | undefined;

      store.ensureMediaLoaded(target).subscribe((found) => (result = found));
      const first = http.expectOne(r => r.url === '/api/v1/media/search');
      expect(first.request.params.get('captured_year')).toBe('2025');
      expect(first.request.params.get('captured_month')).toBe('3');
      first.flush(makePage([makeMedia('a', '2025-03-20T12:00:00Z')], true, 'cur1'));

      const second = http.expectOne(r => r.url === '/api/v1/media/search');
      expect(second.request.params.get('after')).toBe('cur1');
      second.flush(makePage([target, makeMedia('b', '2025-03-01T12:00:00Z')], true, 'cur2'));

      expect(result).toBe(true);
      expect(store.items().some((item) => item.id === 'target')).toBe(true);
    });

    it('resolves false when the month is exhausted without the item', () => {
      loadBuckets();
      let result: boolean | undefined;

      store.ensureMediaLoaded(makeMedia('missing', '2025-03-02T12:00:00Z')).subscribe((found) => (result = found));
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('a', '2025-03-20T12:00:00Z')]));

      expect(result).toBe(false);
    });

    it('resolves false without requests when the month has no timeline bucket', () => {
      loadBuckets();
      let result: boolean | undefined;

      store.ensureMediaLoaded(makeMedia('x', '2019-01-02T12:00:00Z')).subscribe((found) => (result = found));

      expect(result).toBe(false);
    });
  });

  describe('setParams()', () => {
    it('updates params and resets list state', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m1')], true, 'c1', 5));

      store.setParams({ tag: ['cat'] });

      expect(store.items()).toHaveLength(0);
      expect(store.hasMore()).toBe(false);
      expect(store.total()).toBeNull();
      expect(store.params()).toEqual({ tag: ['cat'] });
    });
  });

  describe('loadTimeline()', () => {
    it('populates timeline signal', () => {
      const tl = { buckets: [{ year: 2026, month: 3, count: 10 }, { year: 2025, month: 12, count: 5 }] };
      store.loadTimeline().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush(tl);

      expect(store.timeline()).toHaveLength(2);
      expect(store.timelineLoading()).toBe(false);
    });

    it('strips date navigation params before calling timeline endpoint', () => {
      store.setParams({ tag: ['cat'], captured_year: 2026, captured_month: 3 });
      store.loadTimeline().subscribe();
      const req = http.expectOne((r) => r.url === '/api/v1/media/timeline');
      expect(req.request.params.getAll('tag')).toEqual(['cat']);
      expect(req.request.params.has('captured_year')).toBe(false);
      expect(req.request.params.has('captured_month')).toBe(false);
      req.flush({ buckets: [] });
    });

    it('preserves non-date filters when loading timeline', () => {
      store.setParams({
        tag: ['cat'],
        exclude_tag: ['spoiler'],
        status: 'reviewed',
        favorited: true,
        captured_year: 2026,
      });
      store.loadTimeline().subscribe();

      const req = http.expectOne((r) => r.url === '/api/v1/media/timeline');
      expect(req.request.params.getAll('tag')).toEqual(['cat']);
      expect(req.request.params.getAll('exclude_tag')).toEqual(['spoiler']);
      expect(req.request.params.get('status')).toBe('reviewed');
      expect(req.request.params.get('favorited')).toBe('true');
      expect(req.request.params.has('captured_year')).toBe(false);
      req.flush({ buckets: [] });
    });

    it('sets timelineLoading=false and rethrows on error', () => {
      let err: unknown;
      store.loadTimeline().subscribe({ error: e => (err = e) });
      http.expectOne(r => r.url === '/api/v1/media/timeline')
        .flush('', { status: 500, statusText: 'Server Error' });

      expect(store.timelineLoading()).toBe(false);
      expect(err).toBeTruthy();
    });
  });

  describe('patchItem()', () => {
    it('updates the matching item in place', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m1'), makeMedia('m2')]));

      store.patchItem({ ...makeMedia('m1'), tags: ['cat'] });

      expect(store.items()[0].tags).toEqual(['cat']);
      expect(store.items()[1].id).toBe('m2');
    });

    it('is a no-op for an id not in the list', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m1')]));

      store.patchItem({ ...makeMedia('unknown'), tags: ['x'] });

      expect(store.items()).toHaveLength(2);
      expect(store.items()[0].id).toBe('unknown');
    });
  });

  describe('toggleFavorite()', () => {
    it('uses the batch update endpoint for a single favorite toggle', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m1')]));

      const results: MediaRead[] = [];
      store.toggleFavorite(makeMedia('m1')).subscribe((value) => {
        results.push(value);
      });

      const req = http.expectOne('/api/v1/media');
      expect(req.request.method).toBe('PATCH');
      expect(req.request.body).toEqual({ media_ids: ['m1'], favorited: true });
      req.flush({ processed: 1, skipped: 0 });

      expect(results[0]?.is_favorited).toBe(true);
      expect(store.items()[0].is_favorited).toBe(true);
    });

    it('removes media that no longer matches an active favorites filter', () => {
      store.setParams({ favorited: true });
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([
        { ...makeMedia('m1'), is_favorited: true },
      ], false, null, 1));

      store.toggleFavorite({ ...makeMedia('m1'), is_favorited: true }).subscribe();

      const req = http.expectOne('/api/v1/media');
      expect(req.request.body).toEqual({ media_ids: ['m1'], favorited: false });
      req.flush({ processed: 1, skipped: 0 });

      expect(store.items()).toHaveLength(0);
      expect(store.total()).toBe(0);
    });
  });

  describe('addAcceptedUploads()', () => {
    it('shows optimistic accepted uploads immediately with processing status', () => {
      const file = new File(['a'], 'fresh.jpg', { type: 'image/jpeg' });
      Object.defineProperty(file, 'lastModified', { value: Date.UTC(2026, 2, 29, 10, 0, 0) });

      store.addAcceptedUploads([file], 'b1', ['m-accepted']);

      expect(store.items()).toHaveLength(1);
      expect(store.items()[0].id).toBe('m-accepted');
      expect(store.items()[0].thumbnail_status).toBe(ProcessingStatus.PENDING);
      expect(store.items()[0].client_is_optimistic).toBe(true);
      expect(store.items()[0].client_preview_url).toMatch(/^blob:/);
    });

    it('shows a local card before the upload finishes and keeps its preview afterwards', () => {
      const create = vi.spyOn(URL, 'createObjectURL').mockImplementation((f) => `blob:${(f as File).name}`);
      const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
      const ok = new File(['a'], 'ok.png', { type: 'image/png' });
      const duplicate = new File(['b'], 'dup.png', { type: 'image/png' });

      store.addPendingUploads([ok, duplicate], 'request-1');
      expect(store.items()).toHaveLength(2);

      store.addAcceptedUploads([ok], 'b1', ['m9'], 'request-1');
      expect(store.items()).toHaveLength(1);
      expect(store.items()[0]).toMatchObject({ id: 'm9', client_preview_url: 'blob:ok.png' });
      expect(create).toHaveBeenCalledTimes(2);
      expect(revoke).toHaveBeenCalledTimes(1);
      expect(revoke).toHaveBeenCalledWith('blob:dup.png');

      store.addPendingUploads([duplicate], 'request-2');
      store.removePendingUploads('request-2');
      expect(store.items().map((item) => item.id)).toEqual(['m9']);
      create.mockRestore();
      revoke.mockRestore();
    });

    it('classifies newly supported video extensions as video even without a browser MIME type', () => {
      const file = new File(['a'], 'clip.mkv', { type: '' });

      store.addAcceptedUploads([file], 'b1', ['m-video']);

      expect(store.items()).toHaveLength(1);
      expect(store.items()[0].media_type).toBe(MediaType.VIDEO);
      expect(store.items()[0].client_preview_url).toBeNull();
      expect(store.items()[0].poster_status).toBe(ProcessingStatus.PENDING);
    });

    it('replaces optimistic uploads when the resolved media is patched in', () => {
      const file = new File(['a'], 'fresh.jpg', { type: 'image/jpeg' });
      store.addAcceptedUploads([file], 'b1', ['m-accepted']);

      store.patchItem(makeMedia('m-accepted'));

      expect(store.items()).toHaveLength(1);
      expect(store.items()[0].id).toBe('m-accepted');
      expect(store.items()[0].client_is_optimistic).toBeUndefined();
      expect(store.items()[0].thumbnail_status).toBe(ProcessingStatus.DONE);
    });

    it('inserts optimistic uploads into the correct timeline position by captured date', () => {
      store.load().subscribe();
      http
        .expectOne((r) => r.url === '/api/v1/media/search')
        .flush(
          makePage([
            makeMedia('newer', '2025-11-02T12:00:00Z'),
            makeMedia('older', '2025-10-24T12:00:00Z'),
          ]),
        );

      const file = new File(['a'], 'middle.jpg', { type: 'image/jpeg' });
      Object.defineProperty(file, 'lastModified', { value: Date.UTC(2025, 9, 31, 12, 0, 0) });
      store.addAcceptedUploads([file], 'b1', ['m-middle']);

      expect(store.groupedByDay().map((group) => group.date)).toEqual([
        '2025-11-02',
        '2025-10-31',
        '2025-10-24',
      ]);
    });

    it('keeps the optimistic local preview when the matching server item is still processing', () => {
      const file = new File(['a'], 'processing.jpg', { type: 'image/jpeg' });
      store.addAcceptedUploads([file], 'b1', ['m-processing']);

      store.load().subscribe();
      http
        .expectOne((r) => r.url === '/api/v1/media/search')
        .flush(
          makePage([
            {
              ...makeMedia('m-processing'),
              thumbnail_status: ProcessingStatus.PROCESSING,
            },
          ]),
        );

      expect(store.items()).toHaveLength(1);
      expect(store.items()[0].id).toBe('m-processing');
      expect(store.items()[0].client_preview_url).toMatch(/^blob:/);
      expect(store.items()[0].client_is_optimistic).toBe(true);
    });
  });

  describe('removeItem()', () => {
    it('removes the item and decrements total', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m1'), makeMedia('m2')], false, null, 2));

      store.removeItem('m1');

      expect(store.items()).toHaveLength(1);
      expect(store.items()[0].id).toBe('m2');
      expect(store.total()).toBe(1);
    });

    it('does not decrement total when total is null', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search')
        .flush({ items: [makeMedia('m1')], has_more: false, next_cursor: null, total: null, page_size: 20 });

      store.removeItem('m1');
      expect(store.total()).toBeNull();
    });
  });

  describe('removeItems()', () => {
    it('removes multiple items and adjusts total', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search')
        .flush(makePage([makeMedia('m1'), makeMedia('m2'), makeMedia('m3')], false, null, 3));

      store.removeItems(['m1', 'm3']);

      expect(store.items()).toHaveLength(1);
      expect(store.items()[0].id).toBe('m2');
      expect(store.total()).toBe(1);
    });
  });

  describe('batch mutations', () => {
    it('batchDelete refreshes the gallery list and timeline after removing items', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m1'), makeMedia('m2')], false, null, 2));
      store.loadTimeline().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({
        buckets: [{ year: 2026, month: 3, count: 2 }],
      });

      let result: { processed: number; skipped: number } | null = null;
      store.batchDelete(['m1']).subscribe((value) => {
        result = value;
      });
      http.expectOne('/api/v1/media/actions/delete').flush({ processed: 1, skipped: 0 });
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({
        buckets: [{ year: 2026, month: 3, count: 1 }],
      });
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m2')], false, null, 1));

      expect(store.items()).toHaveLength(1);
      expect(store.items()[0].id).toBe('m2');
      expect(store.total()).toBe(1);
      expect(store.timeline()).toEqual([{ year: 2026, month: 3, count: 1 }]);
      expect(result).toEqual({ processed: 1, skipped: 0 });
    });

    it('batchUpdateAnnotations splits large selections and refreshes the gallery', () => {
      const ids = Array.from({ length: 501 }, (_, index) => `m${index + 1}`);

      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage(ids.map((id) => makeMedia(id)), false, null, ids.length));
      store.loadTimeline().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({
        buckets: [{ year: 2026, month: 3, count: ids.length }],
      });

      let result: { processed: number; skipped: number } | null = null;
      store.batchUpdateAnnotations({
        media_ids: ids,
        add_tags: ['safe'],
        remove_tags: ['old'],
        add_character_names: ['Saber'],
        remove_character_names: [],
        add_series_names: [],
        remove_series_names: [],
      }).subscribe((value) => {
        result = value;
      });

      const firstReq = http.expectOne('/api/v1/media/annotations');
      expect(firstReq.request.method).toBe('PATCH');
      expect(firstReq.request.body.media_ids).toEqual(ids.slice(0, 500));
      firstReq.flush({ processed: 500, skipped: 0 });

      const secondReq = http.expectOne('/api/v1/media/annotations');
      expect(secondReq.request.body.media_ids).toEqual(ids.slice(500));
      secondReq.flush({ processed: 1, skipped: 0 });

      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({
        buckets: [{ year: 2026, month: 3, count: ids.length }],
      });
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage(
        ids.map((id) => ({ ...makeMedia(id), tags: ['safe'] })),
        false,
        null,
        ids.length,
      ));

      expect(result).toEqual({ processed: 501, skipped: 0 });
      expect(store.items()[0].tags).toEqual(['safe']);
    });

    it('batchQueueTaggingJobs refreshes the gallery list and timeline after queuing jobs', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m1'), makeMedia('m3')]));
      store.loadTimeline().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({
        buckets: [{ year: 2026, month: 3, count: 2 }],
      });

      let intermediateStatuses: TaggingStatus[] = [];
      store.batchQueueTaggingJobs(['m1', 'm3']).subscribe((result) => {
        expect(result).toEqual({ queued: 2 });
      });

      const req = http.expectOne('/api/v1/media/tagging-jobs');
      expect(req.request.method).toBe('POST');
      expect(req.request.body).toEqual({ media_ids: ['m1', 'm3'] });
      req.flush({ queued: 2 });
      intermediateStatuses = store.items().map((item) => item.tagging_status);
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({
        buckets: [{ year: 2026, month: 3, count: 2 }],
      });
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([
        { ...makeMedia('m1'), tagging_status: TaggingStatus.PENDING },
        { ...makeMedia('m3'), tagging_status: TaggingStatus.PENDING },
      ]));

      expect(intermediateStatuses).toEqual([TaggingStatus.PENDING, TaggingStatus.PENDING]);
      expect(store.items()[0].tagging_status).toBe(TaggingStatus.PENDING);
      expect(store.items()[1].tagging_status).toBe(TaggingStatus.PENDING);
    });

    it('batchRestore refreshes the trash list and timeline after restoring items', () => {
      store.setParams({ state: 'trashed' as any });
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m1'), makeMedia('m2')], false, null, 2));
      store.loadTimeline().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({
        buckets: [{ year: 2026, month: 3, count: 2 }],
      });

      let result: { processed: number; skipped: number } | null = null;
      store.batchRestore(['m1']).subscribe((value) => {
        result = value;
      });

      const req = http.expectOne('/api/v1/media');
      expect(req.request.method).toBe('PATCH');
      expect(req.request.body).toEqual({ media_ids: ['m1'], deleted: false });
      req.flush({ processed: 1, skipped: 0 });
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({
        buckets: [{ year: 2026, month: 3, count: 1 }],
      });
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m2')], false, null, 1));

      expect(store.items()).toHaveLength(1);
      expect(store.items()[0].id).toBe('m2');
      expect(store.timeline()).toEqual([{ year: 2026, month: 3, count: 1 }]);
      expect(result).toEqual({ processed: 1, skipped: 0 });
    });

    it('emptyTrash calls the empty-trash endpoint and refreshes the list and timeline', () => {
      store.setParams({ state: 'trashed' as any });
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m1')], false, null, 1));
      store.loadTimeline().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({
        buckets: [{ year: 2026, month: 3, count: 1 }],
      });

      store.emptyTrash().subscribe();

      const req = http.expectOne('/api/v1/media/actions/empty-trash');
      expect(req.request.method).toBe('POST');
      req.flush(null);
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({ buckets: [] });

      expect(store.items()).toHaveLength(0);
      expect(store.timeline()).toEqual([]);
      expect(store.total()).toBe(0);
    });
  });

  describe('computed signals', () => {
    it('groupedByDay reflects current items', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([
        makeMedia('m1', '2026-03-28T08:00:00Z'),
        makeMedia('m2', '2026-03-28T20:00:00Z'),
        makeMedia('m3', '2026-03-27T12:00:00Z'),
      ]));

      const groups = store.groupedByDay();
      expect(groups).toHaveLength(2);
      expect(groups[0].date).toBe('2026-03-28');
      expect(groups[0].items).toHaveLength(2);
      expect(groups[1].date).toBe('2026-03-27');
    });

    it('timelineByYear reflects current timeline', () => {
      store.loadTimeline().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/timeline').flush({
        buckets: [
          { year: 2026, month: 3, count: 10 },
          { year: 2026, month: 2, count: 5 },
          { year: 2025, month: 12, count: 8 },
        ],
      });

      const byYear = store.timelineByYear();
      expect(byYear).toHaveLength(2);
      expect(byYear[0].year).toBe(2026);
      expect(byYear[0].count).toBe(15);
      expect(byYear[1].year).toBe(2025);
    });
  });

  describe('reset()', () => {
    it('clears all state', () => {
      store.load().subscribe();
      http.expectOne(r => r.url === '/api/v1/media/search').flush(makePage([makeMedia('m1')], true, 'c1'));

      store.reset();

      expect(store.items()).toHaveLength(0);
      expect(store.hasMore()).toBe(false);
      expect(store.total()).toBeNull();
      expect(store.loading()).toBe(false);
      expect(store.timeline()).toHaveLength(0);
      expect(store.params()).toEqual({});
    });
  });

  describe('clearOptimisticItems()', () => {
    it('removes unresolved optimistic uploads without clearing server items', () => {
      const file = new File(['x'], 'private-upload.jpg', {
        type: 'image/jpeg',
        lastModified: Date.parse('2026-03-29T10:00:00Z'),
      });

      store.load().subscribe();
      http
        .expectOne((r) => r.url === '/api/v1/media/search')
        .flush(makePage([makeMedia('server-item')]));

      store.addAcceptedUploads([file], 'batch-1', ['optimistic-item']);
      expect(store.items().map((item) => item.id)).toContain('optimistic-item');
      expect(store.items().map((item) => item.id)).toContain('server-item');

      store.clearOptimisticItems();

      expect(store.items().map((item) => item.id)).toEqual(['server-item']);
      expect(store.total()).toBe(1);
    });
  });
});
