import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { takeUntilDestroyed, toObservable, toSignal } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { MatCardModule } from '@angular/material/card';
import { MatChipsModule } from '@angular/material/chips';
import { MatDialog } from '@angular/material/dialog';
import { MatIconModule } from '@angular/material/icon';
import { MatProgressSpinnerModule } from '@angular/material/progress-spinner';
import { MatSnackBar } from '@angular/material/snack-bar';
import { MatSnackBarModule } from '@angular/material/snack-bar';
import { ActivatedRoute, Router, RouterOutlet } from '@angular/router';
import {
  EMPTY,
  catchError,
  combineLatest,
  distinctUntilChanged,
  filter,
  forkJoin,
  map,
  of,
  switchMap,
  tap,
} from 'rxjs';
import { MediaListState, MediaRead } from '../../models/media';
import { MediaBrowserComponent } from '../../components/media-browser/media-browser.component';
import { LayoutComponent } from '../../components/layout/layout/layout.component';
import {
  AlbumFormDialogComponent,
  AlbumFormDialogValue,
} from '../../components/album/album-form-dialog/album-form-dialog.component';
import {
  AlbumThumbnailDialogComponent,
  AlbumThumbnailDialogValue,
} from '../../components/album/album-thumbnail-dialog/album-thumbnail-dialog.component';
import { AlbumStore } from '../../services/album.store';
import { ConfirmDialogService } from '../../services/confirm-dialog.service';
import { GalleryStore } from '../../services/gallery.store';
import { MediaService } from '../../services/media.service';
import { NavbarSearchService } from '../../services/navbar-search.service';
import { UserStore } from '../../services/user.store';
import { AuthStore } from '../../services/web/auth.store';
import { AlbumsClientService } from '../../services/web/albums-client.service';
import {
  getAlbumPreviewLayout,
  getAlbumPreviewTargetCount,
  resolveAlbumPreviewUrls,
} from '../../utils/album-preview.utils';

