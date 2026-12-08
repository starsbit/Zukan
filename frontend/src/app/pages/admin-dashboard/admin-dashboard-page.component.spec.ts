import { signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { HttpErrorResponse, provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting } from '@angular/common/http/testing';
import { provideNoopAnimations } from '@angular/platform-browser/animations';
import { provideRouter } from '@angular/router';
import { Subject, filter, map, of, throwError } from 'rxjs';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AdminEmbeddingBackfillStatus, AdminStatsResponse } from '../../models/admin';
import { ServerEvent, ServerEventType } from '../../models/events';
import { ServerEventsService } from '../../services/server-events.service';
import { AdminClientService } from '../../services/web/admin-client.service';
import { StorageClientService } from '../../services/web/storage-client.service';
import { AdminDashboardPageComponent } from './admin-dashboard-page.component';

const statsResponse: AdminStatsResponse = {
  total_media: 10,
  total_storage_bytes: 2048,
  pending_tagging: 2,
  failed_tagging: 0,
  trashed_media: 1,
};

const runningBackfill: AdminEmbeddingBackfillStatus = {
  batch_id: 'bf-1',
  user_id: 'u1',
  status: 'running',
  total_items: 10,
  queued_items: 5,
  processing_items: 2,
  done_items: 3,
  failed_items: 0,
  started_at: '2026-04-01T10:00:00Z',
  finished_at: null,
  error_summary: null,
  recent_failed_items: [],
};

const doneBackfill: AdminEmbeddingBackfillStatus = {
  ...runningBackfill,
  status: 'done',
  queued_items: 0,
  processing_items: 0,
  done_items: 10,
  finished_at: '2026-04-01T10:01:00Z',
};

function createMockServerEvents(initialConnected = false) {
  const connected = signal(initialConnected);
  const events$ = new Subject<ServerEvent>();
  const reconnected$ = new Subject<void>();
  return {
    connected,
    events$,
    reconnected$,
    on: <T>(type: ServerEventType) =>
      events$.pipe(
        filter((event) => event.type === type),
        map((event) => event.data as unknown as T),
      ),
  };
}

