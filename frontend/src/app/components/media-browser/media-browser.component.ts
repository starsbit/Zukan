import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  HostListener,
  Injector,
  NgZone,
  QueryList,
  ViewChild,
  ViewChildren,
  afterEveryRender,
  afterNextRender,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
  untracked,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { MatCard, MatCardContent, MatCardHeader, MatCardTitle } from '@angular/material/card';
import { MatDialog } from '@angular/material/dialog';
import { MatIconModule } from '@angular/material/icon';
import { MatSnackBar, MatSnackBarModule } from '@angular/material/snack-bar';
import { MatToolbarModule } from '@angular/material/toolbar';
import { MatTooltipModule } from '@angular/material/tooltip';
import { NavigationEnd, Router } from '@angular/router';
import { EMPTY, catchError } from 'rxjs';
import { GalleryTimelineMonth } from '../../models/gallery-browser';
import { MediaRead } from '../../models/media';
import { TimelineBucket } from '../../models/timeline';
import { TodayStoryItem } from '../../models/today-stories';
import { AlbumStore } from '../../services/album.store';
import { ConfirmDialogService } from '../../services/confirm-dialog.service';
import { GalleryStore } from '../../services/gallery.store';
import { MediaNavigator, parseMediaUrl } from '../../services/media-navigator.service';
import { MediaService } from '../../services/media.service';
import { UploadTrackerService } from '../../services/upload-tracker.service';
import { MediaSearchParams } from '../../services/web/media-client.service';
import { DayGroup } from '../../utils/gallery-grouping.utils';
import {
  DAY_HEADER_ESTIMATE,
  JustifiedDayGroup,
  MonthLayoutSpacing,
  MonthMetric,
  MonthRowLayout,
  VirtualMonthSlice,
  buildJustifiedMonthGroups,
  buildMonthRowLayout,
  buildRenderedMonthMetrics,
  buildTimelineYearEntries,
  buildVirtualMonthMetrics,
  buildVirtualMonthSlices,
  computeEstimateScale,
  findMediaVerticalOffsetInMonth,
  formatMonthKey,
  monthLayoutSpacingForViewport,
} from '../../utils/justified-layout.utils';
import { TodayStoriesRailComponent } from '../today-stories/today-stories-rail.component';
import { MediaBrowserBulkActions } from './media-browser-bulk-actions';
import {
  ScrollAnchor,
  computeScrollAnchorRestoreDelta,
  findActiveMonthMetric,
  findScrollAnchor,
  hasScrollAnchorShifted,
  isElementInViewport,
  localTopToProgress,
  measureOffsetWithinContent as measureElementOffsetWithinContent,
  progressToLocalTop,
  readDocumentScrollTop,
  readViewportHeight,
  viewportShowsListElement,
} from './media-browser-scroll-anchor';
import { MediaCardComponent } from './media-card/media-card.component';
import { MediaTimelineComponent } from './media-timeline/media-timeline.component';

interface LayerOpenPoint {
  mediaId: string;
  query: string;
  viewportTop: number | null;
}

const WIDTH_FALLBACK = 1200;
const VIRTUAL_OVERSCAN_PX = 1400;
const HIGHLIGHT_DURATION_MS = 1600;
const REVEAL_MAX_FRAMES = 60;
const MIN_ESTIMATE_SCALE = 0.5;
const MAX_ESTIMATE_SCALE = 3;

