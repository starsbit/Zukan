import { computed, signal } from '@angular/core';
import { GesturePoint } from './media-inspector-chrome';

interface PointerTracker {
  clientX: number;
  clientY: number;
  pointerType: string;
}

type GestureMode = 'idle' | 'swipe' | 'pan' | 'pinch';

export interface MediaZoomPanOptions {
  getStage: () => HTMLElement | null;
  isImage: () => boolean;
  isMobile: () => boolean;
  isLoading: () => boolean;
  hasMediaUrl: () => boolean;
  isMediaDraggable: () => boolean;
  revealChrome: () => void;
  onSwipePrev: () => void;
  onSwipeNext: () => void;
  onSheetSwipeChange: (open: boolean) => void;
}

/** Encapsulates zoom, pan, pinch, swipe navigation, wheel zoom, and mobile sheet swipe gestures. */
export class MediaZoomPanController {
  readonly zoom = signal(1);
  readonly panX = signal(0);
  readonly panY = signal(0);
  readonly dragging = signal(false);
  readonly imageTransform = computed(
    () => `translate(${this.panX()}px, ${this.panY()}px) scale(${this.zoom()})`,
  );

  private pointerStartX = 0;
  private pointerStartY = 0;
  private panStartX = 0;
  private panStartY = 0;
  private suppressMediaClick = false;
  private gestureMode: GestureMode = 'idle';
  private readonly activePointers = new Map<number, PointerTracker>();
  private swipePointerId: number | null = null;
  private panPointerId: number | null = null;
  private pinchDistance = 0;
  private pinchMidpoint: GesturePoint | null = null;
  private detailsPointerId: number | null = null;
  private detailsStartX = 0;
  private detailsStartY = 0;
  private lastSheetSwipeAt = 0;

  constructor(private readonly options: MediaZoomPanOptions) {}

  hasActivePointer(pointerId: number): boolean {
    return this.activePointers.has(pointerId);
  }

  markSuppressMediaClick(): void {
    this.suppressMediaClick = true;
  }

  consumeSuppressedMediaClick(): boolean {
    if (!this.suppressMediaClick) {
      return false;
    }
    this.suppressMediaClick = false;
    return true;
  }

  shouldIgnoreSheetToggleClick(): boolean {
    return Date.now() - this.lastSheetSwipeAt < 400;
  }

  toggleZoom(clientX?: number, clientY?: number): void {
    this.applyZoom(this.zoom() > 1 ? 1 : 2, clientX, clientY);
  }

  resetZoom(): void {
    this.applyZoom(1);
  }

  resetViewport(): void {
    this.zoom.set(1);
    this.panX.set(0);
    this.panY.set(0);
    this.clearGestureState();
  }

  applyZoom(value: number, anchorClientX?: number, anchorClientY?: number): void {
    const nextZoom = clampNumber(value, 1, 6);
    if (nextZoom <= 1) {
      this.resetViewport();
      return;
    }

    let nextPanX = this.panX();
    let nextPanY = this.panY();
    if (anchorClientX != null && anchorClientY != null) {
      const anchor = this.relativePointFromClient(anchorClientX, anchorClientY);
      if (anchor) {
        const scaleRatio = nextZoom / this.zoom();
        nextPanX = anchor.x - scaleRatio * (anchor.x - nextPanX);
        nextPanY = anchor.y - scaleRatio * (anchor.y - nextPanY);
      }
    }

    const clampedPan = this.clampPan(nextPanX, nextPanY, nextZoom);
    this.zoom.set(nextZoom);
    this.panX.set(clampedPan.x);
    this.panY.set(clampedPan.y);
  }

  onWheelZoom(event: WheelEvent): void {
    if (
      !event.ctrlKey ||
      !this.options.isImage() ||
      this.options.isLoading() ||
      !this.options.hasMediaUrl()
    ) {
      return;
    }

    this.options.revealChrome();
    event.preventDefault();
    this.applyZoom(this.zoom() + -event.deltaY * 0.0015, event.clientX, event.clientY);
  }

  onSheetHandlePointerDown(event: PointerEvent): void {
    if (!this.options.isMobile() || !isTouchLikePointer(event.pointerType)) {
      return;
    }

    if (event.pointerType === 'mouse' && event.button !== 0) {
      return;
    }

    event.preventDefault();
    this.options.revealChrome();
    this.detailsPointerId = event.pointerId;
    this.detailsStartX = event.clientX;
    this.detailsStartY = event.clientY;
  }

