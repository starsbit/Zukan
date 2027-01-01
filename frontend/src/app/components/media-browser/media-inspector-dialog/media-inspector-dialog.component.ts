import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  HostListener,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
  untracked,
  viewChild,
} from '@angular/core';
import { BreakpointObserver } from '@angular/cdk/layout';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { FormControl, ReactiveFormsModule } from '@angular/forms';
import { MatAutocompleteModule } from '@angular/material/autocomplete';
import { MatButtonModule } from '@angular/material/button';
import { MatCardModule } from '@angular/material/card';
import { MatChipsModule } from '@angular/material/chips';
import { MAT_DIALOG_DATA, MatDialogModule, MatDialogRef } from '@angular/material/dialog';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatIconModule } from '@angular/material/icon';
import { MatInputModule } from '@angular/material/input';
import { MatProgressSpinnerModule } from '@angular/material/progress-spinner';
import { MatSelectModule } from '@angular/material/select';
import { MatSnackBar, MatSnackBarModule } from '@angular/material/snack-bar';
import { debounceTime, distinctUntilChanged, Observable, of, switchMap } from 'rxjs';
import {
  MediaDetail,
  MediaRead,
  MediaType,
  RelatedMediaRead,
} from '../../../models/media';
import { ImportBatchRecommendationSuggestionRead } from '../../../models/processing';
import { MediaEntityType } from '../../../models/relations';
import { CharacterSuggestion, SeriesSuggestion, TagRead } from '../../../models/tags';
import { GalleryStore } from '../../../services/gallery.store';
import { MediaService } from '../../../services/media.service';
import { TagsClientService } from '../../../services/web/tags-client.service';
import { UserStore } from '../../../services/user.store';
import {
  MetadataFilterChipComponent,
  MetadataFilterSelection,
} from '../../shared/metadata-filter-chip/metadata-filter-chip.component';
import {
  formatDateTime,
  formatMetadataName,
  formatMediaType,
} from '../../../utils/media-display.utils';
import { buildCharacterFeedbackPayloads } from '../../../utils/classification-feedback.utils';
import { commaSeparatedPasteValues } from '../../../utils/comma-separated-paste.utils';
import { populateMediaDragData } from '../../../utils/media-drag.utils';
import { GesturePoint, MediaInspectorChromeController } from './media-inspector-chrome';
import {
  MediaZoomPanController,
  isEditableTarget,
  isInteractiveTarget,
  isMediaTarget,
} from './media-inspector-gestures';
import {
  CLASSIFICATION_OVERRIDE_OPTIONS,
  InspectorField,
  MetadataDraft,
  buildEntityDisplayItems,
  buildExternalRefItems,
  buildInspectorMetadataFields,
  buildInspectorUploadFields,
  buildMediaUpdatePayload,
  buildMetadataDraftFromMedia,
  createEmptyMetadataDraft,
  normalizeChipValue,
  resolveRelatedPreviewUrls,
} from './media-inspector-metadata.utils';

export interface MediaInspectorDialogData {
  items: MediaRead[];
  activeMediaId: string;
}

