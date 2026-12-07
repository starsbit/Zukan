import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
  untracked,
  viewChild,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { MatIconModule } from '@angular/material/icon';
import { MatTooltipModule } from '@angular/material/tooltip';
import { Observable } from 'rxjs';
import { MediaRead, MediaType, ProcessingStatus, TaggingStatus } from '../../../models/media';
import { BadgeVisibilityService } from '../../../services/badge-visibility.service';
import { MediaService } from '../../../services/media.service';
import { ViewportVisibilityService } from '../../../services/viewport-visibility.service';
import { populateMediaDragData } from '../../../utils/media-drag.utils';

@Component({
  selector: 'zukan-media-card',
  imports: [MatButtonModule, MatIconModule, MatTooltipModule],
  templateUrl: './media-card.component.html',
  styleUrl: './media-card.component.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class MediaCardComponent {
  private static readonly LONG_PRESS_DELAY_MS = 1000;
  private static readonly LONG_PRESS_MOVE_TOLERANCE_PX = 12;

  readonly media = input.required<MediaRead>();
  readonly selectable = input(false);
  readonly selectedState = input(false, { alias: 'selected' });
  readonly selectionMode = input(false);
  readonly showFavorite = input(false);
  readonly activated = output<MediaRead>();
  readonly selectionToggled = output<MediaRead>();
  readonly favoriteToggled = output<MediaRead>();

  private readonly destroyRef = inject(DestroyRef);
  private readonly host = viewChild.required<ElementRef<HTMLElement>>('card');
  private readonly videoPreview = viewChild<ElementRef<HTMLVideoElement>>('videoPreview');
  private readonly mediaService = inject(MediaService);
  private readonly badgeVisibility = inject(BadgeVisibilityService);
  private readonly viewportVisibility = inject(ViewportVisibilityService);

  readonly previewUrl = signal<string | null>(null);
  readonly originalUrl = signal<string | null>(null);
  readonly loading = signal(false);
  readonly hovered = signal(false);
  readonly focused = signal(false);
  readonly visible = signal(false);
  readonly failed = signal(false);

  readonly aspectRatio = computed(() => {
    const media = this.media();
    const width = media.metadata.width ?? 1;
    const height = media.metadata.height ?? 1;
    return Math.max(width, 1) / Math.max(height, 1);
  });

  readonly mediaIcon = computed(() => {
    switch (this.media().media_type) {
      case MediaType.GIF:
        return 'gif_box';
      case MediaType.VIDEO:
        return 'videocam';
      default:
        return null;
    }
  });
  readonly isNsfw = computed(() => this.media().is_nsfw && !this.badgeVisibility.hideNsfw());
  readonly isSensitive = computed(
    () => this.media().is_sensitive && !this.badgeVisibility.hideSensitive(),
  );
  readonly isProcessing = computed(() => {
    const media = this.media();
    const taggingInProgress =
      media.tagging_status === TaggingStatus.PENDING ||
      media.tagging_status === TaggingStatus.PROCESSING;

    if (media.media_type === MediaType.VIDEO) {
      return (
        taggingInProgress ||
        media.poster_status === ProcessingStatus.PENDING ||
        media.poster_status === ProcessingStatus.PROCESSING
      );
    }

    return (
      taggingInProgress ||
      media.thumbnail_status === ProcessingStatus.PENDING ||
      media.thumbnail_status === ProcessingStatus.PROCESSING
    );
  });
  readonly interactionDisabled = computed(
    () => this.media().client_is_optimistic === true && this.isProcessing(),
  );

  readonly displayUrl = computed(() => {
    if (this.media().client_preview_url) {
      return this.media().client_preview_url;
    }

    if (this.hovered() && this.originalUrl()) {
      return this.originalUrl();
    }
    return this.previewUrl();
  });

  readonly showVideoPreview = computed(
    () =>
      this.media().media_type === MediaType.VIDEO && this.hovered() && !!this.originalUrl(),
  );
  readonly showSelectionControl = computed(
    () => this.selectable() && (this.selectionMode() || this.hovered()),
  );
  readonly isFavorited = computed(() => this.media().is_favorited);
  readonly favoriteCount = computed(() => this.media().favorite_count ?? 0);
  readonly showFavoriteOverlay = computed(
    () => this.showFavorite() && (this.hovered() || this.focused()),
  );

  private stopObservingVisibility?: () => void;
  private hasRequestedPreview = false;
  private hasRequestedOriginal = false;
  private hasRetriedCachedFile = false;
  private lastMediaId: string | null = null;
  private ownedPrimaryPreviewUrl: string | null = null;
  private ownedOriginalUrl: string | null = null;
  private retainedFileUrl: string | null = null;
  private longPressTimer: ReturnType<typeof setTimeout> | null = null;
  private pressedPointerId: number | null = null;
  private pressStartX = 0;
  private pressStartY = 0;
  private suppressNextClick = false;

  constructor() {
    effect(() => {
      const media = this.media();

      if (media.id !== this.lastMediaId) {
        this.lastMediaId = media.id;
        this.hasRequestedPreview = false;
        this.hasRequestedOriginal = false;
        this.hasRetriedCachedFile = false;
        this.cleanupPreviewUrls();
        this.previewUrl.set(null);
        this.originalUrl.set(null);
        this.failed.set(false);
        this.loading.set(false);
      }

      if (this.visible()) {
        untracked(() => this.loadPrimaryPreview());
      }
    });

    effect(() => {
      if (!this.showVideoPreview()) {
        return;
      }

      const element = this.videoPreview()?.nativeElement;
      if (!element) {
        return;
      }

      queueMicrotask(() => this.safePlay(element));
    });
  }

  ngAfterViewInit(): void {
    this.stopObservingVisibility = this.viewportVisibility.observe(
      this.host().nativeElement,
      '800px 0px',
      () => {
        this.visible.set(true);
        this.loadPrimaryPreview();
      },
    );
  }

  ngOnDestroy(): void {
    this.stopObservingVisibility?.();
    this.stopObservingVisibility = undefined;
    this.clearLongPress();
    this.cleanupPreviewUrls();
  }

  onSelect(): void {
    if (this.suppressNextClick) {
      this.suppressNextClick = false;
      return;
    }

    if (this.interactionDisabled()) {
      return;
    }

    if (this.selectionMode()) {
      this.selectionToggled.emit(this.media());
      return;
    }

    this.activated.emit(this.media());
  }

  onSelectionToggle(event: Event): void {
    event.stopPropagation();
    if (this.interactionDisabled()) {
      return;
    }
    this.selectionToggled.emit(this.media());
  }

  onCardKeydown(event: KeyboardEvent): void {
    if (event.key !== 'Enter' && event.key !== ' ') {
      return;
    }

    event.preventDefault();
    this.onSelect();
  }

  onFavoriteToggle(event: Event): void {
    event.stopPropagation();
    this.clearLongPress();
    if (this.interactionDisabled()) {
      return;
    }
    this.favoriteToggled.emit(this.media());
  }

  onPointerDown(event: PointerEvent): void {
    if (!this.shouldHandleLongPress(event)) {
      return;
    }

    this.clearLongPress();
    this.pressedPointerId = event.pointerId;
    this.pressStartX = event.clientX;
    this.pressStartY = event.clientY;
    this.longPressTimer = setTimeout(() => {
      this.longPressTimer = null;
      this.pressedPointerId = null;
      this.suppressNextClick = true;
      this.selectionToggled.emit(this.media());
    }, MediaCardComponent.LONG_PRESS_DELAY_MS);
  }

  onPointerMove(event: PointerEvent): void {
    if (this.pressedPointerId !== event.pointerId) {
      return;
    }

    const deltaX = Math.abs(event.clientX - this.pressStartX);
    const deltaY = Math.abs(event.clientY - this.pressStartY);
    if (
      deltaX > MediaCardComponent.LONG_PRESS_MOVE_TOLERANCE_PX ||
      deltaY > MediaCardComponent.LONG_PRESS_MOVE_TOLERANCE_PX
    ) {
      this.clearLongPress();
    }
  }

  onPointerRelease(event: PointerEvent): void {
    if (this.pressedPointerId !== event.pointerId) {
      return;
    }

    this.clearLongPress();
  }

  onHover(active: boolean): void {
    this.hovered.set(active);
    if (!active) {
      return;
    }

    this.loadOriginal();
  }

  onDragStart(event: DragEvent): void {
    this.clearLongPress();
    const media = this.media();
    const url = this.originalUrl();
    if (this.interactionDisabled() || media.media_type === MediaType.VIDEO || !url) {
      event.preventDefault();
      this.loadOriginal();
      return;
    }

    populateMediaDragData(event.dataTransfer, media, url);
  }

  onFocusIn(): void {
    this.focused.set(true);
  }

  onFocusOut(event: FocusEvent): void {
    const nextTarget = event.relatedTarget;
    if (nextTarget instanceof Node && this.host().nativeElement.contains(nextTarget)) {
      return;
    }

    this.focused.set(false);
  }

  onImageError(): void {
    const currentUrl = this.displayUrl();
    if (!this.retainedFileUrl || currentUrl !== this.retainedFileUrl || this.hasRetriedCachedFile) {
      return;
    }

    const mediaId = this.media().id;
    this.hasRetriedCachedFile = true;
    this.mediaService.invalidateCachedFileUrl?.(mediaId);
    this.cleanupPrimaryPreviewUrl();
    this.previewUrl.set(null);
    this.originalUrl.set(null);
    this.hasRequestedPreview = false;
    this.failed.set(false);
    if (this.visible()) {
      this.loadPrimaryPreview();
    }
  }

  private shouldHandleLongPress(event: PointerEvent): boolean {
    if (!this.selectable() || this.selectionMode() || this.interactionDisabled()) {
      return false;
    }

    if (event.pointerType !== 'touch' && event.pointerType !== 'pen') {
      return false;
    }

    const target = event.target;
    return (
      !(target instanceof HTMLElement) ||
      target.closest('button, a, input, textarea, select') == null
    );
  }

  private clearLongPress(): void {
    if (this.longPressTimer != null) {
      clearTimeout(this.longPressTimer);
      this.longPressTimer = null;
    }
    this.pressedPointerId = null;
  }

  private loadPrimaryPreview(): void {
    if (this.hasRequestedPreview || this.previewUrl() || this.failed()) {
      return;
    }

    const source = this.primaryPreviewSource();
    if (!source?.request) {
      return;
    }

    const mediaId = this.media().id;
    this.hasRequestedPreview = true;
    this.loading.set(true);
    source.request
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (url) => {
          if (this.media().id !== mediaId) {
            if (source.owned) {
              URL.revokeObjectURL(url);
            }
            return;
          }
          this.applyPreviewUrl(url, source.owned, source.cachedFile);
          this.loading.set(false);
        },
        error: () => {
          if (this.media().id !== mediaId) {
            return;
          }
          this.failed.set(true);
          this.loading.set(false);
        },
      });
  }

  private loadOriginal(): void {
    if (this.media().media_type === MediaType.IMAGE || !this.visible() || this.hasRequestedOriginal || this.originalUrl()) {
      return;
    }

    const mediaId = this.media().id;
    this.hasRequestedOriginal = true;
    this.mediaService
      .getFileUrl(mediaId)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (url) => {
          if (this.media().id !== mediaId) {
            URL.revokeObjectURL(url);
            return;
          }
          this.revokeOwnedOriginalUrl();
          this.ownedOriginalUrl = url;
          this.originalUrl.set(url);
        },
      });
  }

  private applyPreviewUrl(url: string, owned: boolean, cachedFile = false): void {
    const previousRetainedUrl = this.retainedFileUrl;
    this.retainedFileUrl = null;
    this.revokeOwnedPrimaryPreviewUrl();

    if (owned) {
      this.ownedPrimaryPreviewUrl = url;
    } else if (cachedFile) {
      this.mediaService.retainCachedFileUrl?.(url);
      this.retainedFileUrl = url;
    }

    if (previousRetainedUrl) {
      this.mediaService.releaseCachedFileUrl?.(previousRetainedUrl);
    }

    this.previewUrl.set(url);
    if (this.media().media_type === MediaType.IMAGE) {
      this.originalUrl.set(url);
    }
  }

  private cleanupPreviewUrls(): void {
    this.cleanupPrimaryPreviewUrl();
    this.revokeOwnedOriginalUrl();
  }

  private cleanupPrimaryPreviewUrl(): void {
    this.revokeOwnedPrimaryPreviewUrl();
    if (!this.retainedFileUrl) {
      return;
    }
    this.mediaService.releaseCachedFileUrl?.(this.retainedFileUrl);
    this.retainedFileUrl = null;
  }

  private revokeOwnedPrimaryPreviewUrl(): void {
    if (!this.ownedPrimaryPreviewUrl) {
      return;
    }
    URL.revokeObjectURL(this.ownedPrimaryPreviewUrl);
    this.ownedPrimaryPreviewUrl = null;
  }

  private revokeOwnedOriginalUrl(): void {
    if (!this.ownedOriginalUrl) {
      return;
    }
    URL.revokeObjectURL(this.ownedOriginalUrl);
    this.ownedOriginalUrl = null;
  }

  private primaryPreviewSource(): {
    request: Observable<string>;
    owned: boolean;
    cachedFile?: boolean;
  } | null {
    const media = this.media();

    // Square thumbnails are already cropped; use the full image so its
    // composition matches the card's original aspect ratio before hover.
    if (media.media_type === MediaType.IMAGE) {
      if (this.mediaService.getCachedFileUrl) {
        return {
          request: this.mediaService.getCachedFileUrl(media.id),
          owned: false,
          cachedFile: true,
        };
      }
      return {
        request: this.mediaService.getFileUrl(media.id),
        owned: true,
      };
    }

    if (media.media_type === MediaType.VIDEO && media.poster_status === ProcessingStatus.DONE) {
      return {
        request: this.mediaService.getPosterUrl(media.id),
        owned: false,
      };
    }

    if (media.thumbnail_status === ProcessingStatus.DONE) {
      return {
        request: this.mediaService.getThumbnailUrl(media.id),
        owned: false,
      };
    }

    if (media.media_type === MediaType.GIF) {
      return {
        request: this.mediaService.getFileUrl(media.id),
        owned: true,
      };
    }

    return null;
  }

  private safePlay(element: HTMLVideoElement): void {
    const playResult = element.play();
    if (playResult && typeof playResult.catch === 'function') {
      playResult.catch(() => {});
    }
  }
}
