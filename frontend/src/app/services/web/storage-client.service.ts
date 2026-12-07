import { inject, Injectable } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { Observable } from 'rxjs';
import { API_BASE_URL } from './api.config';

export interface StorageScanResult {
  scanned_at: string;
  added: number;
  moved: number;
  missing: number;
  changed: number;
  duplicates: string[];
}

export interface StorageIngestResult {
  ingested_at: string;
  added: number;
  duplicates: string[];
  rejected: string[];
  errors: string[];
}

export interface StorageMaintenanceItem {
  id: string;
  path: string;
  missing_fields: string[];
  trashed: boolean;
}

export interface StorageMaintenanceReport {
  root: string;
  root_identity: string | null;
  checked_records: number;
  items: StorageMaintenanceItem[];
}

export interface StorageMaintenanceCleanupRequest {
  media_ids: string[];
  root: string;
  root_identity: string | null;
  confirm_permanent_deletion: boolean;
}

export interface StorageMaintenanceCleanupResult {
  deleted_ids: string[];
  repaired_ids: string[];
  skipped_ids: string[];
  file_cleanup_errors: { path: string; error: string }[];
}

export interface StorageStatusResponse {
  folder_configured?: boolean;
  root: string;
  generated_dir: string;
  ingest_dir: string;
  ingest_interval_seconds: number;
  available: boolean;
  scanning: boolean;
  last_scan: StorageScanResult | null;
  last_ingest: StorageIngestResult | null;
  conflicts: { id: string; path: string; status: string }[];
  migration?: { state: string } | null;
}

export interface StorageSettingsUpdate {
  generated_dir: string;
  ingest_dir: string;
  ingest_interval_seconds: number;
}

@Injectable({ providedIn: 'root' })
export class StorageClientService {
  private readonly http = inject(HttpClient);
  private readonly base = inject(API_BASE_URL);

  private get storageUrl(): string {
    return `${this.base}/api/v1/admin/storage`;
  }

  getStatus(): Observable<StorageStatusResponse> {
    return this.http.get<StorageStatusResponse>(this.storageUrl);
  }

  updateSettings(body: StorageSettingsUpdate): Observable<StorageStatusResponse | void> {
    return this.http.patch<StorageStatusResponse | void>(this.storageUrl, body);
  }

  confirmFolder(root?: string): Observable<{ folder_configured?: boolean } | void> {
    return this.http.post<{ folder_configured?: boolean } | void>(
      `${this.storageUrl}/confirm`,
      { root },
    );
  }

  triggerScan(): Observable<void> {
    return this.http.post<void>(`${this.storageUrl}/scan`, null);
  }

  triggerIngest(): Observable<void> {
    return this.http.post<void>(`${this.storageUrl}/ingest`, null);
  }

  acceptConflict(id: string): Observable<void> {
    return this.http.post<void>(`${this.storageUrl}/conflicts/${id}/accept`, null);
  }

  inspectMaintenance(): Observable<StorageMaintenanceReport> {
    return this.http.get<StorageMaintenanceReport>(`${this.storageUrl}/maintenance`);
  }

  cleanupMaintenance(
    body: StorageMaintenanceCleanupRequest,
  ): Observable<StorageMaintenanceCleanupResult> {
    return this.http.post<StorageMaintenanceCleanupResult>(
      `${this.storageUrl}/maintenance/cleanup`,
      body,
    );
  }
}