  onStagePointerDown(event: PointerEvent): void {
    if (!this.options.isImage() || this.options.isLoading() || !this.options.hasMediaUrl()) {
      return;
    }

    if (event.pointerType === 'mouse' && event.button !== 0) {
      return;
    }

    if (isEditableTarget(event.target)) {
      return;
    }

    this.suppressMediaClick = false;

    if (
      event.pointerType === 'mouse' &&
      this.options.isMediaDraggable() &&
      isMediaTarget(event.target)
    ) {
      return;
    }

    event.preventDefault();
    this.activePointers.set(event.pointerId, {
      clientX: event.clientX,
      clientY: event.clientY,
      pointerType: event.pointerType,
    });

    if (this.activePointers.size >= 2) {
      this.beginPinchGesture();
      return;
    }

    const pointer = this.activePointers.get(event.pointerId);
    if (!pointer) {
      return;
    }
    this.beginSinglePointerGesture(event.pointerId, pointer);
  }

  onPointerMove(event: PointerEvent): void {
    if (this.detailsPointerId === event.pointerId) {
      this.options.revealChrome();
      const deltaX = Math.abs(event.clientX - this.detailsStartX);
      const deltaY = Math.abs(event.clientY - this.detailsStartY);
      if (deltaY > deltaX && deltaY > 8) {
        event.preventDefault();
      }
      return;
    }

    const trackedPointer = this.activePointers.get(event.pointerId);
    if (!trackedPointer) {
      return;
    }

    this.options.revealChrome();
    this.activePointers.set(event.pointerId, {
      ...trackedPointer,
      clientX: event.clientX,
      clientY: event.clientY,
    });

    if (this.activePointers.size >= 2) {
      this.updatePinchGesture();
      return;
    }

    if (this.gestureMode === 'pinch') {
      const remainingPointer = this.firstPointer();
      if (remainingPointer) {
        this.beginSinglePointerGesture(remainingPointer.id, remainingPointer.pointer);
      }
    }

    if (this.gestureMode !== 'pan' || this.panPointerId !== event.pointerId) {
      return;
    }

    if (Math.hypot(event.clientX - this.pointerStartX, event.clientY - this.pointerStartY) > 4) {
      this.suppressMediaClick = true;
    }

    this.dragging.set(true);
    this.applyPan(
      this.panStartX + event.clientX - this.pointerStartX,
      this.panStartY + event.clientY - this.pointerStartY,
    );
  }

  stopPointerInteraction(event: PointerEvent): void {
    if (this.detailsPointerId === event.pointerId) {
      this.finishDetailsSwipeGesture(event.clientX, event.clientY);
      this.clearDetailsSwipeGesture();
      return;
    }

    const trackedPointer = this.activePointers.get(event.pointerId);
    if (!trackedPointer) {
      return;
    }

    if (
      this.gestureMode === 'swipe' &&
      this.swipePointerId === event.pointerId &&
      this.zoom() <= 1
    ) {
      this.finishSwipeGesture(event.clientX, event.clientY);
    }

    this.activePointers.delete(event.pointerId);

    if (this.activePointers.size >= 2) {
      this.beginPinchGesture();
      return;
    }

    if (this.activePointers.size === 1) {
      const remainingPointer = this.firstPointer();
      if (remainingPointer) {
        this.beginSinglePointerGesture(remainingPointer.id, remainingPointer.pointer);
      }
      return;
    }

    this.clearGestureState();
  }

  clientPointFromEvent(event: Event): GesturePoint | null {
    const pointerLike = event as MouseEvent;
    if (typeof pointerLike.clientX === 'number' && typeof pointerLike.clientY === 'number') {
      const stage = this.options.getStage();
      if (!stage) {
        return null;
      }

      const bounds = stage.getBoundingClientRect();
      return {
        x: pointerLike.clientX - bounds.left,
        y: pointerLike.clientY - bounds.top,
      };
    }

    return null;
  }

  private beginSinglePointerGesture(pointerId: number, pointer: PointerTracker): void {
    this.pointerStartX = pointer.clientX;
    this.pointerStartY = pointer.clientY;
    this.panStartX = this.panX();
    this.panStartY = this.panY();
    this.panPointerId = null;
    this.swipePointerId = null;

    if (this.zoom() > 1) {
      this.gestureMode = 'pan';
      this.panPointerId = pointerId;
      this.dragging.set(true);
      return;
    }

    this.dragging.set(false);
    if (isTouchLikePointer(pointer.pointerType)) {
      this.gestureMode = 'swipe';
      this.swipePointerId = pointerId;
      return;
    }

    this.gestureMode = 'idle';
  }

  private beginPinchGesture(): void {
    const pinchData = this.currentPinchData();
    if (!pinchData) {
      return;
    }

    this.gestureMode = 'pinch';
    this.dragging.set(true);
    this.swipePointerId = null;
    this.panPointerId = null;
    this.pinchDistance = pinchData.distance;
    this.pinchMidpoint = pinchData.midpoint;
  }

