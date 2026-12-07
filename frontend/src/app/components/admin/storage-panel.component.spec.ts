import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { describe, it, expect, afterEach, vi } from 'vitest';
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
    await vi.advanceTimersByTimeAsync(10000);
    http.expectNone('/api/v1/admin/storage');

    hiddenSpy.mockReturnValue(false);
    await vi.advanceTimersByTimeAsync(5000);
    http.expectOne('/api/v1/admin/storage').flush(status);

    fixture.destroy();
  });
});
