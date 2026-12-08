import { DestroyRef } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatDialog } from '@angular/material/dialog';
import { MatSnackBar } from '@angular/material/snack-bar';
import { MediaRead } from '../../models/media';
import { AlbumStore } from '../../services/album.store';
import { ConfirmDialogService } from '../../services/confirm-dialog.service';
import { GalleryStore } from '../../services/gallery.store';
import { MediaService } from '../../services/media.service';
import { UploadTrackerService } from '../../services/upload-tracker.service';
import {
  AlbumPickerDialogComponent,
  AlbumPickerDialogValue,
} from '../album/album-picker-dialog/album-picker-dialog.component';
import {
  BulkMetadataDialogComponent,
  BulkMetadataDialogResult,
} from './bulk-metadata-dialog/bulk-metadata-dialog.component';

export interface MediaBrowserBulkActionsDeps {
  destroyRef: DestroyRef;
  albumStore: AlbumStore;
  confirmDialog: ConfirmDialogService;
  dialog: MatDialog;
  galleryStore: GalleryStore;
  uploadTracker: UploadTrackerService;
  snackBar: MatSnackBar;
  mediaService: MediaService;
  getSelectedIds: () => string[];
  getSelectedMedia: () => MediaRead[];
  clearSelection: () => void;
}

/** Encapsulates bulk selection actions (trash, retag, add-to-album, bulk metadata, ZIP download). */
export class MediaBrowserBulkActions {
  constructor(private readonly deps: MediaBrowserBulkActionsDeps) {}

  async trashSelection(): Promise<void> {
    const ids = this.deps.getSelectedIds();
    if (ids.length === 0) {
      return;
    }

    this.deps.confirmDialog
      .open({
        title: 'Move selected media to trash?',
        message: `Move ${ids.length} selected item${ids.length === 1 ? '' : 's'} to the trash?`,
        confirmLabel: 'Move to trash',
        tone: 'warn',
      })
      .pipe(takeUntilDestroyed(this.deps.destroyRef))
      .subscribe((confirmed) => {
        if (!confirmed) {
          return;
        }

        this.deps.galleryStore
          .batchDelete(ids)
          .pipe(takeUntilDestroyed(this.deps.destroyRef))
          .subscribe(() => {
            this.deps.clearSelection();
            this.deps.snackBar.open(
              `Moved ${ids.length} item${ids.length === 1 ? '' : 's'} to trash.`,
              'Close',
              { duration: 4000 },
            );
          });
      });
  }

  reprocessSelection(): void {
    const ids = this.deps.getSelectedIds();
    if (ids.length === 0) {
      return;
    }

    this.deps.confirmDialog
      .open({
        title: 'Reprocess tagging?',
        message: `Queue tagging again for ${ids.length} selected item${ids.length === 1 ? '' : 's'}?`,
        confirmLabel: 'Reprocess tagging',
      })
      .pipe(takeUntilDestroyed(this.deps.destroyRef))
      .subscribe((confirmed) => {
        if (!confirmed) {
          return;
        }

        this.deps.galleryStore
          .batchQueueTaggingJobs(ids)
          .pipe(takeUntilDestroyed(this.deps.destroyRef))
          .subscribe((result) => {
            this.deps.uploadTracker.registerRetagging(this.deps.getSelectedMedia());
            this.deps.clearSelection();
            this.deps.snackBar.open(
              `Queued tagging for ${result.queued} item${result.queued === 1 ? '' : 's'}.`,
              'Close',
              { duration: 4000 },
            );
          });
      });
  }

  addSelectionToAlbum(): void {
    const ids = this.deps.getSelectedIds();
    if (ids.length === 0) {
      return;
    }

    this.deps.dialog
      .open(AlbumPickerDialogComponent, {
        data: {
          title: 'Add to album',
          confirmLabel: 'Add to album',
          selectedCount: ids.length,
        },
        maxWidth: '560px',
        width: '100%',
      })
      .afterClosed()
      .pipe(takeUntilDestroyed(this.deps.destroyRef))
      .subscribe((value: AlbumPickerDialogValue | undefined) => {
        if (!value) {
          return;
        }

        this.deps.albumStore
          .addMedia(value.albumId, ids)
          .pipe(takeUntilDestroyed(this.deps.destroyRef))
          .subscribe((result) => {
            this.deps.clearSelection();
            this.deps.snackBar.open(
              `Added ${result.processed} item${result.processed === 1 ? '' : 's'} to ${value.albumName}.`,
              'Close',
              { duration: 4000 },
            );
          });
      });
  }

  editSelectionMetadata(): void {
    const ids = this.deps.getSelectedIds();
    if (ids.length === 0) {
      return;
    }

    this.deps.dialog
      .open(BulkMetadataDialogComponent, {
        data: { selectedCount: ids.length },
        maxWidth: '760px',
        width: '100%',
      })
      .afterClosed()
      .pipe(takeUntilDestroyed(this.deps.destroyRef))
      .subscribe((value: BulkMetadataDialogResult | undefined) => {
        if (!value) {
          return;
        }

        this.deps.galleryStore
          .batchUpdateAnnotations({ media_ids: ids, ...value })
          .pipe(takeUntilDestroyed(this.deps.destroyRef))
          .subscribe((result) => {
            this.deps.clearSelection();
            this.deps.snackBar.open(
              `Updated metadata for ${result.processed} item${result.processed === 1 ? '' : 's'}.`,
              'Close',
              { duration: 4000 },
            );
          });
      });
  }

  downloadSelection(): void {
    const ids = this.deps.getSelectedIds();
    if (ids.length === 0) {
      return;
    }

    this.deps.mediaService
      .createDownloadUrl(ids)
      .pipe(takeUntilDestroyed(this.deps.destroyRef))
      .subscribe({
        next: (url) => {
          const a = document.createElement('a');
          a.href = url;
          a.download = 'media.zip';
          a.rel = 'noopener';
          document.body.appendChild(a);
          a.click();
          a.remove();
          this.deps.snackBar.open(
            `Downloading ${ids.length} item${ids.length === 1 ? '' : 's'} as ZIP.`,
            'Close',
            { duration: 4000 },
          );
        },
        error: () => {
          this.deps.snackBar.open('Could not start the ZIP download.', 'Close', {
            duration: 5000,
          });
        },
      });
  }
}