  private updatePinchGesture(): void {
    const pinchData = this.currentPinchData();
    if (!pinchData || this.pinchMidpoint == null || this.pinchDistance <= 0) {
      return;
    }

    const previousMidpoint = this.pinchMidpoint;
    const deltaX = pinchData.midpoint.x - previousMidpoint.x;
    const deltaY = pinchData.midpoint.y - previousMidpoint.y;
    const targetZoom = this.zoom() * (pinchData.distance / this.pinchDistance);

    this.panStartX = this.panX() + deltaX;
    this.panStartY = this.panY() + deltaY;
    this.panX.set(this.panStartX);
    this.panY.set(this.panStartY);
    this.applyZoom(targetZoom, pinchData.midpoint.x, pinchData.midpoint.y);

    this.pinchDistance = pinchData.distance;
    this.pinchMidpoint = pinchData.midpoint;
  }

  private finishSwipeGesture(clientX: number, clientY: number): void {
    const deltaX = clientX - this.pointerStartX;
    const deltaY = clientY - this.pointerStartY;
    if (Math.abs(deltaX) < 60 || Math.abs(deltaY) > 48 || Math.abs(deltaX) <= Math.abs(deltaY)) {
      return;
    }

    if (deltaX < 0) {
      this.options.onSwipeNext();
      return;
    }

    this.options.onSwipePrev();
  }

  private finishDetailsSwipeGesture(clientX: number, clientY: number): void {
    const deltaX = clientX - this.detailsStartX;
    const deltaY = clientY - this.detailsStartY;
    if (Math.abs(deltaY) < 48 || Math.abs(deltaY) <= Math.abs(deltaX)) {
      return;
    }

    this.lastSheetSwipeAt = Date.now();
    this.options.onSheetSwipeChange(deltaY < 0);
  }

  private applyPan(nextPanX: number, nextPanY: number): void {
    const clampedPan = this.clampPan(nextPanX, nextPanY, this.zoom());
    this.panX.set(clampedPan.x);
    this.panY.set(clampedPan.y);
  }

  private clampPan(panX: number, panY: number, zoom: number): GesturePoint {
    if (zoom <= 1) {
      return { x: 0, y: 0 };
    }

    const stage = this.options.getStage();
    if (!stage) {
      return { x: panX, y: panY };
    }

    const bounds = stage.getBoundingClientRect();
    const maxPanX = Math.max(0, (bounds.width * zoom - bounds.width) / 2);
    const maxPanY = Math.max(0, (bounds.height * zoom - bounds.height) / 2);
    return {
      x: clampNumber(panX, -maxPanX, maxPanX),
      y: clampNumber(panY, -maxPanY, maxPanY),
    };
  }

  private relativePointFromClient(clientX: number, clientY: number): GesturePoint | null {
    const stage = this.options.getStage();
    if (!stage) {
      return null;
    }

    const bounds = stage.getBoundingClientRect();
    return {
      x: clientX - (bounds.left + bounds.width / 2),
      y: clientY - (bounds.top + bounds.height / 2),
    };
  }

  private currentPinchData(): { distance: number; midpoint: GesturePoint } | null {
    const pointers = Array.from(this.activePointers.values()).filter((pointer) =>
      isTouchLikePointer(pointer.pointerType),
    );
    if (pointers.length < 2) {
      return null;
    }

    const [first, second] = pointers;
    return {
      distance: distanceBetweenPoints(first!, second!),
      midpoint: {
        x: (first!.clientX + second!.clientX) / 2,
        y: (first!.clientY + second!.clientY) / 2,
      },
    };
  }

  private firstPointer(): { id: number; pointer: PointerTracker } | null {
    const entry = this.activePointers.entries().next();
    if (entry.done) {
      return null;
    }

    const [id, pointer] = entry.value;
    return { id, pointer };
  }

  private clearGestureState(): void {
    this.gestureMode = 'idle';
    this.dragging.set(false);
    this.swipePointerId = null;
    this.panPointerId = null;
    this.pinchDistance = 0;
    this.pinchMidpoint = null;
    this.activePointers.clear();
  }

  private clearDetailsSwipeGesture(): void {
    this.detailsPointerId = null;
    this.detailsStartX = 0;
    this.detailsStartY = 0;
  }
}

export function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) {
    return false;
  }

  if (
    target.closest(
      'button, a, input, textarea, select, option, [role="button"], [contenteditable="true"]',
    )
  ) {
    return true;
  }

  const tagName = target.tagName.toLowerCase();
  return (
    tagName === 'input' ||
    tagName === 'textarea' ||
    tagName === 'select' ||
    target.isContentEditable
  );
}

export function isInteractiveTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) {
    return false;
  }

  return (
    target.closest(
      'button, a, input, textarea, select, option, [role="button"], [contenteditable="true"], .mat-mdc-chip, .mat-mdc-chip-row, .mat-mdc-option',
    ) != null
  );
}

export function isMediaTarget(target: EventTarget | null): boolean {
  return target instanceof HTMLElement && target.closest('.inspector-media') != null;
}

function clampNumber(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

function isTouchLikePointer(pointerType: string): boolean {
  return pointerType === 'touch' || pointerType === 'pen';
}

function distanceBetweenPoints(first: PointerTracker, second: PointerTracker): number {
  return Math.hypot(second.clientX - first.clientX, second.clientY - first.clientY);
}
