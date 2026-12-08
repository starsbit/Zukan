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
  viewChild,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { MatIconModule } from '@angular/material/icon';
import { MatTooltipModule } from '@angular/material/tooltip';
import { MediaRead, MediaType, ProcessingStatus, TaggingStatus } from '../../../models/media';
import { AuthService } from '../../../services/auth.service';
import { BadgeVisibilityService } from '../../../services/badge-visibility.service';
import { MediaService } from '../../../services/media.service';
import { ViewportVisibilityService } from '../../../services/viewport-visibility.service';
import { AuthStore } from '../../../services/web/auth.store';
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
  private readonly previewImage = viewChild<ElementRef<HTMLImageElement>>('previewImage');
  private readonly videoPreview = viewChild<ElementRef<HTMLVideoElement>>('videoPreview');
  private readonly mediaService = inject(MediaService);
  private readonly authService = inject(AuthService, { optional: true });
  private readonly authStore = inject(AuthStore, { optional: true });
  private readonly badgeVisibility = inject(BadgeVisibilityService);
  private readonly viewportVisibility = inject(ViewportVisibilityService);

  readonly hovered = signal(false);
  readonly focused = signal(false);
  readonly visible = signal(false);
  readonly imageLoaded = signal(false);
  readonly failed = signal(false);
  private readonly retryToken = signal(0);

  readonly aspectRatio = computed(() => {
    const media = this.media();
    const width = media.preview_width ?? media.metadata.width ?? 1;
    const height = media.preview_height ?? media.metadata.height ?? 1;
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

  readonly previewUrl = computed(() => {
    const media = this.media();
    if (media.client_preview_url) {
      return media.client_preview_url;
    }

    if (!this.visible() || media.id.startsWith('optimistic:') || this.failed()) {
      return null;
    }

    return this.withRetryToken(this.mediaService.buildPreviewUrl(media.id, media.version));
  });

  readonly videoUrl = computed(() => {
    const media = this.media();
    if (
      !this.visible() ||
      !this.hovered() ||
      media.media_type !== MediaType.VIDEO ||
      media.id.startsWith('optimistic:') ||
      this.failed()
    ) {
      return null;
    }

    return this.withRetryToken(this.mediaService.buildFileUrl(media.id, media.version));
  });

  readonly displayUrl = computed(() => {
    const media = this.media();
    if (this.failed()) {
      return null;
    }

    if (media.client_preview_url) {
      return media.client_preview_url;
    }

    if (!this.visible() || media.id.startsWith('optimistic:')) {
      return null;
    }

    if (this.hovered() && media.media_type === MediaType.GIF) {
      return this.withRetryToken(this.mediaService.buildFileUrl(media.id, media.version));
    }

    return this.previewUrl();
  });

  readonly showVideoPreview = computed(() => !!this.videoUrl());
  readonly showSelectionControl = computed(
    () => this.selectable() && (this.selectionMode() || this.hovered()),
  );
  readonly isFavorited = computed(() => this.media().is_favorited);
  readonly showFavoriteOverlay = computed(
    () => this.showFavorite() && (this.hovered() || this.focused()),
  );
  readonly surfaceBackgroundColor = computed(() =>
    !this.imageLoaded() && !this.failed() ? (this.media().dominant_color ?? null) : null,
  );
  readonly showLoadingMask = computed(
    () =>
      !!this.displayUrl() &&
      !this.imageLoaded() &&
      !this.failed() &&
      !this.showVideoPreview(),
  );
  readonly showSurfaceLoadingFallback = computed(
    () => !this.imageLoaded() && !this.failed() && !this.showVideoPreview(),
  );
  readonly isAwaitingViewport = computed(
    () =>
      !this.displayUrl() &&
      !this.failed() &&
      !this.isProcessing() &&
      !this.media().id.startsWith('optimistic:'),
  );

  private stopObservingVisibility?: () => void;
  private hasRetriedMediaSession = false;
  private lastMediaId: string | null = null;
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
        this.hasRetriedMediaSession = false;
        this.retryToken.set(0);
        this.imageLoaded.set(false);
        this.failed.set(false);
      }
    });

    effect(() => {
      const url = this.displayUrl();
      if (!url || this.imageLoaded()) {
        return;
      }

      const img = this.previewImage()?.nativeElement;
      if (img && img.complete && img.naturalWidth > 0) {
        this.imageLoaded.set(true);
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
      },
    );
  }

  ngOnDestroy(): void {
    this.stopObservingVisibility?.();
    this.stopObservingVisibility = undefined;
    this.clearLongPress();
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
  }

  onDragStart(event: DragEvent): void {
    this.clearLongPress();
    const media = this.media();
    if (
      this.interactionDisabled() ||
      media.media_type === MediaType.VIDEO ||
      media.id.startsWith('optimistic:')
    ) {
      event.preventDefault();
      return;
    }

    populateMediaDragData(
      event.dataTransfer,
      media,
      this.mediaService.buildFileUrl(media.id, media.version),
    );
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

  onImageLoad(): void {
    this.imageLoaded.set(true);
  }

  onImageError(): void {
    const media = this.media();
    if (media.client_preview_url || media.id.startsWith('optimistic:')) {
      this.failed.set(true);
      return;
    }

    const isAuthenticated = this.authStore?.isAuthenticated?.() ?? false;
    if (isAuthenticated && this.authService && !this.hasRetriedMediaSession) {
      const mediaId = media.id;
      this.hasRetriedMediaSession = true;
      this.authService
        .ensureMediaSession(true)
        .pipe(takeUntilDestroyed(this.destroyRef))
        .subscribe({
          next: () => {
            if (this.media().id === mediaId) {
              this.retryToken.update((n) => n + 1);
              this.failed.set(false);
            }
          },
          error: () => {
            if (this.media().id === mediaId) {
              this.failed.set(true);
            }
          },
        });
      return;
    }

    this.failed.set(true);
  }

  private withRetryToken(url: string): string {
    const token = this.retryToken();
    if (token === 0) {
      return url;
    }
    return `${url}${url.includes('?') ? '&' : '?'}retry=${token}`;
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

  private safePlay(element: HTMLVideoElement): void {
    const playResult = element.play();
    if (playResult && typeof playResult.catch === 'function') {
      playResult.catch(() => {});
    }
  }
}