@Component({
  selector: 'zukan-media-browser',
  imports: [
    MatButtonModule,
    MatIconModule,
    MatSnackBarModule,
    MatToolbarModule,
    MatTooltipModule,
    MediaCardComponent,
    MediaTimelineComponent,
    TodayStoriesRailComponent,
    MatCardContent,
    MatCard,
    MatCardTitle,
    MatCardHeader,
  ],
  templateUrl: './media-browser.component.html',
  styleUrl: './media-browser.component.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class MediaBrowserComponent {
  readonly dayGroups = input<DayGroup[]>([]);
  readonly timeline = input<TimelineBucket[]>([]);
  readonly loading = input(false);
  readonly showTimeline = input(true);
  readonly allowSelection = input(true);
  readonly selectionActionMode = input<'default' | 'trash'>('default');
  readonly emptyStateTitle = input('No media yet');
  readonly emptyStateMessage = input('Media you have access to will appear here.');
  readonly showStories = input(false);
  readonly storyParams = input<MediaSearchParams | null>(null);

  readonly mediaSelected = output<MediaRead>();
  readonly restoreSelected = output<string[]>();

  private readonly destroyRef = inject(DestroyRef);
  private readonly albumStore = inject(AlbumStore);
  private readonly confirmDialog = inject(ConfirmDialogService);
  private readonly dialog = inject(MatDialog);
  private readonly galleryStore = inject(GalleryStore);
  private readonly uploadTracker = inject(UploadTrackerService);
  private readonly snackBar = inject(MatSnackBar);
  private readonly router = inject(Router);
  private readonly zone = inject(NgZone);
  private readonly mediaService = inject(MediaService);
  private readonly mediaNavigator = inject(MediaNavigator);
  private readonly injector = inject(Injector);

  @ViewChildren('monthSection', { read: ElementRef })
  private readonly monthSections?: QueryList<ElementRef<HTMLElement>>;

  @ViewChild('contentPane', { read: ElementRef })
  private readonly contentPane?: ElementRef<HTMLElement>;

  @ViewChild('virtualList', { read: ElementRef })
  private readonly virtualList?: ElementRef<HTMLElement>;

  readonly activeYear = signal<number | null>(null);
  readonly activeMonthKey = signal<string | null>(null);
  readonly activeTimelineProgress = signal<number | null>(null);
  readonly contentWidth = signal(WIDTH_FALLBACK);
  readonly monthMetrics = signal<MonthMetric[]>([]);
  readonly maxScrollTop = signal(0);
  readonly hoveredDay = signal<string | null>(null);
  readonly selectedIds = signal<string[]>([]);
  readonly isCompactLayout = computed(() => this.contentWidth() < 1024);
  readonly isEmpty = computed(
    () => !this.loading() && this.dayGroups().length === 0 && this.timeline().length === 0,
  );
  readonly justifiedMonthGroups = computed(() =>
    buildJustifiedMonthGroups({
      dayGroups: this.dayGroups(),
      timeline: this.timeline(),
      contentWidth: this.contentWidth(),
      includeSkeletons: () => this.loading() || Boolean(this.galleryStore.hasMore?.()),
      formatMonthLabel: (year, month) => this.formatMonthLabel(year, month),
    }),
  );
  readonly monthLayoutSpacing = computed<MonthLayoutSpacing>(() => {
    const contentWidth = this.contentWidth();
    const viewportWidth =
      typeof window !== 'undefined' && window.innerWidth > 0 ? window.innerWidth : contentWidth;
    return monthLayoutSpacingForViewport(viewportWidth, this.measuredDayHeaderHeight());
  });
  readonly monthRowLayouts = computed<Map<string, MonthRowLayout>>(() => {
    const spacing = this.monthLayoutSpacing();
    const map = new Map<string, MonthRowLayout>();
    for (const group of this.justifiedMonthGroups()) {
      map.set(this.monthKey(group.year, group.month), buildMonthRowLayout(group, spacing));
    }
    return map;
  });
  readonly virtualMonthMetrics = computed(() =>
    buildVirtualMonthMetrics({
      buckets: this.timeline(),
      justifiedGroups: this.justifiedMonthGroups(),
      measuredHeights: this.measuredMonthHeights(),
      layouts: this.monthRowLayouts(),
      loadedCounts: this.loadedCountsByMonth(),
      contentWidth: this.contentWidth(),
      estimateScale: this.estimateScale(),
    }),
  );
  readonly renderedMonthMetrics = computed(() =>
    buildRenderedMonthMetrics(
      this.virtualMonthMetrics(),
      this.scrollTop(),
      this.viewportHeight(),
      VIRTUAL_OVERSCAN_PX,
    ),
  );
  readonly virtualMonthGroups = computed<VirtualMonthSlice[]>(() =>
    buildVirtualMonthSlices({
      timeline: this.timeline(),
      justifiedGroups: this.justifiedMonthGroups(),
      virtualMetrics: this.virtualMonthMetrics(),
      renderedMetrics: this.renderedMonthMetrics(),
      layouts: this.monthRowLayouts(),
      spacing: this.monthLayoutSpacing(),
      scrollTop: this.scrollTop(),
      viewportHeight: this.viewportHeight(),
      contentWidth: this.contentWidth(),
      monthHasMore: (key) => Boolean(this.galleryStore.monthMap().get(key)?.hasMore),
      formatMonthLabel: (year, month) => this.formatMonthLabel(year, month),
    }),
  );
  readonly totalVirtualHeight = computed(() => {
    const metrics = this.virtualMonthMetrics();
    const last = metrics[metrics.length - 1];
    return last ? last.offset + last.height : 0;
  });
  readonly topSpacerHeight = computed(() => this.renderedMonthMetrics()[0]?.offset ?? 0);
  readonly bottomSpacerHeight = computed(() => {
    const rendered = this.renderedMonthMetrics();
    const last = rendered[rendered.length - 1];
    if (!last) {
      return 0;
    }
    return Math.max(this.totalVirtualHeight() - (last.offset + last.height), 0);
  });
  readonly timelineEntries = computed(() => {
    const renderedMonthKeys = new Set(
      this.virtualMonthGroups()
        .filter(
          (mg) =>
            mg.days.some((d) => !d.group.isSkeleton) ||
            (mg.skeletonHeight == null && mg.topSpacerHeight + mg.bottomSpacerHeight > 0),
        )
        .map((mg) => this.monthKey(mg.year, mg.month)),
    );
    return buildTimelineYearEntries(this.timeline(), renderedMonthKeys, (year, month) =>
      this.monthSectionId(year, month),
    );
  });
  readonly allMediaIds = computed(() =>
    this.dayGroups().flatMap((group) => group.items.map((item) => item.id)),
  );
  readonly selectedIdSet = computed(() => new Set(this.selectedIds()));
  readonly selectionCount = computed(() => this.selectedIds().length);
  readonly isSelectionMode = computed(() => this.selectionCount() > 0);
  readonly isAllSelected = computed(() => {
    const allIds = this.allMediaIds();
    return allIds.length > 0 && allIds.every((id) => this.selectedIdSet().has(id));
  });

  private readonly bulkActions = new MediaBrowserBulkActions({
    destroyRef: this.destroyRef,
    albumStore: this.albumStore,
    confirmDialog: this.confirmDialog,
    dialog: this.dialog,
    galleryStore: this.galleryStore,
    uploadTracker: this.uploadTracker,
    snackBar: this.snackBar,
    mediaService: this.mediaService,
    getSelectedIds: () => this.selectedIds(),
    getSelectedMedia: () => this.selectedMedia(),
    clearSelection: () => this.clearSelection(),
  });

  private resizeObserver?: ResizeObserver;
  private resizeDebounceTimer?: ReturnType<typeof setTimeout>;
  private removeContentScrollListener?: () => void;
  private scrollFrameId: number | null = null;
  private metricsFrameId: number | null = null;
  private frameId: number | null = null;
  private pendingJumpRetryTimer?: ReturnType<typeof setTimeout>;
  private pendingJumpFinalizeTimer?: ReturnType<typeof setTimeout>;
  private scrollAnchorTimer?: ReturnType<typeof setTimeout>;
  private openPoint: LayerOpenPoint | null = null;
  private pendingJumpTargetKey: string | null = null;
  private readonly scrollTop = signal(0);
  private readonly viewportHeight = signal(900);
  private readonly measuredMonthHeights = signal<Record<string, number>>({});
  private readonly measuredDayHeaderHeight = signal(DAY_HEADER_ESTIMATE);
  private measuredDayHeaderWidth: number | null = null;
  private readonly estimateScale = signal(1);
  private scrollAnchor: ScrollAnchor | null = null;
  private anchorRestorePending = false;
  private previousMetrics: MonthMetric[] = [];
  private pendingScrollShift = 0;
  private highlightTimer?: ReturnType<typeof setTimeout>;

  private static readonly MONTH_FORMAT = new Intl.DateTimeFormat('en-US', {
    year: 'numeric',
    month: 'long',
    timeZone: 'UTC',
  });

  constructor() {
    effect(() => {
      if (!this.allowSelection() && this.selectedIds().length > 0) {
        this.selectedIds.set([]);
      }
    });

    effect(() => {
      const dayGroups = this.dayGroups();
      untracked(() => this.reconcileSelection(dayGroups));
    });

    effect(() => {
      this.dayGroups();
      this.timeline();
      this.loading();
      untracked(() => {
        if (this.scrollAnchor || this.pendingScrollShift !== 0) {
          this.anchorRestorePending = true;
        }
        this.tryResolvePendingJump();
        this.scheduleLayoutSync();
        this.ensureRenderedMonthsLoaded();
      });
    });

    effect(() => {
      const metrics = this.virtualMonthMetrics();
      untracked(() => this.compensateMetricShift(metrics));
    });

    afterEveryRender({
      write: () => {
        if (this.anchorRestorePending) {
          this.anchorRestorePending = false;
          this.restoreScrollAnchor();
          return;
        }
        if (hasScrollAnchorShifted(this.scrollAnchor, readDocumentScrollTop())) {
          this.restoreScrollAnchor();
        }
      },
    });

    this.router.events.pipe(takeUntilDestroyed(this.destroyRef)).subscribe((event) => {
      if (event instanceof NavigationEnd) {
        this.onNavigationEnd(event.urlAfterRedirects);
      }
    });
  }

  ngAfterViewInit(): void {
    this.observeContentWidth();
    this.watchContentScroll();
    this.watchMonthSections();
    this.scheduleLayoutSync();
  }

  ngOnDestroy(): void {
    this.resizeObserver?.disconnect();
    this.removeContentScrollListener?.();
    clearTimeout(this.resizeDebounceTimer);
    if (this.scrollFrameId != null) {
      cancelAnimationFrame(this.scrollFrameId);
      this.scrollFrameId = null;
    }
    if (this.metricsFrameId != null) {
      cancelAnimationFrame(this.metricsFrameId);
    }
    if (this.frameId != null) {
      cancelAnimationFrame(this.frameId);
    }
    clearTimeout(this.pendingJumpRetryTimer);
    clearTimeout(this.pendingJumpFinalizeTimer);
    clearTimeout(this.scrollAnchorTimer);
    clearTimeout(this.highlightTimer);
  }

  sectionId(date: string): string {
    return `gallery-day-${date}`;
  }

  monthSectionId(year: number, month: number): string {
    return `gallery-month-${this.monthKey(year, month)}`;
  }

  monthKey(year: number, month: number): string {
    return formatMonthKey(year, month);
  }

  onMediaActivated(media: MediaRead): void {
    this.mediaSelected.emit(media);
    this.openPoint = this.captureOpenPoint(media.id, parseMediaUrl(this.router.url).query);
    this.mediaNavigator.open(media.id);
  }

  onStoryReveal(item: TodayStoryItem): void {
    this.galleryStore
      .ensureMediaLoaded(item)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((found) => {
        if (!found) {
          this.snackBar.open('Could not find this memory in the timeline.', 'Close', {
            duration: 3500,
          });
          return;
        }
        const monthKey = (item.metadata.captured_at || item.uploaded_at).slice(0, 7);
        afterNextRender(() => this.revealMedia(item.id, true, monthKey), {
          injector: this.injector,
        });
      });
  }

  onStoryOpen(item: TodayStoryItem): void {
    this.galleryStore
      .ensureMediaLoaded(item)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(() => this.onMediaActivated(item));
  }

  revealMedia(mediaId: string, highlight = true, monthKey?: string): void {
    const card = this.findMediaCardElement(mediaId);
    if (card) {
      this.centerCard(card, highlight);
      return;
    }

    const key =
      monthKey ??
      this.dayGroups()
        .find((group) => group.items.some((item) => item.id === mediaId))
        ?.date.slice(0, 7);
    const metric = this.virtualMonthMetrics().find((candidate) => candidate.key === key);
    if (!metric) {
      this.centerCardWhenRendered(mediaId, highlight, REVEAL_MAX_FRAMES);
      return;
    }

    const layout = key ? this.monthRowLayouts().get(key) : undefined;
    const rowOffset = layout ? findMediaVerticalOffsetInMonth(layout, mediaId) : null;
    const targetLocalTop = rowOffset
      ? Math.max(metric.offset + rowOffset.top + rowOffset.height / 2 - this.viewportHeight() / 2, 0)
      : metric.offset;
    this.scrollDocumentToLocalTop(targetLocalTop);
    this.scrollTop.set(this.readLocalScrollTop());
    this.ensureRenderedMonthsLoaded();
    this.centerCardWhenRendered(mediaId, highlight, REVEAL_MAX_FRAMES);
  }

  onFavoriteToggled(media: MediaRead): void {
    this.galleryStore.toggleFavorite(media).pipe(takeUntilDestroyed(this.destroyRef)).subscribe();
  }

  onMediaSelectionToggled(media: MediaRead): void {
    if (!this.allowSelection()) {
      return;
    }
    this.toggleSelection(media.id);
  }

  onDayHover(date: string | null): void {
    this.hoveredDay.set(date);
  }

  toggleDaySelection(group: JustifiedDayGroup, event?: Event): void {
    if (!this.allowSelection()) {
      return;
    }
    event?.stopPropagation();
    const groupIds = group.rows
      .flatMap((row) => row.items.map((item) => item.media?.id))
      .filter((id): id is string => id !== undefined);
    const set = new Set(this.selectedIds());
    const allSelected = groupIds.every((id) => set.has(id));

    if (allSelected) {
      groupIds.forEach((id) => set.delete(id));
    } else {
      groupIds.forEach((id) => set.add(id));
    }

    this.selectedIds.set(Array.from(set));
  }

  clearSelection(): void {
    this.selectedIds.set([]);
  }

  trashSelection(): Promise<void> {
    return this.bulkActions.trashSelection();
  }

  requestRestoreSelection(): void {
    const ids = this.selectedIds();
    if (ids.length > 0) {
      this.restoreSelected.emit(ids);
    }
  }

  reprocessSelection(): void {
    this.bulkActions.reprocessSelection();
  }

  addSelectionToAlbum(): void {
    this.bulkActions.addSelectionToAlbum();
  }

  editSelectionMetadata(): void {
    this.bulkActions.editSelectionMetadata();
  }

  downloadSelection(): void {
    this.bulkActions.downloadSelection();
  }

  isDaySelected(group: JustifiedDayGroup): boolean {
    const ids = group.rows
      .flatMap((row) => row.items.map((item) => item.media?.id))
      .filter((id): id is string => id !== undefined);
    return ids.length > 0 && ids.every((id) => this.selectedIdSet().has(id));
  }

  isMediaSelected(id: string): boolean {
    return this.selectedIdSet().has(id);
  }

  onJumpRequested(targetKey: string): void {
    this.pendingJumpTargetKey = targetKey;
    this.tryResolvePendingJump();
  }

  onScrollRequested(progress: number): void {
    if (!this.contentPane?.nativeElement) {
      return;
    }

    this.scrollDocumentToLocalTop(this.progressToLocalTop(progress));
    this.scrollTop.set(this.readLocalScrollTop());
    this.scheduleActiveSectionSync();
    this.ensureRenderedMonthsLoaded();
  }

  @HostListener('document:keydown', ['$event'])
  onDocumentKeydown(event: KeyboardEvent): void {
    const target = event.target as HTMLElement | null;
    if (
      target &&
      (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)
    ) {
      return;
    }

    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'a') {
      if (!this.allowSelection()) {
        return;
      }
      event.preventDefault();
      this.selectedIds.set(this.allMediaIds());
      return;
    }

    if (event.key === 'Escape' && this.allowSelection() && this.isSelectionMode()) {
      event.preventDefault();
      this.clearSelection();
    }
  }

  private centerCardWhenRendered(mediaId: string, highlight: boolean, framesLeft: number): void {
    requestAnimationFrame(() => {
      const target = this.findMediaCardElement(mediaId);
      if (target) {
        this.centerCard(target, highlight);
        return;
      }
      if (framesLeft > 0) {
        this.centerCardWhenRendered(mediaId, highlight, framesLeft - 1);
      }
    });
  }

  private toggleSelection(id: string): void {
    this.selectedIds.update((ids) =>
      ids.includes(id) ? ids.filter((existingId) => existingId !== id) : [...ids, id],
    );
  }

  private selectedMedia(): MediaRead[] {
    const selected = this.selectedIdSet();
    return this.dayGroups()
      .flatMap((group) => group.items)
      .filter((media) => selected.has(media.id));
  }

  private reconcileSelection(dayGroups = this.dayGroups()): void {
    const visibleIds = new Set(dayGroups.flatMap((group) => group.items.map((item) => item.id)));
    this.selectedIds.update((ids) => {
      const nextIds = ids.filter((id) => visibleIds.has(id));
      return nextIds.length === ids.length && nextIds.every((id, index) => id === ids[index])
        ? ids
        : nextIds;
    });
  }

  private observeContentWidth(): void {
    const content = this.contentPane?.nativeElement;
    if (!content) {
      return;
    }

    this.syncContentWidth();
    requestAnimationFrame(() => this.syncContentWidth());
    if (typeof ResizeObserver === 'undefined') {
      return;
    }

    this.resizeObserver = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? this.measureContentWidth(content);
      clearTimeout(this.resizeDebounceTimer);
      this.resizeDebounceTimer = setTimeout(() => {
        const nextWidth = Math.max(Math.floor(width), 320);
        if (nextWidth === this.contentWidth()) {
          return;
        }
        this.recordScrollAnchor();
        this.anchorRestorePending = true;
        this.contentWidth.set(nextWidth);
        this.measuredMonthHeights.set({});
        this.measuredDayHeaderWidth = null;
        this.scheduleLayoutSync();
      }, 60);
    });
    this.resizeObserver.observe(content);
  }

  private watchMonthSections(): void {
    if (!this.monthSections) {
      return;
    }

    this.monthSections.changes.pipe(takeUntilDestroyed(this.destroyRef)).subscribe(() => {
      this.tryResolvePendingJump();
      this.scheduleLayoutSync();
    });
    this.scheduleLayoutSync();
  }

  private onNavigationEnd(url: string): void {
    const { mediaId, query } = parseMediaUrl(url);
    if (mediaId !== null) {
      this.openPoint ??= this.captureOpenPoint(mediaId, query);
      return;
    }

    const openPoint = this.openPoint;
    const lastViewedId = this.mediaNavigator.lastViewedId();
    this.openPoint = null;
    this.mediaNavigator.lastViewedId.set(null);
    if (openPoint && openPoint.query === query) {
      this.reconcilePositionAfterClose(openPoint, lastViewedId ?? openPoint.mediaId);
    }
  }

  private captureOpenPoint(mediaId: string, query: string): LayerOpenPoint {
    return {
      mediaId,
      query,
      viewportTop: this.findMediaCardElement(mediaId)?.getBoundingClientRect().top ?? null,
    };
  }

  private reconcilePositionAfterClose(openPoint: LayerOpenPoint, mediaId: string): void {
    const card = this.findMediaCardElement(mediaId);
    if (card && mediaId === openPoint.mediaId && openPoint.viewportTop !== null) {
      const delta = card.getBoundingClientRect().top - openPoint.viewportTop;
      if (Math.abs(delta) > 0.5) {
        window.scrollBy({ top: delta, behavior: 'instant' });
      }
      this.focusCard(card);
      this.recordScrollAnchor();
      return;
    }

    if (card && isElementInViewport(card)) {
      this.focusCard(card);
      this.recordScrollAnchor();
      return;
    }

    this.revealMedia(mediaId, false);
  }

  private centerCard(card: HTMLElement, highlight: boolean): void {
    if (typeof card.scrollIntoView === 'function') {
      card.scrollIntoView({ block: 'center', behavior: 'instant' });
    }
    this.scrollTop.set(this.readLocalScrollTop());
    this.recordScrollAnchor();
    this.focusCard(card);
    if (highlight) {
      this.highlightCard(card);
    }
  }

  private highlightCard(card: HTMLElement): void {
    clearTimeout(this.highlightTimer);
    document
      .querySelectorAll('.media-browser__card--highlight')
      .forEach((element) => element.classList.remove('media-browser__card--highlight'));
    card.classList.add('media-browser__card--highlight');
    this.highlightTimer = setTimeout(
      () => card.classList.remove('media-browser__card--highlight'),
      HIGHLIGHT_DURATION_MS,
    );
  }

  private recordScrollAnchor(): void {
    this.scrollAnchor = findScrollAnchor(this.virtualList?.nativeElement, readDocumentScrollTop());
  }

  private restoreScrollAnchor(): void {
    const pendingShift = this.pendingScrollShift;
    this.pendingScrollShift = 0;
    const delta = computeScrollAnchorRestoreDelta(
      this.scrollAnchor,
      readDocumentScrollTop(),
      pendingShift,
      viewportShowsListElement(this.virtualList?.nativeElement),
    );
    if (delta !== null) {
      window.scrollBy({ top: delta, behavior: 'instant' });
    }

    if (this.virtualList) {
      this.scrollTop.set(this.readLocalScrollTop());
    }
    this.recordScrollAnchor();
  }

  private focusCard(card: HTMLElement): void {
    card.querySelector<HTMLElement>('.media-card')?.focus({ preventScroll: true });
  }

  private findMediaCardElement(mediaId: string): HTMLElement | null {
    if (typeof document === 'undefined') {
      return null;
    }

    const cards = document.querySelectorAll<HTMLElement>('zukan-media-card[data-media-id]');
    return (
      Array.from(cards).find((card) => card.getAttribute('data-media-id') === mediaId) ?? null
    );
  }

  private watchContentScroll(): void {
    const content = this.contentPane?.nativeElement;
    if (!content || this.removeContentScrollListener) {
      return;
    }

    this.zone.runOutsideAngular(() => {
      let frameScheduled = false;
      const flushScroll = () => {
        frameScheduled = false;
        this.scrollFrameId = null;
        this.scrollTop.set(this.readLocalScrollTop());
        this.viewportHeight.set(readViewportHeight(this.contentPane?.nativeElement));
        this.syncActiveSection();
        this.ensureRenderedMonthsLoaded();
        clearTimeout(this.scrollAnchorTimer);
        this.scrollAnchorTimer = setTimeout(() => {
          this.scrollAnchorTimer = undefined;
          this.recordScrollAnchor();
        }, 120);
      };
      const onScroll = () => {
        if (frameScheduled) {
          return;
        }
        frameScheduled = true;
        const id = requestAnimationFrame(flushScroll);
        if (frameScheduled) {
          this.scrollFrameId = id;
        }
      };
      flushScroll();
      window.addEventListener('scroll', onScroll, { passive: true });
      window.addEventListener('resize', onScroll, { passive: true });
      this.removeContentScrollListener = () => {
        window.removeEventListener('scroll', onScroll);
        window.removeEventListener('resize', onScroll);
        frameScheduled = false;
        clearTimeout(this.scrollAnchorTimer);
        this.scrollAnchorTimer = undefined;
        if (this.scrollFrameId != null) {
          cancelAnimationFrame(this.scrollFrameId);
          this.scrollFrameId = null;
        }
        this.removeContentScrollListener = undefined;
      };
    });
  }

  private syncMonthMetrics(): void {
    const content = this.contentPane?.nativeElement;
    const sections = this.monthSections?.toArray() ?? [];
    if (!content || sections.length === 0) {
      this.updateVirtualScrollBounds();
      return;
    }

    if (this.measureDayHeaderHeightOnce(sections)) {
      this.scheduleLayoutSync();
      return;
    }

    const previousHeights = this.measuredMonthHeights();
    const heights: Record<string, number> = { ...previousHeights };
    let heightsChanged = false;
    const loadedCounts = this.loadedCountsByMonth();
    const buckets = new Map(
      this.timeline().map((bucket) => [this.monthKey(bucket.year, bucket.month), bucket] as const),
    );
    for (const ref of sections) {
      const el = ref.nativeElement;
      const key = el.dataset['month'];
      if (!key || el.querySelector('.media-browser__day--skeleton')) {
        continue;
      }

      const measured = el.getBoundingClientRect().height || el.offsetHeight;
      if (measured <= 0) {
        continue;
      }
      const total = buckets.get(key)?.count ?? 0;
      const loaded = loadedCounts.get(key) ?? 0;
      const partial =
        this.galleryStore.monthMap().get(key)?.hasMore && loaded > 0 && total > loaded;
      const nextHeight = partial ? measured * (total / loaded) : measured;
      const prevHeight = previousHeights[key];
      if (prevHeight === undefined || Math.abs(prevHeight - nextHeight) > 0.5) {
        heights[key] = nextHeight;
        heightsChanged = true;
      }
    }

    if (heightsChanged) {
      this.measuredMonthHeights.set(heights);
      this.updateEstimateScale(heights, loadedCounts);
    }
    this.monthMetrics.set(this.renderedMonthMetrics());
    this.updateVirtualScrollBounds();
  }

  private measureDayHeaderHeightOnce(sections: ElementRef<HTMLElement>[]): boolean {
    const currentWidth = this.contentWidth();
    if (this.measuredDayHeaderWidth === currentWidth) {
      return false;
    }

    for (const ref of sections) {
      const el = ref.nativeElement;
      if (el.querySelector('.media-browser__day--skeleton')) {
        continue;
      }
      const header = el.querySelector<HTMLElement>(
        '.media-browser__day:not(.media-browser__day--skeleton) .media-browser__day-header',
      );
      if (!header) {
        continue;
      }
      const rectHeight = header.getBoundingClientRect().height || header.offsetHeight;
      if (rectHeight > 0) {
        const marginBottom =
          typeof getComputedStyle === 'function'
            ? Number.parseFloat(getComputedStyle(header).marginBottom || '0') || 0
            : 0;
        const total = rectHeight + marginBottom;
        if (total > 0) {
          const changed = Math.abs(total - this.measuredDayHeaderHeight()) > 0.5;
          this.measuredDayHeaderWidth = currentWidth;
          if (changed) {
            this.measuredDayHeaderHeight.set(total);
            return true;
          }
          return false;
        }
      }
      break;
    }
    return false;
  }

  private compensateMetricShift(metrics: MonthMetric[]): void {
    const previous = this.previousMetrics;
    this.previousMetrics = metrics;
    const scrollTop = this.scrollTop();
    if (previous.length === 0 || scrollTop <= 0) {
      return;
    }

    const anchorBefore = findActiveMonthMetric(previous, scrollTop);
    const anchorAfter = anchorBefore
      ? metrics.find((metric) => metric.key === anchorBefore.key)
      : undefined;
    if (!anchorBefore || !anchorAfter) {
      return;
    }

    const within = scrollTop - anchorBefore.offset;
    const proportional =
      anchorBefore.height > 0 &&
      this.isUnloadedPosition(anchorBefore.key, within, anchorBefore.height);
    const nextTop = proportional
      ? anchorAfter.offset + within * (anchorAfter.height / anchorBefore.height)
      : anchorAfter.offset + within;
    const shift = nextTop - scrollTop;
    if (Math.abs(shift) <= 0.5) {
      return;
    }

    this.scrollTop.set(Math.max(scrollTop + shift, 0));
    if (proportional) {
      this.scrollAnchor = null;
    }
    if (shift > 0 || typeof window === 'undefined') {
      this.pendingScrollShift += shift;
      this.anchorRestorePending = true;
      return;
    }

    window.scrollBy({ top: shift, behavior: 'instant' });
    if (this.scrollAnchor) {
      this.scrollAnchor = { ...this.scrollAnchor, scrollY: readDocumentScrollTop() };
    }
  }

  private isUnloadedPosition(monthKey: string, within: number, height: number): boolean {
    const state = this.galleryStore.monthMap().get(monthKey);
    if (!state?.loaded) {
      return true;
    }
    if (!state.hasMore) {
      return false;
    }

    const total = Math.max(state.estimatedCount, state.items.length, 1);
    return within > height * (state.items.length / total);
  }

  private loadedCountsByMonth(): Map<string, number> {
    const counts = new Map<string, number>();
    for (const group of this.dayGroups()) {
      const key = group.date.slice(0, 7);
      counts.set(key, (counts.get(key) ?? 0) + group.items.length);
    }
    return counts;
  }

  private updateEstimateScale(
    heights: Record<string, number>,
    loadedCounts: Map<string, number>,
  ): void {
    const next = computeEstimateScale({
      buckets: this.timeline(),
      measuredHeights: heights,
      loadedCounts,
      contentWidth: this.contentWidth(),
      currentScale: this.estimateScale(),
      minScale: MIN_ESTIMATE_SCALE,
      maxScale: MAX_ESTIMATE_SCALE,
    });
    if (next !== null) {
      this.estimateScale.set(next);
    }
  }

  private scheduleActiveSectionSync(): void {
    if (this.frameId != null) {
      return;
    }

    this.frameId = requestAnimationFrame(() => {
      this.frameId = null;
      this.syncActiveSection();
    });
  }

  private scheduleLayoutSync(): void {
    if (this.metricsFrameId != null) {
      return;
    }

    this.metricsFrameId = requestAnimationFrame(() => {
      this.metricsFrameId = null;
      this.syncMonthMetrics();
      this.syncActiveSection();
    });
  }

  private syncActiveSection(): void {
    const metrics = this.virtualMonthMetrics();
    if (!this.contentPane?.nativeElement || metrics.length === 0) {
      this.activeYear.set(null);
      this.activeMonthKey.set(null);
      this.activeTimelineProgress.set(null);
      return;
    }

    const scrollTop = this.readLocalScrollTop();
    this.scrollTop.set(scrollTop);
    const activeMetric = findActiveMonthMetric(metrics, scrollTop);

    this.activeTimelineProgress.set(this.localTopToProgress(scrollTop) * 100);
    this.activeYear.set(activeMetric?.year ?? null);
    this.activeMonthKey.set(activeMetric?.key ?? null);
  }

  private progressToLocalTop(progress: number): number {
    return progressToLocalTop(
      progress,
      this.virtualMonthMetrics(),
      this.timeline(),
      this.totalVirtualHeight(),
      this.maxScrollTop(),
    );
  }

  private localTopToProgress(localTop: number): number {
    return localTopToProgress(
      localTop,
      this.virtualMonthMetrics(),
      this.timeline(),
      this.totalVirtualHeight(),
      this.maxScrollTop(),
    );
  }

  private tryResolvePendingJump(): void {
    const targetKey = this.pendingJumpTargetKey;
    if (!targetKey) {
      return;
    }

    const months = this.timelineEntries().flatMap((entry) => entry.months);
    const target = months.find((m) => this.monthKey(m.year, m.month) === targetKey);
    if (!target) {
      this.pendingJumpTargetKey = null;
      return;
    }

    this.galleryStore
      .ensureMonthWindow(targetKey)
      .pipe(takeUntilDestroyed(this.destroyRef), catchError(() => EMPTY))
      .subscribe(() => this.scheduleLayoutSync());

    const targetElement =
      typeof document !== 'undefined' ? document.getElementById(target.anchorId) : null;
    const targetHasLoadedDays = this.dayGroups().some(
      (group) => group.date.slice(0, 7) === targetKey,
    );
    if (
      targetElement &&
      targetHasLoadedDays &&
      !targetElement.querySelector('.media-browser__day--skeleton')
    ) {
      this.scrollElementIntoDocumentView(targetElement);
      this.schedulePendingJumpFinalize(targetKey, target.anchorId);
      return;
    }

    if (this.scrollToAnchor(target.anchorId)) {
      this.schedulePendingJumpRetry();
      return;
    }

    const rendered = months.filter((m) => m.rendered);
    if (rendered.length === 0) {
      this.pendingJumpTargetKey = null;
      return;
    }

    const nearest = rendered.reduce<GalleryTimelineMonth>(
      (best, m) =>
        Math.abs(m.position - target.position) < Math.abs(best.position - target.position)
          ? m
          : best,
      rendered[0]!,
    );

    if (this.scrollToAnchor(nearest.anchorId)) {
      this.pendingJumpTargetKey = null;
    }
  }

  private scrollToAnchor(anchorId: string): boolean {
    const content = this.scrollOrigin();
    if (!content) {
      return false;
    }

    const cachedMonthMetric = this.virtualMonthMetrics().find(
      (metric) => this.monthSectionId(metric.year, metric.month) === anchorId,
    );
    const target = typeof document !== 'undefined' ? document.getElementById(anchorId) : null;
    if (!cachedMonthMetric && !target) {
      return false;
    }
    const nextTop = target
      ? this.measureOffsetWithinContent(target, content)
      : cachedMonthMetric!.offset;
    this.scrollDocumentToLocalTop(nextTop);
    this.scrollTop.set(this.readLocalScrollTop());
    this.scheduleActiveSectionSync();
    this.ensureRenderedMonthsLoaded();
    return true;
  }

  private scrollElementIntoDocumentView(target: HTMLElement): void {
    if (typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ block: 'start', inline: 'nearest', behavior: 'auto' });
    } else {
      const content = this.scrollOrigin();
      if (content) {
        this.scrollDocumentToLocalTop(this.measureOffsetWithinContent(target, content));
      }
    }
    this.recordScrollAnchor();
    this.scrollTop.set(this.readLocalScrollTop());
    this.scheduleActiveSectionSync();
    this.ensureRenderedMonthsLoaded();
  }

  private schedulePendingJumpRetry(): void {
    if (this.pendingJumpRetryTimer) {
      return;
    }

    this.pendingJumpRetryTimer = setTimeout(() => {
      this.pendingJumpRetryTimer = undefined;
      this.tryResolvePendingJump();
    }, 0);
  }

  private schedulePendingJumpFinalize(targetKey: string, anchorId: string): void {
    if (this.pendingJumpFinalizeTimer) {
      return;
    }

    let attempts = 0;
    const correct = () => {
      if (this.pendingJumpTargetKey !== targetKey) {
        this.pendingJumpFinalizeTimer = undefined;
        return;
      }

      const target = typeof document !== 'undefined' ? document.getElementById(anchorId) : null;
      if (target) {
        this.scrollElementIntoDocumentView(target);
      } else {
        this.scrollToAnchor(anchorId);
      }
      attempts += 1;
      if (attempts < 4) {
        this.pendingJumpFinalizeTimer = setTimeout(correct, attempts * 160);
        return;
      }

      this.pendingJumpFinalizeTimer = undefined;
      this.pendingJumpTargetKey = null;
    };

    this.pendingJumpFinalizeTimer = setTimeout(correct, 80);
  }

  private measureOffsetWithinContent(target: HTMLElement, content: HTMLElement): number {
    return measureElementOffsetWithinContent(target, content);
  }

  private formatMonthLabel(year: number, month: number): string {
    return MediaBrowserComponent.MONTH_FORMAT.format(
      new Date(`${year}-${String(month).padStart(2, '0')}-01T00:00:00Z`),
    );
  }

  private syncContentWidth(): void {
    const content = this.contentPane?.nativeElement;
    if (content) {
      this.contentWidth.set(this.measureContentWidth(content));
    }
  }

  private updateVirtualScrollBounds(): void {
    if (!this.contentPane?.nativeElement) {
      return;
    }

    const viewportHeight = readViewportHeight(this.contentPane.nativeElement);
    this.viewportHeight.set(viewportHeight);
    this.scrollTop.set(this.readLocalScrollTop());
    const nextMaxScrollTop = Math.max(this.totalVirtualHeight() - viewportHeight, 0);
    if (nextMaxScrollTop !== this.maxScrollTop()) {
      this.maxScrollTop.set(nextMaxScrollTop);
    }
  }

  private ensureRenderedMonthsLoaded(): void {
    if (this.timeline().length === 0) {
      return;
    }

    const visibleTo = this.scrollTop() + this.viewportHeight();
    let capturedAnchorForBatch = false;
    for (const metric of this.renderedMonthMetrics()) {
      if (metric.offset > visibleTo) {
        continue;
      }
      const monthState = this.galleryStore.monthMap().get(metric.key);
      const total = Math.max(monthState?.estimatedCount ?? 0, monthState?.items.length ?? 0, 1);
      const loadedBottom =
        metric.offset + metric.height * ((monthState?.items.length ?? 0) / total);
      const shouldLoadMore = Boolean(
        monthState?.loaded &&
          monthState.hasMore &&
          !monthState.loading &&
          visibleTo + 800 > loadedBottom,
      );
      const shouldLoadInitial = !monthState?.loaded && !monthState?.loading;
      if ((shouldLoadMore || shouldLoadInitial) && !capturedAnchorForBatch) {
        this.recordScrollAnchor();
        capturedAnchorForBatch = true;
      }
      const request = shouldLoadMore
        ? this.galleryStore.loadMoreForMonth(metric.key)
        : this.galleryStore.ensureMonthWindow(metric.key);

      request.pipe(takeUntilDestroyed(this.destroyRef), catchError(() => EMPTY)).subscribe((page) => {
        if (page) {
          this.anchorRestorePending = true;
        }
        this.scheduleLayoutSync();
      });
    }
  }

  private measureContentWidth(content: HTMLElement): number {
    const measured = Math.max(
      content.clientWidth,
      content.offsetWidth,
      Math.floor(content.getBoundingClientRect().width),
    );
    return Math.max(measured, 320);
  }

  private browserDocumentTop(): number {
    const origin = this.scrollOrigin();
    if (!origin || typeof document === 'undefined') {
      return 0;
    }
    return origin.getBoundingClientRect().top + readDocumentScrollTop();
  }

  private scrollOrigin(): HTMLElement | null {
    return this.virtualList?.nativeElement ?? this.contentPane?.nativeElement ?? null;
  }

  private readLocalScrollTop(): number {
    return Math.max(readDocumentScrollTop() - this.browserDocumentTop(), 0);
  }

  private scrollDocumentToLocalTop(localTop: number): void {
    if (typeof window === 'undefined') {
      return;
    }
    const top = this.browserDocumentTop() + Math.max(localTop, 0);
    window.scrollTo({ top, behavior: 'auto' });
    this.recordScrollAnchor();
  }
}
