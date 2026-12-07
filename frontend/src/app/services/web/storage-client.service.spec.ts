import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { API_BASE_URL } from './api.config';
import { StorageClientService } from './storage-client.service';

describe('StorageClientService', () => {
  let service: StorageClientService;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: API_BASE_URL, useValue: '' },
      ],
    });
    service = TestBed.inject(StorageClientService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    http.verify();
  });

  it('calls storage status and settings endpoints', () => {
    service.getStatus().subscribe();
    const getReq = http.expectOne('/api/v1/admin/storage');
    expect(getReq.request.method).toBe('GET');
    getReq.flush({ root: '/library' });

    service
      .updateSettings({
        generated_dir: '.zukan',
        ingest_dir: 'ingest',
        ingest_interval_seconds: 30,
      })
      .subscribe();
    const patchReq = http.expectOne('/api/v1/admin/storage');
    expect(patchReq.request.method).toBe('PATCH');
    expect(patchReq.request.body).toEqual({
      generated_dir: '.zukan',
      ingest_dir: 'ingest',
      ingest_interval_seconds: 30,
    });
    patchReq.flush({});
  });

  it('calls confirm, scan, ingest, and conflict endpoints', () => {
    service.confirmFolder('/library').subscribe();
    const confirmReq = http.expectOne('/api/v1/admin/storage/confirm');
    expect(confirmReq.request.method).toBe('POST');
    expect(confirmReq.request.body).toEqual({ root: '/library' });
    confirmReq.flush({ folder_configured: true });

    service.triggerScan().subscribe();
    const scanReq = http.expectOne('/api/v1/admin/storage/scan');
    expect(scanReq.request.method).toBe('POST');
    scanReq.flush(null);

    service.triggerIngest().subscribe();
    const ingestReq = http.expectOne('/api/v1/admin/storage/ingest');
    expect(ingestReq.request.method).toBe('POST');
    ingestReq.flush(null);

    service.acceptConflict('c1').subscribe();
    const acceptReq = http.expectOne('/api/v1/admin/storage/conflicts/c1/accept');
    expect(acceptReq.request.method).toBe('POST');
    acceptReq.flush(null);
  });

  it('calls maintenance inspect and cleanup endpoints', () => {
    service.inspectMaintenance().subscribe();
    const inspectReq = http.expectOne('/api/v1/admin/storage/maintenance');
    expect(inspectReq.request.method).toBe('GET');
    inspectReq.flush({ root: '/library', root_identity: 'id', checked_records: 1, items: [] });

    service
      .cleanupMaintenance({
        media_ids: ['m1'],
        root: '/library',
        root_identity: 'id',
        confirm_permanent_deletion: true,
      })
      .subscribe();
    const cleanupReq = http.expectOne('/api/v1/admin/storage/maintenance/cleanup');
    expect(cleanupReq.request.method).toBe('POST');
    expect(cleanupReq.request.body).toEqual({
      media_ids: ['m1'],
      root: '/library',
      root_identity: 'id',
      confirm_permanent_deletion: true,
    });
    cleanupReq.flush({ deleted_ids: ['m1'], repaired_ids: [], skipped_ids: [], file_cleanup_errors: [] });
  });
});
