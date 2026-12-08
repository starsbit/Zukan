import { signal } from '@angular/core';

export interface GesturePoint {
  x: number;
  y: number;
}

export interface FavoriteFeedback {
  favorited: boolean;
  id: number;
  x: number;
  y: number;
}

/** Manages viewer overlay chrome auto-hide, mobile double-tap detection, and favorite burst feedback. */
export class MediaInspectorChromeController {
  private static readonly CHROME_HIDE_DELAY_MS = 2600;
  private static readonly DOUBLE_TAP_DELAY_MS = 280;
  private static readonly FAVORITE_FEEDBACK_MS = 720;

  readonly chromeVisible = signal(true);
  readonly favoriteFeedback = signal<FavoriteFeedback | null>(null);

  private chromeHideTimer: ReturnType<typeof setTimeout> | null = null;
  private pendingMediaTapTimer: ReturnType<typeof setTimeout> | null = null;
  private lastMediaTapAt = 0;
  private favoriteFeedbackTimer: ReturnType<typeof setTimeout> | null = null;
  private favoriteFeedbackId = 0;

  revealChrome(): void {
    this.clearPendingMediaTap();
    this.chromeVisible.set(true);
    this.scheduleChromeHide();
  }

  hideChrome(): void {
    this.clearPendingMediaTap();
    this.clearChromeHideTimer();
    this.chromeVisible.set(false);
  }

  handleMobileMediaTap(
    event: Event,
    resolvePoint: (event: Event) => GesturePoint | null,
    onDoubleTap: (point: GesturePoint | null) => void,
  ): void {
    const now = Date.now();
    if (
      this.pendingMediaTapTimer &&
      now - this.lastMediaTapAt <= MediaInspectorChromeController.DOUBLE_TAP_DELAY_MS
    ) {
      const point = resolvePoint(event);
      this.clearPendingMediaTap();
      this.revealChrome();
      onDoubleTap(point);
      return;
    }

    this.clearPendingMediaTap();
    this.lastMediaTapAt = now;
    this.pendingMediaTapTimer = setTimeout(() => {
      this.pendingMediaTapTimer = null;
      this.lastMediaTapAt = 0;
      if (this.chromeVisible()) {
        this.hideChrome();
        return;
      }

      this.revealChrome();
    }, MediaInspectorChromeController.DOUBLE_TAP_DELAY_MS);
  }

  showFavoriteFeedback(
    isMobile: boolean,
    point: GesturePoint | null | undefined,
    favorited: boolean,
  ): void {
    if (!isMobile || !point) {
      return;
    }

    this.favoriteFeedbackId += 1;
    this.favoriteFeedback.set({
      favorited,
      id: this.favoriteFeedbackId,
      x: point.x,
      y: point.y,
    });

    if (this.favoriteFeedbackTimer != null) {
      clearTimeout(this.favoriteFeedbackTimer);
    }
    this.favoriteFeedbackTimer = setTimeout(() => {
      this.favoriteFeedback.set(null);
      this.favoriteFeedbackTimer = null;
    }, MediaInspectorChromeController.FAVORITE_FEEDBACK_MS);
  }

  destroy(): void {
    this.clearChromeHideTimer();
    this.clearPendingMediaTap();
    this.clearFavoriteFeedback();
  }

  private scheduleChromeHide(): void {
    this.clearChromeHideTimer();
    this.chromeHideTimer = setTimeout(() => {
      this.chromeVisible.set(false);
      this.chromeHideTimer = null;
    }, MediaInspectorChromeController.CHROME_HIDE_DELAY_MS);
  }

  private clearChromeHideTimer(): void {
    if (this.chromeHideTimer == null) {
      return;
    }
    clearTimeout(this.chromeHideTimer);
    this.chromeHideTimer = null;
  }

  private clearPendingMediaTap(): void {
    if (this.pendingMediaTapTimer == null) {
      return;
    }
    clearTimeout(this.pendingMediaTapTimer);
    this.pendingMediaTapTimer = null;
    this.lastMediaTapAt = 0;
  }

  private clearFavoriteFeedback(): void {
    if (this.favoriteFeedbackTimer != null) {
      clearTimeout(this.favoriteFeedbackTimer);
      this.favoriteFeedbackTimer = null;
    }
    this.favoriteFeedback.set(null);
  }
}
