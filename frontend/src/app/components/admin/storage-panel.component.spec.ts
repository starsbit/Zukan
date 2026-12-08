import { signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { Subject, filter, map } from 'rxjs';
import { describe, it, expect, afterEach, vi } from 'vitest';
import { ServerEvent, ServerEventType } from '../../models/events';
import { ServerEventsService } from '../../services/server-events.service';
import { StoragePanelComponent } from './storage-panel.component';
import { API_BASE_URL } from '../../services/web/api.config';

const status = {
  root: '/library',
  generated_dir: '.zukan',
  ingest_dir: 'ingest',
  ingest_interval_seconds: 60,
  available: true,
  scanning: false,
  last_scan: null,
  last_ingest: null,
  conflicts: [],
};

describe('StoragePanelComponent', () => {
  let http: HttpTestingController;
  function create() {
    TestBed.configureTestingModule({
      imports: [StoragePanelComponent],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: API_BASE_URL, useValue: '' },
      ],
    });
    http = TestBed.inject(HttpTestingController);
    const fixture = TestBed.createComponent(StoragePanelComponent);
    http.expectOne('/api/v1/admin/storage').flush(status);
    fixture.detectChanges();
    return fixture;
  }
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    http.verify();
  });
  it('loads persistent settings and shows unavailable metadata retention', () => {
    const fixture = create();
    fixture.componentInstance.status.set({ ...status, available: false });
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('metadata retained');
    fixture.destroy();
  });
  it('shows the library location without migration controls', () => {
    const fixture = create();
    const text = fixture.nativeElement.textContent as string;
    expect(text).toContain('/library');
    expect(text).toContain('Scan now');
    expect(text).toContain('Ingest now');
    expect(text).toContain('/library/ingest');
    expect(text).not.toContain('Move library');
    expect(text).not.toContain('Validate destination');
    fixture.destroy();
  });
  it('requires acknowledgment and sends only the reviewed maintenance IDs', () => {
    const fixture = create(); const c = fixture.componentInstance;
    c.inspectMaintenance();
    http.expectOne('/api/v1/admin/storage/maintenance').flush({root: '/library', root_identity: 'marker', checked_records: 100,
      items: [{id: 'missing', path: 'lost.jpg', missing_fields: ['filepath'], trashed: false}]});
    c.cleanupMaintenance();
    http.expectNone('/api/v1/admin/storage/maintenance/cleanup');
    c.maintenanceConfirmed = true; c.cleanupMaintenance();
    const request = http.expectOne('/api/v1/admin/storage/maintenance/cleanup');
    expect(request.request.body).toEqual({media_ids: ['missing'], root: '/library', root_identity: 'marker', confirm_permanent_deletion: true});
    request.flush({deleted_ids: ['missing'], repaired_ids: [], skipped_ids: [], file_cleanup_errors: []});
    http.expectOne('/api/v1/admin/storage').flush(status);
    expect(c.maintenanceResult()).toContain('1 records deleted');
    expect(c.maintenance()).toBeNull(); fixture.destroy();
  });

  it('skips storage status polling ticks while the document is hidden', async () => {
    vi.useFakeTimers();
    const hiddenSpy = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);

    const fixture = create();
    await vi.advanceTimersByTimeAsync(15_000);
    http.expectNone('/api/v1/admin/storage');

    hiddenSpy.mockReturnValue(false);
    await vi.advanceTimersByTimeAsync(15_000);
    http.expectOne('/api/v1/admin/storage').flush(status);

    fixture.destroy();
  });

  it('refreshes on debounced storage.updated and reconnected$ events, with zero polling when connected', async () => {
    vi.useFakeTimers();
    const connected = signal(true);
    const events$ = new Subject<ServerEvent>();
    const reconnected$ = new Subject<void>();
    const serverEvents = {
      connected,
      events$,
      reconnected$,
      on: <T>(type: ServerEventType) =>
        events$.pipe(
          filter((event) => event.type === type),
          map((event) => event.data as unknown as T),
        ),
    };

    TestBed.configureTestingModule({
      imports: [StoragePanelComponent],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: API_BASE_URL, useValue: '' },
        { provide: ServerEventsService, useValue: serverEvents },
      ],
    });
    http = TestBed.inject(HttpTestingController);
    const fixture = TestBed.createComponent(StoragePanelComponent);
    http.expectOne('/api/v1/admin/storage').flush(status);
    fixture.detectChanges();

    // No polling while SSE is connected
    await vi.advanceTimersByTimeAsync(30_000);
    http.expectNone('/api/v1/admin/storage');

    // Burst storage.updated events coalesce within 150ms
    events$.next({
      type: 'storage.updated',
      data: { scanning: true, available: true, migration_status: null },
    });
    events$.next({
      type: 'storage.updated',
      data: { scanning: false, available: true, migration_status: null },
    });
    await vi.advanceTimersByTimeAsync(149);
    http.expectNone('/api/v1/admin/storage');

    await vi.advanceTimersByTimeAsync(1);
    http.expectOne('/api/v1/admin/storage').flush({ ...status, scanning: false });

    // Reconnect refreshes immediately
    reconnected$.next();
    http.expectOne('/api/v1/admin/storage').flush(status);

    // Fallback polling resumes at 15s when SSE disconnects
    connected.set(false);
    await vi.advanceTimersByTimeAsync(15_000);
    http.expectOne('/api/v1/admin/storage').flush(status);

    fixture.destroy();
  });
});
