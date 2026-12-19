import { DestroyRef, Injectable, effect, inject } from '@angular/core';
import { MatDialog, MatDialogRef } from '@angular/material/dialog';
import { NavigationEnd, Router } from '@angular/router';
import { takeUntilDestroyed, toSignal } from '@angular/core/rxjs-interop';
import { filter, map, switchMap } from 'rxjs';
import { DemoModeService } from './demo-mode.service';
import { injectAfterStartup } from './startup-delay';
import { UserStore } from './user.store';
import { StorageClientService } from './web/storage-client.service';
import { StorageSetupDialogComponent } from '../components/admin/storage-setup-dialog.component';

@Injectable({ providedIn: 'root' })
export class StorageSetupService {
  private readonly users = inject(UserStore);
  private readonly storageClient = inject(StorageClientService);
  private readonly dialog = inject(MatDialog);
  private readonly router = inject(Router);
  private readonly destroyRef = inject(DestroyRef);
  private readonly demo = inject(DemoModeService);
  private readonly url = toSignal(
    this.router.events.pipe(
      filter((event): event is NavigationEnd => event instanceof NavigationEnd),
      map((event) => event.urlAfterRedirects),
    ),
    { initialValue: this.router.url },
  );
  private readonly afterStartup = injectAfterStartup();
  private requestGeneration = 0;
  private checkedUser: string | null = null;
  private dialogRef: MatDialogRef<StorageSetupDialogComponent> | null = null;

  constructor() {
    effect(() => {
      const user = this.users.currentUser();
      const url = this.url();
      if (!user) {
        this.requestGeneration++;
        this.checkedUser = null;
        this.dialogRef?.close();
        this.dialogRef = null;
        return;
      }
      // First-time credential setup lives on the login page; prompt afterward.
      if (url.startsWith('/login') || this.checkedUser === user.id || this.demo.enabled()) return;
      this.dialogRef?.close();
      this.dialogRef = null;
      const generation = ++this.requestGeneration;
      this.checkedUser = user.id;
      this.afterStartup()
        .pipe(
          filter(() => generation === this.requestGeneration),
          switchMap(() => this.storageClient.getStatus()),
        )
        .pipe(takeUntilDestroyed(this.destroyRef))
        .subscribe({
          next: (status) => {
            if (generation !== this.requestGeneration || this.url().startsWith('/login')) return;
            if (this.users.currentUser()?.id !== user.id || status.folder_configured) return;
            if (['copying', 'verifying', 'cleanup'].includes(status.migration?.state ?? '')) return;
            this.dialogRef = this.dialog.open(StorageSetupDialogComponent, {
              data: { root: status.root },
              width: '560px',
              maxWidth: '95vw',
            });
            this.dialogRef
              .afterClosed()
              .pipe(takeUntilDestroyed(this.destroyRef))
              .subscribe((result) => {
                this.dialogRef = null;
                if (result === 'settings')
                  void this.router.navigate(['/admin'], { fragment: 'storage' });
              });
          },
          error: () => {
            if (generation === this.requestGeneration && this.checkedUser === user.id)
              this.checkedUser = null;
          },
        });
    });
  }
}