@Component({
  selector: 'zukan-media-inspector-dialog',
  standalone: true,
  host: { '[class.inspector--page-scroll]': 'pageScrollEnabled()' },
  imports: [
    MatAutocompleteModule,
    MatButtonModule,
    MatCardModule,
    MatChipsModule,
    MatDialogModule,
    MatFormFieldModule,
    MatIconModule,
    MatInputModule,
    MatProgressSpinnerModule,
    MatSelectModule,
    MatSnackBarModule,
    MetadataFilterChipComponent,
    ReactiveFormsModule,
  ],
  templateUrl: './media-inspector-dialog.component.html',
  styleUrl: './media-inspector-dialog.component.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class MediaInspectorDialogComponent {
  private static readonly MOBILE_QUERY = '(max-width: 820px)';

  private readonly destroyRef = inject(DestroyRef);
  private readonly breakpointObserver = inject(BreakpointObserver);
  private readonly dialogRef = inject(MatDialogRef<MediaInspectorDialogComponent>, {
    optional: true,
  });
  protected readonly data = inject<MediaInspectorDialogData | null>(MAT_DIALOG_DATA, {
    optional: true,
  });
  private readonly galleryStore = inject(GalleryStore);
  private readonly mediaService = inject(MediaService);
  private readonly snackBar = inject(MatSnackBar);
  private readonly tagsClient = inject(TagsClientService);
  private readonly userStore = inject(UserStore);
  private readonly zoomStage = viewChild<ElementRef<HTMLElement>>('zoomStage');

  readonly activeMediaId = input<string | null>(null);
  readonly pageScrollEnabled = input(false);
  readonly prefetchedDetail = input<MediaDetail | null>(null);
  readonly initialItems = input<MediaRead[] | null>(null, { alias: 'items' });
  readonly activeMediaChanged = output<string>();
  readonly relatedPostSelected = output<MediaRead>();
  readonly closeRequested = output<void>();
  readonly metadataFilterSelected = output<MetadataFilterSelection>();
  readonly mediaUpdated = output<MediaRead>();

  readonly items = signal<MediaRead[]>([]);
  readonly activeIndex = signal(0);
  readonly detail = signal<MediaDetail | null>(null);
  readonly mediaUrl = signal<string | null>(null);
  readonly posterUrl = signal<string | null>(null);
  readonly detailError = signal('');
  readonly fileError = signal('');
  readonly loadingDetail = signal(true);
  readonly loadingFile = signal(true);
  readonly editing = signal(false);
  readonly saving = signal(false);
  readonly favoritePending = signal(false);
  readonly avatarPending = signal(false);
  readonly isMobile = signal(false);
  readonly mobileDetailsOpen = signal(false);
  readonly tagSuggestions = signal<TagRead[]>([]);
  readonly characterSuggestions = signal<CharacterSuggestion[]>([]);
  readonly seriesSuggestions = signal<SeriesSuggestion[]>([]);
  readonly fallbackCharacterSuggestions = signal<ImportBatchRecommendationSuggestionRead[]>([]);
  readonly fallbackSeriesSuggestions = signal<ImportBatchRecommendationSuggestionRead[]>([]);
  readonly relatedPreviewUrls = signal<Record<string, string>>({});
  readonly relatedPreviewFailed = signal<Record<string, boolean>>({});
  readonly stackItems = signal<MediaRead[]>([]);
  readonly stackCoverId = signal<string | null>(null);
  readonly stackPending = signal(false);
  readonly draft = signal<MetadataDraft>(createEmptyMetadataDraft());

  readonly tagInputControl = new FormControl('', { nonNullable: true });
  readonly characterInputControl = new FormControl('', { nonNullable: true });
  readonly seriesInputControl = new FormControl('', { nonNullable: true });

  readonly chrome = new MediaInspectorChromeController();
  readonly chromeVisible = this.chrome.chromeVisible;
  readonly favoriteFeedback = this.chrome.favoriteFeedback;

  readonly gestures: MediaZoomPanController = new MediaZoomPanController({
    getStage: () => this.zoomStage()?.nativeElement ?? null,
    isImage: () => this.isImage(),
    isMobile: () => this.isMobile(),
    isLoading: () => this.loading(),
    hasMediaUrl: () => !!this.mediaUrl(),
    isMediaDraggable: (): boolean => this.mediaDraggable(),
    revealChrome: () => this.chrome.revealChrome(),
    onSwipePrev: () => this.previous(),
    onSwipeNext: () => this.next(),
    onSheetSwipeChange: (open) => this.mobileDetailsOpen.set(open),
  });
  readonly zoom = this.gestures.zoom;
  readonly panX = this.gestures.panX;
  readonly panY = this.gestures.panY;
  readonly dragging = this.gestures.dragging;
  readonly imageTransform = this.gestures.imageTransform;

  readonly activeItem = computed(() => this.items()[this.activeIndex()] ?? this.items()[0] ?? null);
  readonly classificationOverrideOptions = CLASSIFICATION_OVERRIDE_OPTIONS;
  readonly media = computed<MediaRead | MediaDetail>(() => this.detail() ?? this.activeItem()!);
  readonly title = computed(() => this.media().original_filename ?? this.media().filename);
  readonly isVideo = computed(() => this.media().media_type === MediaType.VIDEO);
  readonly isImage = computed(() => !this.isVideo());
  readonly hasPrevious = computed(() => this.activeIndex() > 0);
  readonly hasNext = computed(() => this.activeIndex() < this.items().length - 1);
  readonly loading = computed(() => this.loadingDetail() || this.loadingFile());
  readonly mediaLoadError = computed(() => this.fileError() || '');
  readonly mediaDraggable = computed<boolean>(
    () => this.isImage() && !this.isMobile() && this.zoom() <= 1 && !!this.mediaUrl(),
  );
  readonly detailsVisible = computed(() => !this.isMobile() || this.mobileDetailsOpen());
  readonly mobileDetailsLabel = computed(() =>
    this.mobileDetailsOpen() ? 'Hide details' : 'Details',
  );
  readonly isFavorited = computed(() => this.media().is_favorited);
  readonly isAvatar = computed(() => this.userStore.avatarMediaId() === this.media().id);
  readonly metadataFields = computed<InspectorField[]>(() =>
    buildInspectorMetadataFields(this.media()),
  );
  readonly uploadFields = computed<InspectorField[]>(() =>
    buildInspectorUploadFields(this.media()),
  );
  readonly characters = computed(() =>
    buildEntityDisplayItems(this.detail(), MediaEntityType.CHARACTER),
  );
  readonly series = computed(() =>
    buildEntityDisplayItems(this.detail(), MediaEntityType.SERIES),
  );
  readonly externalRefs = computed(() => buildExternalRefItems(this.detail()));
  readonly tags = computed(() => this.media().tags);
  readonly detectedText = computed(() => {
    const media = this.media();
    return media.ocr_text_override?.trim() || media.ocr_text?.trim() || '';
  });
  readonly detectedOcrText = computed(() => this.media().ocr_text?.trim() || '');
  readonly editableOcrValue = computed(() => this.draft().ocrTextOverride);
  readonly editableTags = computed(() => this.draft().tags);
  readonly editableCharacters = computed(() => this.draft().characterNames);
  readonly editableSeries = computed(() => this.draft().seriesNames);
  readonly relatedPosts = computed(() => this.detail()?.related_posts ?? []);
  readonly isStackCover = computed(() => {
    const cover = this.stackCoverId();
    return !!cover && cover === this.media().id;
  });

  private loadRequestId = 0;
  private relatedPreviewRequestId = 0;
  private classificationSuggestionsRequestId = 0;
  private classificationSuggestionsMediaId: string | null = null;
  private loadingClassificationSuggestionsMediaId: string | null = null;
  private loadedMediaId: string | null = null;

  constructor() {
    effect(() => {
      const items = this.initialItems() ?? this.data?.items ?? [];
      const activeMediaId =
        this.activeMediaId() ?? this.data?.activeMediaId ?? items[0]?.id ?? null;
      untracked(() => this.configureMedia(items, activeMediaId));
    });

    this.breakpointObserver
      .observe(MediaInspectorDialogComponent.MOBILE_QUERY)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(({ matches }) => {
        this.isMobile.set(matches);
        if (matches) {
          this.mobileDetailsOpen.set(false);
        }
      });

    this.connectAutocomplete(
      this.tagInputControl,
      (query) => this.tagsClient.list({ q: query, page_size: 8 }).pipe(switchMap((r) => of(r.items))),
      (items) => {
        const selected = new Set(this.draft().tags);
        this.tagSuggestions.set(items.filter((tag) => !selected.has(tag.name)));
      },
    );
    this.connectAutocomplete(
      this.characterInputControl,
      (query) => this.mediaService.getCharacterSuggestions(query, 8),
      (items) => {
        const selected = new Set(this.draft().characterNames);
        this.characterSuggestions.set(items.filter((item) => !selected.has(item.name)));
      },
    );
    this.connectAutocomplete(
      this.seriesInputControl,
      (query) => this.mediaService.getSeriesSuggestions(query, 8),
      (items) => {
        const selected = new Set(this.draft().seriesNames);
        this.seriesSuggestions.set(items.filter((item) => !selected.has(item.name)));
      },
    );
  }

  ngOnDestroy(): void {
    this.chrome.destroy();
  }

  close(): void {
    this.dialogRef?.close();
    this.closeRequested.emit();
  }

  previous(): void {
    if (this.hasPrevious()) {
      this.navigateTo(this.activeIndex() - 1);
    }
  }

  next(): void {
    if (this.hasNext()) {
      this.navigateTo(this.activeIndex() + 1);
    }
  }

  beginEdit(): void {
    this.resetDraftFromCurrentMedia();
    this.editing.set(true);
    this.loadFallbackClassificationSuggestionsForActiveItem();
    if (this.isMobile()) {
      this.mobileDetailsOpen.set(true);
    }
  }

  cancelEdit(): void {
    this.resetDraftFromCurrentMedia();
    this.editing.set(false);
    this.clearFallbackClassificationSuggestions();
  }

  toggleMobileDetails(): void {
    if (!this.isMobile()) {
      return;
    }
    this.chrome.revealChrome();
    this.mobileDetailsOpen.update((open) => !open);
  }

  onSheetToggleClick(event?: Event): void {
    if (this.gestures.shouldIgnoreSheetToggleClick()) {
      event?.preventDefault();
      return;
    }
    this.toggleMobileDetails();
  }

  onViewerPointerDown(event: PointerEvent): void {
    if (isInteractiveTarget(event.target)) {
      this.chrome.revealChrome();
    }
  }

  onViewerPointerMove(event: PointerEvent): void {
    if (event.pointerType === 'mouse' || this.gestures.hasActivePointer(event.pointerId)) {
      this.chrome.revealChrome();
    }
  }

  onViewerSurfaceClick(event: Event): void {
    if (isInteractiveTarget(event.target)) {
      this.chrome.revealChrome();
      return;
    }

    if (this.isMobile() && this.isImage() && isMediaTarget(event.target)) {
      this.chrome.handleMobileMediaTap(
        event,
        (e) => this.gestures.clientPointFromEvent(e),
        (point) => this.commitFavoriteToggle(false, point),
      );
      return;
    }

    if (!this.isMobile() && this.isImage() && isMediaTarget(event.target)) {
      if (this.gestures.consumeSuppressedMediaClick()) {
        return;
      }
      const mouseEvent = event as MouseEvent;
      this.chrome.revealChrome();
      this.gestures.toggleZoom(mouseEvent.clientX, mouseEvent.clientY);
      return;
    }

    if (this.chromeVisible()) {
      this.chrome.hideChrome();
      return;
    }

    this.chrome.revealChrome();
  }

  toggleFavorite(): void {
    this.commitFavoriteToggle(false);
  }

  toggleAvatar(): void {
    const removing = this.isAvatar();
    const request = removing
      ? this.userStore.clearAvatar()
      : this.userStore.setAvatar(this.media().id);

    this.avatarPending.set(true);
    request.pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: () => {
        this.avatarPending.set(false);
        this.snackBar.open(
          removing ? 'Profile picture removed.' : 'Profile picture updated.',
          'Close',
          { duration: 3000 },
        );
      },
      error: () => {
        this.avatarPending.set(false);
        this.snackBar.open('Could not update profile picture. Please try again.', 'Close', {
          duration: 4000,
        });
      },
    });
  }

  onSheetHandlePointerDown(event: PointerEvent): void {
    this.gestures.onSheetHandlePointerDown(event);
  }

  addTypedTag(): void {
    this.commitChip('tags', this.tagInputControl, this.tagInputControl.getRawValue());
  }

  addTypedCharacter(): void {
    this.commitChip(
      'characterNames',
      this.characterInputControl,
      this.characterInputControl.getRawValue(),
    );
  }

  addTypedSeries(): void {
    this.commitChip('seriesNames', this.seriesInputControl, this.seriesInputControl.getRawValue());
  }

  addTypedTagFromEvent(event: Event): void {
    event.preventDefault();
    this.addTypedTag();
  }

  addTypedCharacterFromEvent(event: Event): void {
    event.preventDefault();
    this.addTypedCharacter();
  }

  addTypedSeriesFromEvent(event: Event): void {
    event.preventDefault();
    this.addTypedSeries();
  }

  onTagPaste(event: ClipboardEvent): void {
    this.handleChipPaste(event, 'tags', this.tagInputControl, () => this.tagSuggestions.set([]));
  }

  onCharacterPaste(event: ClipboardEvent): void {
    this.handleChipPaste(event, 'characterNames', this.characterInputControl, () =>
      this.characterSuggestions.set([]),
    );
  }

  onSeriesPaste(event: ClipboardEvent): void {
    this.handleChipPaste(event, 'seriesNames', this.seriesInputControl, () =>
      this.seriesSuggestions.set([]),
    );
  }

  selectTag(tagName: string): void {
    this.commitChip('tags', this.tagInputControl, tagName);
  }

  selectCharacter(characterName: string): void {
    this.commitChip('characterNames', this.characterInputControl, characterName);
  }

  selectSeries(seriesName: string): void {
    this.commitChip('seriesNames', this.seriesInputControl, seriesName);
  }

  removeTag(tag: string): void {
    this.removeChip('tags', tag);
  }

  removeCharacter(characterName: string): void {
    this.removeChip('characterNames', characterName);
  }

  removeSeries(seriesName: string): void {
    this.removeChip('seriesNames', seriesName);
  }

  onOcrOverrideInput(event: Event): void {
    const target = event.target as HTMLTextAreaElement | null;
    if (target) {
      this.updateOcrOverride(target.value);
    }
  }

  updateOcrOverride(value: string): void {
    this.draft.update((draft) => ({ ...draft, ocrTextOverride: value }));
  }

  updateNsfwOverride(value: boolean | null): void {
    this.draft.update((draft) => ({ ...draft, nsfwOverride: value }));
  }

  updateSensitiveOverride(value: boolean | null): void {
    this.draft.update((draft) => ({ ...draft, sensitiveOverride: value }));
  }

  save(): void {
    const media = this.media();
    if (this.saving() || !media) {
      return;
    }

    this.chrome.revealChrome();
    this.saving.set(true);
    const draft = this.draft();

    this.mediaService
      .update(media.id, buildMediaUpdatePayload(draft, media.version))
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (updated) => {
          this.detail.set(updated);
          this.replaceActiveItem(updated);
          this.galleryStore.patchItem(updated);
          this.recordCharacterFeedbackForSave(media.id, draft.characterNames);
          this.resetDraftFromMedia(updated);
          this.editing.set(false);
          this.clearFallbackClassificationSuggestions();
          this.saving.set(false);
          this.snackBar.open('Media metadata updated.', 'Close', { duration: 3000 });
        },
        error: (error: { status?: number }) => {
          this.saving.set(false);
          const message =
            error?.status === 409
              ? 'This media changed elsewhere. Reload and try again.'
              : 'Could not save media metadata. Please try again.';
          this.snackBar.open(message, 'Close', { duration: 4000 });
        },
      });
  }

  onWheelZoom(event: WheelEvent): void {
    this.gestures.onWheelZoom(event);
  }

  onMediaDragStart(event: DragEvent): void {
    const url = this.mediaUrl();
    if (!this.mediaDraggable() || !url) {
      event.preventDefault();
      return;
    }

    this.gestures.markSuppressMediaClick();
    populateMediaDragData(event.dataTransfer, this.media(), url);
  }

  onStagePointerDown(event: PointerEvent): void {
    this.gestures.onStagePointerDown(event);
  }

  @HostListener('document:pointermove', ['$event'])
  onPointerMove(event: PointerEvent): void {
    this.gestures.onPointerMove(event);
  }

  @HostListener('document:pointerup', ['$event'])
  @HostListener('document:pointercancel', ['$event'])
  stopPointerInteraction(event: PointerEvent): void {
    this.gestures.stopPointerInteraction(event);
  }

  @HostListener('document:keydown', ['$event'])
  onKeydown(event: KeyboardEvent): void {
    this.chrome.revealChrome();
    if (event.key === 'Escape') {
      this.close();
      return;
    }

    if (isEditableTarget(event.target)) {
      return;
    }

    if (event.key === 'ArrowLeft') {
      event.preventDefault();
      this.previous();
    } else if (event.key === 'ArrowRight') {
      event.preventDefault();
      this.next();
    }
  }

  trackByLabel(_: number, field: InspectorField): string {
    return field.label;
  }

  displayMetadataName(value: string): string {
    return formatMetadataName(value);
  }

  suggestionLabel(suggestion: ImportBatchRecommendationSuggestionRead): string {
    return `${this.displayMetadataName(suggestion.name)} · ${Math.round(suggestion.confidence * 100)}%`;
  }

  suggestionTitle(suggestion: ImportBatchRecommendationSuggestionRead): string {
    return suggestion.explanation || `${Math.round(suggestion.confidence * 100)}% confidence`;
  }

  relatedPostTitle(post: RelatedMediaRead): string {
    return post.original_filename ?? post.filename;
  }

  relatedPostSubtitle(post: RelatedMediaRead): string {
    return [formatMediaType(post.media_type), formatDateTime(post.metadata.captured_at)]
      .filter(Boolean)
      .join(' • ');
  }

  relatedPostSimilarity(post: RelatedMediaRead): string {
    return `${Math.round(post.similarity * 100)}%`;
  }

  relatedPostPreviewUrl(post: RelatedMediaRead): string | null {
    return this.relatedPreviewUrls()[post.id] ?? null;
  }

  relatedPostPreviewFailed(post: RelatedMediaRead): boolean {
    return !!this.relatedPreviewFailed()[post.id];
  }

  openRelatedPost(post: RelatedMediaRead): void {
    if (!this.dialogRef) {
      this.relatedPostSelected.emit(post);
      return;
    }

    const existingIndex = this.items().findIndex((item) => item.id === post.id);
    if (existingIndex >= 0) {
      this.navigateTo(existingIndex);
      return;
    }

    const nextIndex = this.items().length;
    this.items.update((items) => [...items, post]);
    this.navigateTo(nextIndex);
  }

  onMetadataFilterSelected(selection: MetadataFilterSelection): void {
    this.metadataFilterSelected.emit(selection);
  }

  onMediaFileError(): void {
    this.fileError.set('Unable to load the media file.');
    this.loadingFile.set(false);
  }

  onRelatedPreviewError(mediaId: string): void {
    this.relatedPreviewUrls.update((urls) => {
      if (!(mediaId in urls)) {
        return urls;
      }
      const next = { ...urls };
      delete next[mediaId];
      return next;
    });
    this.relatedPreviewFailed.update((failed) => ({ ...failed, [mediaId]: true }));
  }

  resetZoom(): void {
    this.gestures.resetZoom();
  }

  private recordCharacterFeedbackForSave(mediaId: string, characterNames: string[]): void {
    const payloads = buildCharacterFeedbackPayloads(
      mediaId,
      characterNames,
      this.fallbackCharacterSuggestions(),
    );
    if (payloads.length === 0) {
      return;
    }

    const recordFeedback = this.mediaService.recordLibraryClassificationFeedbackBulk?.bind(
      this.mediaService,
    );
    if (!recordFeedback) {
      return;
    }
    recordFeedback({ items: payloads })
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({ error: () => undefined });
  }

  private navigateTo(index: number): void {
    if (index < 0 || index >= this.items().length) {
      return;
    }

    const item = this.items()[index];
    if (!item) {
      return;
    }

    this.chrome.revealChrome();
    this.activeIndex.set(index);
    this.activeMediaChanged.emit(item.id);
    this.editing.set(false);
    this.gestures.resetViewport();
    this.beginLoadForActiveItem();
    this.resetDraftFromCurrentMedia();
  }

  private configureMedia(items: MediaRead[], activeMediaId: string | null): void {
    if (!activeMediaId || items.length === 0) {
      return;
    }

    const nextItems = [...items];
    const nextIndex = Math.max(0, nextItems.findIndex((item) => item.id === activeMediaId));
    this.items.set(nextItems);
    this.activeIndex.set(nextIndex);
    if (this.loadedMediaId === nextItems[nextIndex]?.id) {
      return;
    }

    this.editing.set(false);
    this.gestures.resetViewport();
    this.beginLoadForActiveItem();
    this.resetDraftFromCurrentMedia();
    this.chrome.revealChrome();
  }

  private beginLoadForActiveItem(): void {
    const media = this.activeItem();
    if (!media) {
      return;
    }

    this.chrome.revealChrome();
    this.loadedMediaId = media.id;
    const requestId = ++this.loadRequestId;
    this.detail.set(null);
    this.mediaUrl.set(null);
    this.posterUrl.set(null);
    this.detailError.set('');
    this.fileError.set('');
    this.loadingDetail.set(true);
    this.loadingFile.set(false);
    this.clearFallbackClassificationSuggestions();
    this.clearRelatedPreviews();
    this.stackItems.set([]);
    this.stackCoverId.set(null);

    const lockedVersion = media.version;
    this.mediaUrl.set(this.mediaService.buildFileUrl(media.id, lockedVersion));
    this.posterUrl.set(
      media.media_type === MediaType.VIDEO
        ? this.mediaService.buildPosterUrl(media.id, lockedVersion)
        : null,
    );

    const prefetched = this.prefetchedDetail();
    (prefetched?.id === media.id ? of(prefetched) : this.mediaService.get(media.id))
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (detail) => {
          if (requestId !== this.loadRequestId) {
            return;
          }
          this.detail.set(detail);
          this.replaceActiveItem(detail);
          this.resetDraftFromMedia(detail);
          this.loadRelatedPreviews(detail.related_posts ?? []);
          this.loadStack(detail, requestId);
          this.loadingDetail.set(false);
        },
        error: () => {
          if (requestId !== this.loadRequestId) {
            return;
          }
          this.detailError.set('Unable to load media details.');
          this.loadingDetail.set(false);
        },
      });
  }

  private loadFallbackClassificationSuggestionsForActiveItem(): void {
    const media = this.activeItem();
    if (
      !media ||
      this.classificationSuggestionsMediaId === media.id ||
      this.loadingClassificationSuggestionsMediaId === media.id
    ) {
      return;
    }

    const getClassificationSuggestions =
      this.mediaService.getLibraryClassificationSuggestions?.bind(this.mediaService);
    if (!getClassificationSuggestions) {
      return;
    }

    const loadRequestId = this.loadRequestId;
    const suggestionRequestId = ++this.classificationSuggestionsRequestId;
    this.loadingClassificationSuggestionsMediaId = media.id;

    getClassificationSuggestions(media.id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (response) => {
          if (
            loadRequestId !== this.loadRequestId ||
            suggestionRequestId !== this.classificationSuggestionsRequestId ||
            media.id !== this.activeItem()?.id
          ) {
            return;
          }
          this.fallbackCharacterSuggestions.set(response.suggested_characters ?? []);
          this.fallbackSeriesSuggestions.set(response.suggested_series ?? []);
          this.classificationSuggestionsMediaId = media.id;
          this.loadingClassificationSuggestionsMediaId = null;
        },
        error: () => {
          if (
            loadRequestId !== this.loadRequestId ||
            suggestionRequestId !== this.classificationSuggestionsRequestId ||
            media.id !== this.activeItem()?.id
          ) {
            return;
          }
          this.fallbackCharacterSuggestions.set([]);
          this.fallbackSeriesSuggestions.set([]);
          this.classificationSuggestionsMediaId = media.id;
          this.loadingClassificationSuggestionsMediaId = null;
        },
      });
  }

  private clearFallbackClassificationSuggestions(): void {
    this.classificationSuggestionsRequestId++;
    this.classificationSuggestionsMediaId = null;
    this.loadingClassificationSuggestionsMediaId = null;
    this.fallbackCharacterSuggestions.set([]);
    this.fallbackSeriesSuggestions.set([]);
  }

  private connectAutocomplete<T>(
    control: FormControl<string>,
    fetch: (query: string) => Observable<T[]>,
    onResult: (items: T[]) => void,
  ): void {
    control.valueChanges
      .pipe(
        debounceTime(150),
        distinctUntilChanged(),
        switchMap((value) => {
          const query = value.trim();
          return query ? fetch(query) : of([] as T[]);
        }),
        takeUntilDestroyed(this.destroyRef),
      )
      .subscribe(onResult);
  }

  stackThumbnailUrl(item: MediaRead): string {
    return this.mediaService.buildThumbnailUrl(item.id, item.version);
  }

  stackItemTitle(item: MediaRead): string {
    return item.original_filename ?? item.filename;
  }

  openStackItem(item: MediaRead): void {
    if (item.id === this.media().id) {
      return;
    }
    if (!this.dialogRef) {
      this.relatedPostSelected.emit(item);
      return;
    }
    const existingIndex = this.items().findIndex((entry) => entry.id === item.id);
    if (existingIndex >= 0) {
      this.navigateTo(existingIndex);
      return;
    }
    const nextIndex = this.items().length;
    this.items.update((items) => [...items, item]);
    this.navigateTo(nextIndex);
  }

  unstack(): void {
    const media = this.media();
    const unstack = this.mediaService.unstack?.bind(this.mediaService);
    if (!unstack || this.stackPending()) {
      return;
    }
    const wasCover = this.isStackCover();
    this.stackPending.set(true);
    unstack(media.id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: () => {
          this.stackPending.set(false);
          this.stackItems.set([]);
          this.stackCoverId.set(null);
          this.snackBar.open(
            wasCover ? 'Stack dissolved. Its variants show up in the gallery again.' : 'Taken out of the stack.',
            'Close',
            { duration: 4000 },
          );
        },
        error: () => {
          this.stackPending.set(false);
          this.snackBar.open('Could not change the stack.', 'Close', { duration: 4000 });
        },
      });
  }

  private loadStack(detail: MediaDetail, requestId: number): void {
    const getStack = this.mediaService.getStack?.bind(this.mediaService);
    if (!getStack || (!detail.stack_id && !(detail.stack_count ?? 0))) {
      return;
    }
    getStack(detail.id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (stack) => {
          if (requestId !== this.loadRequestId) {
            return;
          }
          this.stackCoverId.set(stack.cover_id);
          this.stackItems.set(stack.items.length > 1 ? stack.items : []);
        },
        error: () => undefined,
      });
  }

  private loadRelatedPreviews(posts: RelatedMediaRead[]): void {
    const requestId = ++this.relatedPreviewRequestId;
    const { urls, failed } = resolveRelatedPreviewUrls(
      posts,
      (id, version) => this.mediaService.buildPosterUrl(id, version),
      (id, version) => this.mediaService.buildThumbnailUrl(id, version),
    );
    if (requestId !== this.relatedPreviewRequestId) {
      return;
    }

    this.relatedPreviewUrls.set(urls);
    this.relatedPreviewFailed.set(failed);
  }

  private clearRelatedPreviews(): void {
    this.relatedPreviewRequestId++;
    this.relatedPreviewUrls.set({});
    this.relatedPreviewFailed.set({});
  }

  private replaceActiveItem(updated: MediaRead): void {
    const currentIndex = this.activeIndex();
    this.items.update((items) =>
      items.map((item, index) => (index === currentIndex ? updated : item)),
    );
  }

  private applyLocalMediaUpdate(updated: MediaRead): void {
    this.replaceActiveItem(updated);
    this.mediaUpdated.emit(updated);
    const detail = this.detail();
    if (detail?.id === updated.id) {
      this.detail.set({ ...detail, ...updated });
    }
  }

  private resetDraftFromCurrentMedia(): void {
    const media = this.detail() ?? this.activeItem();
    if (media) {
      this.resetDraftFromMedia(media);
    }
  }

  private resetDraftFromMedia(media: MediaRead | MediaDetail): void {
    this.draft.set(buildMetadataDraftFromMedia(media));
    this.tagInputControl.setValue('', { emitEvent: false });
    this.characterInputControl.setValue('', { emitEvent: false });
    this.seriesInputControl.setValue('', { emitEvent: false });
    this.tagSuggestions.set([]);
    this.characterSuggestions.set([]);
    this.seriesSuggestions.set([]);
  }

  private refreshSuggestionFilters(): void {
    const selectedTags = new Set(this.draft().tags);
    const selectedCharacters = new Set(this.draft().characterNames);
    const selectedSeries = new Set(this.draft().seriesNames);
    this.tagSuggestions.update((tags) => tags.filter((tag) => !selectedTags.has(tag.name)));
    this.characterSuggestions.update((items) =>
      items.filter((item) => !selectedCharacters.has(item.name)),
    );
    this.seriesSuggestions.update((items) =>
      items.filter((item) => !selectedSeries.has(item.name)),
    );
  }

  private commitChip(
    field: 'tags' | 'characterNames' | 'seriesNames',
    control: FormControl<string>,
    rawValue: string,
    clearInput = true,
  ): void {
    const value = normalizeChipValue(rawValue);
    if (!value) {
      if (clearInput) {
        control.setValue('', { emitEvent: false });
      }
      return;
    }

    this.draft.update((draft) => ({
      ...draft,
      [field]: draft[field].includes(value) ? draft[field] : [...draft[field], value],
    }));
    if (clearInput) {
      control.setValue('', { emitEvent: false });
    }
    this.refreshSuggestionFilters();
  }

  private removeChip(field: 'tags' | 'characterNames' | 'seriesNames', target: string): void {
    this.draft.update((draft) => ({
      ...draft,
      [field]: draft[field].filter((value) => value !== target),
    }));
    this.refreshSuggestionFilters();
  }

  private handleChipPaste(
    event: ClipboardEvent,
    field: 'tags' | 'characterNames' | 'seriesNames',
    control: FormControl<string>,
    clearSuggestions: () => void,
  ): void {
    const values = commaSeparatedPasteValues(event);
    if (values === null) {
      return;
    }
    event.preventDefault();
    values.forEach((value) => this.commitChip(field, control, value, false));
    control.setValue('', { emitEvent: false });
    clearSuggestions();
  }

  private commitFavoriteToggle(forceAdd: boolean, feedbackPoint?: GesturePoint | null): void {
    const media = this.media();
    if (!media || this.favoritePending()) {
      return;
    }

    if (forceAdd && media.is_favorited) {
      this.chrome.showFavoriteFeedback(this.isMobile(), feedbackPoint, true);
      return;
    }

    const nextFavorited = forceAdd ? true : !media.is_favorited;
    const optimistic = { ...media, is_favorited: nextFavorited };

    this.chrome.revealChrome();
    this.chrome.showFavoriteFeedback(this.isMobile(), feedbackPoint, nextFavorited);
    this.favoritePending.set(true);
    this.applyLocalMediaUpdate(optimistic);
    this.galleryStore
      .toggleFavorite(media)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (updated) => {
          this.favoritePending.set(false);
          this.applyLocalMediaUpdate(updated);
        },
        error: () => {
          this.favoritePending.set(false);
          this.applyLocalMediaUpdate(media);
          this.snackBar.open('Could not update favorites. Please try again.', 'Close', {
            duration: 4000,
          });
        },
      });
  }
}