describe('Library maintenance', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('offers library operations without user management', async () => {
    await TestBed.configureTestingModule({
      imports: [AdminDashboardPageComponent],
      providers: [
        provideRouter([]),
        provideHttpClient(),
        provideHttpClientTesting(),
        provideNoopAnimations(),
      ],
    }).compileComponents();
    const fixture = TestBed.createComponent(AdminDashboardPageComponent);
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('Backfill embeddings');
    expect(fixture.nativeElement.textContent).not.toContain('Manage users');
    expect(fixture.nativeElement.textContent).not.toContain('CPU');
    fixture.destroy();
  });

  it('refreshes stats and backfill on debounced SSE events without polling while connected, and survives transient stats errors', async () => {
    vi.useFakeTimers();

    const serverEvents = createMockServerEvents(true);
    const adminClient = {
      getStats: vi
        .fn()
        .mockReturnValueOnce(of(statsResponse))
        .mockReturnValueOnce(
          throwError(
            () => new HttpErrorResponse({ error: { detail: 'Temporary error' }, status: 500 }),
          ),
        )
        .mockReturnValue(of({ ...statsResponse, total_media: 12 })),
      retagAll: vi.fn(),
      startEmbeddingBackfill: vi.fn(() => of({ batch_id: 'bf-1', queued: 10, already_current: 0 })),
      getEmbeddingBackfillStatus: vi
        .fn()
        .mockReturnValueOnce(of(runningBackfill))
        .mockReturnValue(of(doneBackfill)),
    };
    const storageClient = {
      getStatus: vi.fn(() =>
        of({
          root: '/library',
          generated_dir: '.zukan',
          ingest_dir: 'ingest',
          ingest_interval_seconds: 60,
          available: true,
          scanning: false,
          last_scan: null,
          last_ingest: null,
          conflicts: [],
        }),
      ),
    };

    await TestBed.configureTestingModule({
      imports: [AdminDashboardPageComponent],
      providers: [
        provideRouter([]),
        provideHttpClient(),
        provideHttpClientTesting(),
        provideNoopAnimations(),
        { provide: ServerEventsService, useValue: serverEvents },
        { provide: AdminClientService, useValue: adminClient },
        { provide: StorageClientService, useValue: storageClient },
      ],
    }).compileComponents();

    const fixture = TestBed.createComponent(AdminDashboardPageComponent);
    fixture.detectChanges();

    expect(adminClient.getStats).toHaveBeenCalledTimes(1);
    expect(fixture.componentInstance.stats()?.total_media).toBe(10);

    // Start backfill
    fixture.componentInstance.backfill();
    expect(adminClient.getEmbeddingBackfillStatus).toHaveBeenCalledTimes(1);
    expect(fixture.componentInstance.batch()?.status).toBe('running');

    // No periodic polling while SSE is connected
    await vi.advanceTimersByTimeAsync(30_000);
    expect(adminClient.getStats).toHaveBeenCalledTimes(1);
    expect(adminClient.getEmbeddingBackfillStatus).toHaveBeenCalledTimes(1);

    // Burst media.updated + backfill.updated events coalesce over 300ms; transient getStats error does not kill stream
    serverEvents.events$.next({
      type: 'media.updated',
      data: { media_id: 'm1', tagging_status: 'done', version: 2 },
    });
    serverEvents.events$.next({
      type: 'backfill.updated',
      data: { batch_id: 'bf-1', status: 'done', processed: 10, total: 10 },
    });
    await vi.advanceTimersByTimeAsync(299);
    expect(adminClient.getStats).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1);
    expect(adminClient.getStats).toHaveBeenCalledTimes(2);
    expect(fixture.componentInstance.error()).toBe('Temporary error');
    expect(adminClient.getEmbeddingBackfillStatus).toHaveBeenCalledTimes(2);
    expect(fixture.componentInstance.batch()?.status).toBe('done');

    // Subsequent event recovers stats stream after the earlier error
    serverEvents.reconnected$.next();
    expect(adminClient.getStats).toHaveBeenCalledTimes(3);
    expect(fixture.componentInstance.stats()?.total_media).toBe(12);

    fixture.destroy();
  });

  it('uses 15s fallback polling when disconnected and skips ticks while hidden', async () => {
    vi.useFakeTimers();
    const hiddenSpy = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);

    const serverEvents = createMockServerEvents(false);
    const adminClient = {
      getStats: vi.fn(() => of(statsResponse)),
      retagAll: vi.fn(),
      startEmbeddingBackfill: vi.fn(() => of({ batch_id: 'bf-1', queued: 10, already_current: 0 })),
      getEmbeddingBackfillStatus: vi.fn(() => of(runningBackfill)),
    };
    const storageClient = {
      getStatus: vi.fn(() =>
        of({
          root: '/library',
          generated_dir: '.zukan',
          ingest_dir: 'ingest',
          ingest_interval_seconds: 60,
          available: true,
          scanning: false,
          last_scan: null,
          last_ingest: null,
          conflicts: [],
        }),
      ),
    };

    await TestBed.configureTestingModule({
      imports: [AdminDashboardPageComponent],
      providers: [
        provideRouter([]),
        provideHttpClient(),
        provideHttpClientTesting(),
        provideNoopAnimations(),
        { provide: ServerEventsService, useValue: serverEvents },
        { provide: AdminClientService, useValue: adminClient },
        { provide: StorageClientService, useValue: storageClient },
      ],
    }).compileComponents();

    const fixture = TestBed.createComponent(AdminDashboardPageComponent);
    fixture.detectChanges();
    fixture.componentInstance.backfill();

    expect(adminClient.getStats).toHaveBeenCalledTimes(1);
    expect(adminClient.getEmbeddingBackfillStatus).toHaveBeenCalledTimes(1);

    // Hidden skips 15s tick
    await vi.advanceTimersByTimeAsync(15_000);
    expect(adminClient.getStats).toHaveBeenCalledTimes(1);
    expect(adminClient.getEmbeddingBackfillStatus).toHaveBeenCalledTimes(1);

    // Visible executes 15s tick
    hiddenSpy.mockReturnValue(false);
    await vi.advanceTimersByTimeAsync(15_000);
    expect(adminClient.getStats).toHaveBeenCalledTimes(2);
    expect(adminClient.getEmbeddingBackfillStatus).toHaveBeenCalledTimes(2);

    fixture.destroy();
  });
});