@Component({
  selector: 'zukan-album-detail',
  imports: [
    LayoutComponent,
    MediaBrowserComponent,
    RouterOutlet,
    MatButtonModule,
    MatCardModule,
    MatChipsModule,
    MatIconModule,
    MatProgressSpinnerModule,
    MatSnackBarModule,
  ],
  templateUrl: './album-detail.component.html',
  styleUrl: './album-detail.component.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class AlbumDetailComponent {
  private readonly destroyRef = inject(DestroyRef);
  private readonly authStore = inject(AuthStore);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly dialog = inject(MatDialog);
  private readonly confirmDialog = inject(ConfirmDialogService);
  private readonly mediaService = inject(MediaService);
  private readonly albumsClient = inject(AlbumsClientService);
  private readonly searchService = inject(NavbarSearchService);
  private readonly snackBar = inject(MatSnackBar);
  private readonly userStore = inject(UserStore);

  readonly albumStore = inject(AlbumStore);
  readonly galleryStore = inject(GalleryStore);

  private readonly albumIdParam = toSignal(
    this.route.paramMap.pipe(map((params) => params.get('albumId'))),
    { initialValue: this.route.snapshot.paramMap.get('albumId') },
  );
  readonly albumId = computed(() => this.albumIdParam());
  readonly album = this.albumStore.selectedAlbum;
  readonly canEdit = computed(() => !!this.album());
  readonly canDelete = computed(() => !!this.album());
  readonly headerPreviewUrls = signal<string[]>([]);
  readonly visibleHeaderPreviewUrls = computed(() => this.headerPreviewUrls().slice(0, 4));
  readonly headerPreviewLayout = computed(() =>
    getAlbumPreviewLayout(this.visibleHeaderPreviewUrls().length),
  );
  readonly headerPreviewLoading = signal(false);

  private static hasLoadContext(
    value: [boolean, string | null, ReturnType<NavbarSearchService['appliedParams']>],
  ): value is [true, string, ReturnType<NavbarSearchService['appliedParams']>] {
    return value[0] && typeof value[1] === 'string' && value[1].length > 0;
  }

  constructor() {
    combineLatest([
      toObservable(this.authStore.isAuthenticated),
      toObservable(this.albumId),
      toObservable(this.searchService.appliedParams).pipe(
        map((params) => ({ params, key: JSON.stringify(params) })),
        distinctUntilChanged((left, right) => left.key === right.key),
        map(({ params }) => params),
      ),
    ])
      .pipe(
        takeUntilDestroyed(this.destroyRef),
        filter(AlbumDetailComponent.hasLoadContext),
        switchMap(([, albumId, appliedParams]) => {
          const params = {
            ...appliedParams,
            album_id: albumId,
            state: MediaListState.ACTIVE,
          };

          this.galleryStore.setParams(params);

          return forkJoin({
            album: this.albumStore.get(albumId).pipe(
              catchError(() => {
                void this.router.navigate(['/album']);
                return of(null);
              }),
            ),
            gallery: this.galleryStore.loadInitial(),
          });
        }),
      )
      .subscribe();

    toObservable(this.album)
      .pipe(
        tap((album) => {
          this.headerPreviewUrls.set([]);
          this.headerPreviewLoading.set(!!album && getAlbumPreviewTargetCount(album) > 0);
        }),
        switchMap((album) => {
          if (!album) {
            return of<string[]>([]);
          }

          return resolveAlbumPreviewUrls(album, {
            albumsClient: this.albumsClient,
            mediaService: this.mediaService,
          }).pipe(catchError(() => of<string[]>([])));
        }),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe((urls) => {
        this.headerPreviewUrls.set(urls);
        this.headerPreviewLoading.set(false);
      });
  }

  readonly smartSummary = computed(() => {
    const query = this.album()?.smart_query;
    if (!query) {
      return '';
    }
    const parts: string[] = [];
    const list = (key: string): string[] => {
      const value = query[key];
      return Array.isArray(value) ? value.map(String) : value != null ? [String(value)] : [];
    };
    parts.push(...list('character_name'), ...list('series_name'), ...list('tag'));
    parts.push(...list('exclude_tag').map((tag) => `not ${tag}`));
    if (query['ocr_text']) {
      parts.push(`text "${query['ocr_text']}"`);
    }
    if (query['favorited']) {
      parts.push('favorites');
    }
    const labels = parts.map((part) => part.replace(/_/g, ' '));
    return labels.length > 0 ? labels.join(', ') : 'saved filters';
  });

  openSmartSearch(): void {
    const query = this.album()?.smart_query;
    if (!query) {
      return;
    }
    void this.router.navigate(['/gallery'], { queryParams: query });
  }

  onHeaderPreviewError(failedUrl: string): void {
    this.headerPreviewUrls.update((urls) => urls.filter((url) => url !== failedUrl));
  }

  editAlbum(): void {
    const album = this.album();
    if (!album || !this.canEdit()) {
      return;
    }

    this.dialog.open(AlbumFormDialogComponent, {
      data: {
        title: 'Edit album',
        confirmLabel: 'Save',
        initialName: album.name,
        initialDescription: album.description,
        initialIsNsfw: album.is_nsfw ?? false,
      },
      maxWidth: '560px',
      width: '100%',
    }).afterClosed().pipe(
      takeUntilDestroyed(this.destroyRef),
    ).subscribe((value: AlbumFormDialogValue | undefined) => {
      if (!value) {
        return;
      }

      this.albumStore.update(album.id, {
        name: value.name,
        description: value.description,
        is_nsfw: value.is_nsfw,
        version: album.version,
      }).pipe(takeUntilDestroyed(this.destroyRef)).subscribe();
    });
  }

  deleteAlbum(): void {
    const album = this.album();
    if (!album || !this.canDelete()) {
      return;
    }

    this.confirmDialog.open({
      title: 'Delete album?',
      message: `Delete "${album.name}"? This removes the album, but keeps the media files.`,
      confirmLabel: 'Delete album',
      tone: 'warn',
    }).pipe(takeUntilDestroyed(this.destroyRef)).subscribe((confirmed) => {
      if (!confirmed) {
        return;
      }

      this.albumStore.delete(album.id).pipe(takeUntilDestroyed(this.destroyRef)).subscribe(() => {
        void this.router.navigate(['/album']);
      });
    });
  }

  editThumbnail(): void {
    const album = this.album();
    if (!album || !this.canEdit()) {
      return;
    }

    this.dialog.open(AlbumThumbnailDialogComponent, {
      data: {
        albumId: album.id,
        albumName: album.name,
        currentCoverMediaId: album.cover_media_id,
      },
      maxWidth: '920px',
      width: '100%',
    }).afterClosed().pipe(
      takeUntilDestroyed(this.destroyRef),
      switchMap((value: AlbumThumbnailDialogValue | undefined) => {
        if (!value) {
          return EMPTY;
        }

        if (value.file) {
          return this.mediaService.upload([value.file], { album_id: album.id }).pipe(
            map((response) => response.results.find((result) => result.status === 'accepted' && result.id)?.id ?? null),
            switchMap((uploadedMediaId) => {
              if (!uploadedMediaId) {
                this.snackBar.open('Unable to upload the album thumbnail image.', 'Close', { duration: 5000 });
                return EMPTY;
              }

              return this.albumStore.update(album.id, {
                cover_media_id: uploadedMediaId,
                version: album.version,
              }).pipe(
                tap(() => this.refreshAlbumMedia()),
              );
            }),
          );
        }

        return this.albumStore.update(album.id, {
          cover_media_id: value.coverMediaId,
          version: album.version,
        });
      }),
      catchError((error: { error?: { detail?: string } }) => {
        this.snackBar.open(error.error?.detail ?? 'Unable to update the album thumbnail.', 'Close', { duration: 5000 });
        return EMPTY;
      }),
    ).subscribe();
  }

  onFavoriteToggled(media: MediaRead): void {
    this.galleryStore.toggleFavorite(media)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe();
  }

  private refreshAlbumMedia(): void {
    this.galleryStore.loadInitial().pipe(takeUntilDestroyed(this.destroyRef)).subscribe();
  }
}
