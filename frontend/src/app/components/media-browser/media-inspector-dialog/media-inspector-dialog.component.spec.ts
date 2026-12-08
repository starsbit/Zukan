import { TestBed } from '@angular/core/testing';
import { BreakpointObserver } from '@angular/cdk/layout';
import { MAT_DIALOG_DATA, MatDialogRef } from '@angular/material/dialog';
import { NoopAnimationsModule } from '@angular/platform-browser/animations';
import { of, Subject, throwError } from 'rxjs';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  MediaDetail,
  MediaRead,
  MediaType,
  ProcessingStatus,
  TaggingStatus,
} from '../../../models/media';
import { LibraryClassificationSuggestionResponse } from '../../../models/processing';
import { MediaEntityType } from '../../../models/relations';
import { GalleryStore } from '../../../services/gallery.store';
import { MediaService } from '../../../services/media.service';
import { TagsClientService } from '../../../services/web/tags-client.service';
import { UserStore } from '../../../services/user.store';
import { signal } from '@angular/core';
import { MediaInspectorDialogComponent } from './media-inspector-dialog.component';

function makePasteEvent(text: string): ClipboardEvent & { preventDefault: ReturnType<typeof vi.fn> } {
  return {
    clipboardData: {
      getData: vi.fn(() => text),
    },
    preventDefault: vi.fn(),
  } as unknown as ClipboardEvent & { preventDefault: ReturnType<typeof vi.fn> };
}

function makeMedia(id = 'm1', overrides: Partial<MediaRead> = {}): MediaRead {
  return {
    id,
    filename: `${id}.jpg`,
    original_filename: `${id}-original.jpg`,
    media_type: MediaType.IMAGE,
    metadata: {
      file_size: 2048,
      width: 1920,
      height: 1080,
      duration_seconds: null,
      frame_count: null,
      mime_type: 'image/jpeg',
      captured_at: '2026-03-24T15:07:11Z',
    },
    version: 1,
    uploaded_at: '2026-03-24T15:07:13Z',
    deleted_at: null,
    tags: ['Saber', 'white hair'],
    ocr_text_override: null,
    is_nsfw: false,
    is_sensitive: false,
    is_nsfw_override: null,
    is_sensitive_override: null,
    tagging_status: TaggingStatus.DONE,
    tagging_error: null,
    thumbnail_status: ProcessingStatus.DONE,
    poster_status: ProcessingStatus.NOT_APPLICABLE,
    ocr_text: 'Excalibur',
    is_favorited: false,
    ...overrides,
  };
}

function makeDetail(id = 'm1', overrides: Partial<MediaDetail> = {}): MediaDetail {
  return {
    ...makeMedia(id),
    tag_details: [],
    external_refs: [
      {
        id: 'ref-1',
        provider: 'pixiv',
        external_id: '75453892',
        url: 'https://www.pixiv.net/en/artworks/75453892',
      },
    ],
    entities: [
      {
        id: 'entity-1',
        entity_type: MediaEntityType.CHARACTER,
        entity_id: null,
        name: 'Saber Alter',
        role: 'primary',
        source: 'manual',
        confidence: 0.93,
      },
      {
        id: 'entity-2',
        entity_type: MediaEntityType.SERIES,
        entity_id: null,
        name: 'Fate/stay night',
        role: 'primary',
        source: 'tagger',
        confidence: 0.88,
      },
    ],
    related_posts: [],
    ...overrides,
  };
}

describe('MediaInspectorDialogComponent', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  async function createComponent(overrides?: {
    get?: ReturnType<typeof vi.fn>;
    buildFileUrl?: ReturnType<typeof vi.fn>;
    update?: ReturnType<typeof vi.fn>;
    getLibraryClassificationSuggestions?: ReturnType<typeof vi.fn>;
    recordLibraryClassificationFeedbackBulk?: ReturnType<typeof vi.fn>;
    buildThumbnailUrl?: ReturnType<typeof vi.fn>;
    buildPosterUrl?: ReturnType<typeof vi.fn>;
    toggleFavorite?: ReturnType<typeof vi.fn>;
    items?: MediaRead[];
    isMobile?: boolean;
  }) {
    const mediaService = {
      get: overrides?.get ?? vi.fn((id: string) => of(makeDetail(id))),
      buildFileUrl: overrides?.buildFileUrl ?? vi.fn((id: string, version?: number | null) =>
        `/api/v1/media/${id}/file${version != null ? `?v=${version}` : ''}`,
      ),
      update: overrides?.update ?? vi.fn((id: string, body: unknown) => of(makeDetail(id, body as Partial<MediaDetail>))),
      getCharacterSuggestions: vi.fn(() => of([{ name: 'Rin Tohsaka', media_count: 7 }])),
      getSeriesSuggestions: vi.fn(() => of([{ name: 'Fate/zero', media_count: 5 }])),
      buildThumbnailUrl: overrides?.buildThumbnailUrl ?? vi.fn((id: string, version?: number | null) =>
        `/api/v1/media/${id}/thumbnail${version != null ? `?v=${version}` : ''}`,
      ),
      buildPosterUrl: overrides?.buildPosterUrl ?? vi.fn((id: string, version?: number | null) =>
        `/api/v1/media/${id}/poster${version != null ? `?v=${version}` : ''}`,
      ),
      buildPreviewUrl: vi.fn((id: string, version?: number | null) =>
        `/api/v1/media/${id}/preview${version != null ? `?v=${version}` : ''}`,
      ),
      getLibraryClassificationSuggestions: overrides?.getLibraryClassificationSuggestions ?? vi.fn(() => of({
        suggested_characters: [],
        suggested_series: [],
      })),
      recordLibraryClassificationFeedbackBulk: overrides?.recordLibraryClassificationFeedbackBulk ?? vi.fn(() => of({ processed: 0, skipped: 0 })),
    };
    const galleryStore = {
      patchItem: vi.fn(),
      toggleFavorite:
        overrides?.toggleFavorite ??
        vi.fn((media: MediaRead) =>
          of({
            ...media,
            is_favorited: !media.is_favorited,
          }),
        ),
    };
    const dialogRef = {
      close: vi.fn(),
    };
    const tagsClient = {
      list: vi.fn(() => of({ items: [{ id: 1, name: 'hero', category: 0, category_name: 'general', category_key: 'general', media_count: 10 }] })),
    };
    const breakpointObserver = {
      observe: vi.fn(() => of({ matches: overrides?.isMobile ?? false, breakpoints: {} })),
    };

    const avatarMediaId = signal<string | null>(null);
    const userStore = {
      avatarMediaId,
      setAvatar: vi.fn((id: string) => {
        avatarMediaId.set(id);
        return of({});
      }),
      clearAvatar: vi.fn(() => {
        avatarMediaId.set(null);
        return of({});
      }),
    };

    const items = overrides?.items ?? [makeMedia('m1'), makeMedia('m2', { media_type: MediaType.GIF })];

    await TestBed.configureTestingModule({
      imports: [MediaInspectorDialogComponent, NoopAnimationsModule],
      providers: [
        { provide: MediaService, useValue: mediaService },
        { provide: GalleryStore, useValue: galleryStore },
        { provide: TagsClientService, useValue: tagsClient },
        { provide: UserStore, useValue: userStore },
        { provide: BreakpointObserver, useValue: breakpointObserver },
        { provide: MatDialogRef, useValue: dialogRef },
        { provide: MAT_DIALOG_DATA, useValue: { items, activeMediaId: 'm1' } },
      ],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaInspectorDialogComponent);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    return {
      fixture,
      mediaService,
      galleryStore,
      dialogRef,
      tagsClient,
      userStore,
      items,
      breakpointObserver,
    };
  }

  function setStageBounds(fixture: { nativeElement: HTMLElement }): void {
    const stage = fixture.nativeElement.querySelector('.inspector-media-pane') as HTMLElement | null;
    if (!stage) {
      return;
    }

    stage.getBoundingClientRect = vi.fn(() => ({
      x: 0,
      y: 0,
      left: 0,
      top: 0,
      width: 320,
      height: 480,
      right: 320,
      bottom: 480,
      toJSON: () => ({}),
    }));
  }

  function makePointerEvent(
    target: EventTarget,
    init: {
      pointerId: number;
      clientX: number;
      clientY: number;
      pointerType?: string;
      button?: number;
    },
  ): PointerEvent {
    return {
      target,
      currentTarget: target,
      pointerId: init.pointerId,
      clientX: init.clientX,
      clientY: init.clientY,
      pointerType: init.pointerType ?? 'touch',
      button: init.button ?? 0,
      preventDefault: vi.fn(),
    } as unknown as PointerEvent;
  }

  it('loads media detail and renders metadata, characters, series, tags, and OCR sections', async () => {
    const { fixture, mediaService } = await createComponent();

    expect(mediaService.get).toHaveBeenCalledWith('m1');
    expect(mediaService.buildFileUrl).toHaveBeenCalledWith('m1', 1);
    expect(mediaService.getLibraryClassificationSuggestions).not.toHaveBeenCalled();
    expect(fixture.nativeElement.textContent).toContain('Summary');
    expect(fixture.nativeElement.textContent).toContain('Upload');
    expect(fixture.nativeElement.textContent).toContain('Uploaded at');
    expect(fixture.nativeElement.textContent).toContain('Characters');
    expect(fixture.nativeElement.textContent).toContain('Saber Alter');
    expect(fixture.nativeElement.textContent).toContain('Series');
    expect(fixture.nativeElement.textContent).toContain('Fate/Stay Night');
    expect(fixture.nativeElement.textContent).toContain('Tags');
    expect(fixture.nativeElement.textContent).toContain('White Hair');
    expect(fixture.nativeElement.textContent).toContain('Detected text');
    expect(fixture.nativeElement.querySelector('img')?.getAttribute('src')).toBe('/api/v1/media/m1/file?v=1');
  });

  it('renders related posts with previews and opens them from the inspector', async () => {
    const related = {
      ...makeMedia('m3', {
        filename: 'related.jpg',
        original_filename: 'Related Original.jpg',
        tags: ['archer'],
      }),
      similarity: 0.876,
    };
    const get = vi.fn((id: string) => of(id === 'm1'
      ? makeDetail('m1', { related_posts: [related] })
      : makeDetail(id)));
    const { fixture, mediaService } = await createComponent({ get });
    const changedIds: string[] = [];
    fixture.componentInstance.activeMediaChanged.subscribe((id) => changedIds.push(id));
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    expect(mediaService.buildThumbnailUrl).toHaveBeenCalledWith('m3', 1);
    expect(fixture.nativeElement.textContent).toContain('Related Posts');
    expect(fixture.nativeElement.textContent).toContain('Related Original.jpg');
    expect(fixture.nativeElement.textContent).toContain('88%');
    expect(
      fixture.nativeElement.querySelector('.inspector-related-post__preview img')?.getAttribute('src'),
    ).toBe('/api/v1/media/m3/thumbnail?v=1');

    const relatedButton = fixture.nativeElement.querySelector(
      'button[aria-label="Open related post Related Original.jpg"]',
    ) as HTMLButtonElement | null;
    relatedButton?.click();
    fixture.detectChanges();
    await fixture.whenStable();

    expect(changedIds).toEqual(['m3']);
    expect(mediaService.get).toHaveBeenCalledWith('m3');
    expect(fixture.componentInstance.activeItem()?.id).toBe('m3');
  });

  it('keeps related posts usable when thumbnail loading fails', async () => {
    const related = {
      ...makeMedia('m3', { filename: 'related.jpg', original_filename: null }),
      similarity: 0.74,
    };
    const { fixture } = await createComponent({
      get: vi.fn(() => of(makeDetail('m1', { related_posts: [related] }))),
    });

    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    const relatedImg = fixture.nativeElement.querySelector(
      '.inspector-related-post__preview img',
    ) as HTMLImageElement | null;
    expect(relatedImg).not.toBeNull();
    relatedImg!.dispatchEvent(new Event('error'));
    fixture.detectChanges();

    expect(fixture.nativeElement.textContent).toContain('Related Posts');
    expect(
      fixture.nativeElement.querySelector('.inspector-related-post mat-icon')?.textContent,
    ).toContain('image_not_supported');
  });

  it('emits filter selections from read-only character, series, and tag metadata chips', async () => {
    const { fixture } = await createComponent();
    const selections: unknown[] = [];
    fixture.componentInstance.metadataFilterSelected.subscribe((selection) => selections.push(selection));

    const characterButton = fixture.nativeElement.querySelector(
      'button[aria-label="Filter by character Saber Alter"]',
    ) as HTMLButtonElement | null;
    const seriesButton = fixture.nativeElement.querySelector(
      'button[aria-label="Filter by series Fate/Stay Night"]',
    ) as HTMLButtonElement | null;
    const tagButton = fixture.nativeElement.querySelector(
      'button[aria-label="Filter by tag White Hair"]',
    ) as HTMLButtonElement | null;

    expect(characterButton).not.toBeNull();
    expect(seriesButton).not.toBeNull();
    expect(tagButton).not.toBeNull();

    characterButton?.click();
    seriesButton?.click();
    tagButton?.click();
    fixture.detectChanges();

    expect(selections).toEqual([
      { type: 'character', value: 'Saber Alter' },
      { type: 'series', value: 'Fate/stay night' },
      { type: 'tag', value: 'white hair' },
    ]);
  });

  it('keeps edit-mode metadata chips as editing controls instead of filter buttons', async () => {
    const { fixture } = await createComponent();

    fixture.componentInstance.beginEdit();
    fixture.detectChanges();

    expect(
      fixture.nativeElement.querySelector('button[aria-label="Filter by tag White Hair"]'),
    ).toBeNull();
    expect(
      fixture.nativeElement.querySelector('button[aria-label="Remove tag White Hair"]'),
    ).not.toBeNull();
  });

  it('loads library classification suggestions only when editing begins', async () => {
    const getLibraryClassificationSuggestions = vi.fn(() =>
      of({
        suggested_characters: [
          {
            name: 'Saber Alter',
            confidence: 0.9,
            explanation: 'Matched trusted examples.',
          },
        ],
        suggested_series: [
          {
            name: 'Fate/stay night',
            confidence: 0.82,
            explanation: 'Common series for the matched character.',
          },
        ],
      }),
    );
    const { fixture, mediaService } = await createComponent({ getLibraryClassificationSuggestions });

    expect(mediaService.getLibraryClassificationSuggestions).not.toHaveBeenCalled();

    fixture.componentInstance.beginEdit();
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    expect(mediaService.getLibraryClassificationSuggestions).toHaveBeenCalledTimes(1);
    expect(mediaService.getLibraryClassificationSuggestions).toHaveBeenCalledWith('m1');
    expect(fixture.nativeElement.textContent).toContain('Would detect');
    expect(fixture.nativeElement.textContent).toContain('Saber Alter');
    expect(fixture.nativeElement.textContent).toContain('Fate/Stay Night');
  });

  it('clears edit suggestions and ignores stale lazy responses after navigation', async () => {
    const firstSuggestions = new Subject<LibraryClassificationSuggestionResponse>();
    const secondSuggestions = new Subject<LibraryClassificationSuggestionResponse>();
    const getLibraryClassificationSuggestions = vi.fn((id: string) =>
      id === 'm1' ? firstSuggestions.asObservable() : secondSuggestions.asObservable(),
    );
    const { fixture } = await createComponent({ getLibraryClassificationSuggestions });

    fixture.componentInstance.beginEdit();
    expect(getLibraryClassificationSuggestions).toHaveBeenCalledWith('m1');

    fixture.componentInstance.next();
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    firstSuggestions.next({
      suggested_characters: [{ name: 'Stale Character', confidence: 0.91 }],
      suggested_series: [],
    });
    fixture.detectChanges();

    expect(fixture.componentInstance.fallbackCharacterSuggestions()).toEqual([]);

    fixture.componentInstance.beginEdit();
    secondSuggestions.next({
      suggested_characters: [{ name: 'Rin Tohsaka', confidence: 0.84 }],
      suggested_series: [],
    });
    fixture.detectChanges();

    expect(getLibraryClassificationSuggestions).toHaveBeenCalledWith('m2');
    expect(fixture.componentInstance.fallbackCharacterSuggestions()).toEqual([
      { name: 'Rin Tohsaka', confidence: 0.84 },
    ]);
  });

  it('renders videos with native controls and locked version poster/src across metadata updates', async () => {
    const { fixture } = await createComponent({
      items: [makeMedia('m1', { media_type: MediaType.VIDEO, poster_status: ProcessingStatus.DONE, version: 2 })],
      get: vi.fn(() => of(makeDetail('m1', {
        media_type: MediaType.VIDEO,
        poster_status: ProcessingStatus.DONE,
        version: 2,
        metadata: {
          ...makeMedia('m1').metadata,
          duration_seconds: 90,
          mime_type: 'video/mp4',
        },
      }))),
      toggleFavorite: vi.fn((media: MediaRead) => of({ ...media, is_favorited: !media.is_favorited, version: media.version + 1 })),
    });

    const video = fixture.nativeElement.querySelector('video') as HTMLVideoElement | null;
    expect(video).not.toBeNull();
    expect(video?.controls).toBe(true);
    expect(video?.getAttribute('src')).toBe('/api/v1/media/m1/file?v=2');
    expect(video?.getAttribute('poster')).toBe('/api/v1/media/m1/poster?v=2');

    const favoriteButton = fixture.nativeElement.querySelector(
      'button[aria-label="Add to favorites"]',
    ) as HTMLButtonElement;
    favoriteButton.click();
    fixture.detectChanges();

    expect(video?.getAttribute('src')).toBe('/api/v1/media/m1/file?v=2');
    expect(video?.getAttribute('poster')).toBe('/api/v1/media/m1/poster?v=2');
  });

  it('shows a desktop favorite button and toggles favorites from it', async () => {
    const { fixture, galleryStore } = await createComponent();

    const favoriteButton = fixture.nativeElement.querySelector(
      'button[aria-label="Add to favorites"]',
    ) as HTMLButtonElement | null;
    expect(favoriteButton).not.toBeNull();

    favoriteButton?.click();
    fixture.detectChanges();

    expect(galleryStore.toggleFavorite).toHaveBeenCalledWith(expect.objectContaining({ id: 'm1' }));
    expect(fixture.componentInstance.isFavorited()).toBe(true);
  });

  it('sets and removes the current media as the profile picture', async () => {
    const { fixture, userStore } = await createComponent();
    const host = fixture.nativeElement as HTMLElement;

    (host.querySelector('button[aria-label="Set as profile picture"]') as HTMLButtonElement).click();
    fixture.detectChanges();

    expect(userStore.setAvatar).toHaveBeenCalledWith('m1');
    const removeButton = host.querySelector('button[aria-label="Remove profile picture"]') as HTMLButtonElement;
    expect(removeButton.getAttribute('aria-pressed')).toBe('true');

    removeButton.click();
    fixture.detectChanges();

    expect(userStore.clearAvatar).toHaveBeenCalled();
    expect(host.querySelector('button[aria-label="Set as profile picture"]')).not.toBeNull();
  });

  it('hides viewer chrome after inactivity and toggles it on surface taps', async () => {
    vi.useFakeTimers();
    const { fixture } = await createComponent();
    const surface = fixture.nativeElement.querySelector('.inspector-media-pane') as HTMLElement;

    expect(fixture.componentInstance.chromeVisible()).toBe(true);

    await vi.advanceTimersByTimeAsync(2600);
    fixture.detectChanges();
    expect(fixture.componentInstance.chromeVisible()).toBe(false);

    fixture.componentInstance.onViewerSurfaceClick({
      target: surface,
      preventDefault: vi.fn(),
    } as unknown as Event);
    fixture.detectChanges();
    expect(fixture.componentInstance.chromeVisible()).toBe(true);

    fixture.componentInstance.onViewerSurfaceClick({
      target: surface,
      preventDefault: vi.fn(),
    } as unknown as Event);
    fixture.detectChanges();
    expect(fixture.componentInstance.chromeVisible()).toBe(false);
  });

  it('starts with mobile details collapsed and does not render a top details toggle', async () => {
    const { fixture } = await createComponent({ isMobile: true });

    expect(fixture.componentInstance.isMobile()).toBe(true);
    expect(fixture.componentInstance.mobileDetailsOpen()).toBe(false);
    expect(fixture.componentInstance.detailsVisible()).toBe(false);

    const detailsButton = fixture.nativeElement.querySelector(
      '.inspector-overlay--top-right button[aria-expanded]',
    ) as HTMLButtonElement | null;
    const sheetToggle = fixture.nativeElement.querySelector(
      '.inspector-sheet-toggle',
    ) as HTMLButtonElement | null;
    expect(detailsButton).toBeNull();
    expect(sheetToggle?.textContent).toContain('Details');
  });

  it('toggles the current image favorite state on mobile double tap and updates feedback', async () => {
    vi.useFakeTimers();
    const { fixture, galleryStore } = await createComponent({ isMobile: true });
    const image = fixture.nativeElement.querySelector('img') as HTMLImageElement;
    setStageBounds(fixture);

    fixture.componentInstance.onViewerSurfaceClick({
      target: image,
      clientX: 144,
      clientY: 188,
      preventDefault: vi.fn(),
    } as unknown as Event);
    await vi.advanceTimersByTimeAsync(120);
    fixture.componentInstance.onViewerSurfaceClick({
      target: image,
      clientX: 144,
      clientY: 188,
      preventDefault: vi.fn(),
    } as unknown as Event);
    fixture.detectChanges();

    expect(galleryStore.toggleFavorite).toHaveBeenCalledWith(expect.objectContaining({ id: 'm1' }));
    expect(fixture.componentInstance.isFavorited()).toBe(true);
    expect(fixture.componentInstance.favoriteFeedback()).toEqual(
      expect.objectContaining({
        favorited: true,
        x: 144,
        y: 188,
      }),
    );

    await vi.advanceTimersByTimeAsync(720);
    fixture.detectChanges();
    expect(fixture.componentInstance.favoriteFeedback()).toBeNull();

    fixture.componentInstance.onViewerSurfaceClick({
      target: image,
      clientX: 144,
      clientY: 188,
      preventDefault: vi.fn(),
    } as unknown as Event);
    await vi.advanceTimersByTimeAsync(120);
    fixture.componentInstance.onViewerSurfaceClick({
      target: image,
      clientX: 144,
      clientY: 188,
      preventDefault: vi.fn(),
    } as unknown as Event);
    fixture.detectChanges();

    expect(galleryStore.toggleFavorite).toHaveBeenCalledTimes(2);
    expect(fixture.componentInstance.isFavorited()).toBe(false);
    expect(fixture.componentInstance.favoriteFeedback()).toEqual(
      expect.objectContaining({
        favorited: false,
        x: 144,
        y: 188,
      }),
    );
  });

  it('fully hides the collapsed mobile sheet when viewer chrome is hidden', async () => {
    const { fixture } = await createComponent({ isMobile: true });

    fixture.componentInstance.chromeVisible.set(false);
    fixture.detectChanges();

    const sidebar = fixture.nativeElement.querySelector('.inspector-sidebar') as HTMLElement | null;
    expect(sidebar?.classList.contains('inspector-sidebar--chrome-hidden')).toBe(true);
  });

  it('opens the mobile details sheet when editing begins', async () => {
    const { fixture } = await createComponent({ isMobile: true });

    fixture.componentInstance.beginEdit();
    fixture.detectChanges();

    const sidebar = fixture.nativeElement.querySelector('.inspector-sidebar') as HTMLElement | null;
    expect(fixture.componentInstance.editing()).toBe(true);
    expect(fixture.componentInstance.mobileDetailsOpen()).toBe(true);
    expect(sidebar?.classList.contains('inspector-sidebar--open')).toBe(true);
  });

  it('opens the mobile details sheet on swipe up and collapses it on swipe down', async () => {
    const { fixture } = await createComponent({ isMobile: true });
    const handle = fixture.nativeElement.querySelector(
      '.inspector-sheet-toggle',
    ) as HTMLButtonElement;

    fixture.componentInstance.onSheetHandlePointerDown(
      makePointerEvent(handle, { pointerId: 70, clientX: 120, clientY: 400 }),
    );
    fixture.componentInstance.stopPointerInteraction(
      makePointerEvent(handle, { pointerId: 70, clientX: 118, clientY: 320 }),
    );
    fixture.detectChanges();

    expect(fixture.componentInstance.mobileDetailsOpen()).toBe(true);

    fixture.componentInstance.onSheetHandlePointerDown(
      makePointerEvent(handle, { pointerId: 71, clientX: 120, clientY: 240 }),
    );
    fixture.componentInstance.stopPointerInteraction(
      makePointerEvent(handle, { pointerId: 71, clientX: 122, clientY: 330 }),
    );
    fixture.detectChanges();

    expect(fixture.componentInstance.mobileDetailsOpen()).toBe(false);
  });

  it('accepts touch sheet gestures even when the pointer button is not reported as primary', async () => {
    const { fixture } = await createComponent({ isMobile: true });
    const handle = fixture.nativeElement.querySelector(
      '.inspector-sheet-toggle',
    ) as HTMLButtonElement;

    fixture.componentInstance.onSheetHandlePointerDown(
      makePointerEvent(handle, {
        pointerId: 72,
        clientX: 120,
        clientY: 400,
        pointerType: 'touch',
        button: -1,
      }),
    );
    fixture.componentInstance.stopPointerInteraction(
      makePointerEvent(handle, {
        pointerId: 72,
        clientX: 118,
        clientY: 320,
        pointerType: 'touch',
        button: -1,
      }),
    );

    expect(fixture.componentInstance.mobileDetailsOpen()).toBe(true);
  });

  it('navigates between media items and loads the next item in place', async () => {
    const { fixture, mediaService } = await createComponent();

    fixture.componentInstance.next();
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    expect(mediaService.get).toHaveBeenCalledWith('m2');
    expect(fixture.componentInstance.activeIndex()).toBe(1);
    expect(fixture.componentInstance.activeItem()?.id).toBe('m2');
  });

  it('emits the active media id when navigating between items', async () => {
    const { fixture } = await createComponent();
    const changedIds: string[] = [];
    fixture.componentInstance.activeMediaChanged.subscribe((id) => changedIds.push(id));

    fixture.componentInstance.next();
    fixture.detectChanges();

    expect(changedIds).toEqual(['m2']);
  });

  it('supports keyboard navigation and escape close', async () => {
    const { fixture, dialogRef } = await createComponent();

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }));
    fixture.detectChanges();
    expect(fixture.componentInstance.activeIndex()).toBe(1);

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    expect(dialogRef.close).toHaveBeenCalled();
  });

  it.each([false, true])('leaves ordinary scrolling alone at base and increased zoom (page scrolling: %s)', async (pageScrollEnabled) => {
    const { fixture } = await createComponent();
    fixture.componentRef.setInput('pageScrollEnabled', pageScrollEnabled);
    fixture.detectChanges();
    const image = fixture.nativeElement.querySelector('img') as HTMLImageElement;

    for (const zoom of [1, 2]) {
      fixture.componentInstance.zoom.set(zoom);
      const wheel = new WheelEvent('wheel', {
        bubbles: true,
        cancelable: true,
        deltaY: -400,
      });
      image.dispatchEvent(wheel);

      expect(wheel.defaultPrevented).toBe(false);
      expect(fixture.componentInstance.zoom()).toBe(zoom);
    }
  });

  it('zooms with Ctrl + wheel and pans with the mouse when page scrolling is enabled', async () => {
    const { fixture } = await createComponent();
    fixture.componentRef.setInput('pageScrollEnabled', true);
    fixture.detectChanges();
    setStageBounds(fixture);
    const image = fixture.nativeElement.querySelector('img') as HTMLImageElement;
    const wheel = new WheelEvent('wheel', {
      bubbles: true,
      cancelable: true,
      ctrlKey: true,
      deltaY: -400,
      clientX: 160,
      clientY: 240,
    });

    image.dispatchEvent(wheel);
    fixture.detectChanges();

    expect(wheel.defaultPrevented).toBe(true);
    expect(fixture.componentInstance.zoom()).toBeCloseTo(1.6);
    expect(image.draggable).toBe(false);

    for (const deltaY of [-100, 100]) {
      const ordinaryScroll = new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaY });
      image.dispatchEvent(ordinaryScroll);
      expect(ordinaryScroll.defaultPrevented).toBe(false);
      expect(fixture.componentInstance.zoom()).toBeCloseTo(1.6);
    }

    fixture.componentInstance.onStagePointerDown(
      makePointerEvent(image, { pointerId: 1, pointerType: 'mouse', clientX: 160, clientY: 240 }),
    );
    fixture.componentInstance.onPointerMove(
      makePointerEvent(image, { pointerId: 1, pointerType: 'mouse', clientX: 190, clientY: 260 }),
    );
    fixture.componentInstance.stopPointerInteraction(
      makePointerEvent(image, { pointerId: 1, pointerType: 'mouse', clientX: 190, clientY: 260 }),
    );

    expect(fixture.componentInstance.panX()).toBe(30);
    expect(fixture.componentInstance.panY()).toBe(20);
    expect(fixture.componentInstance.activeIndex()).toBe(0);
    expect(fixture.componentInstance.dragging()).toBe(false);

    image.dispatchEvent(new WheelEvent('wheel', {
      bubbles: true,
      cancelable: true,
      ctrlKey: true,
      deltaY: 400,
      clientX: 160,
      clientY: 240,
    }));
    fixture.detectChanges();

    expect(fixture.componentInstance.zoom()).toBe(1);
    expect(fixture.componentInstance.panX()).toBe(0);
    expect(fixture.componentInstance.panY()).toBe(0);
    expect(image.draggable).toBe(true);
  });

  it('clicks to zoom in and reset, without resetting zoom after panning', async () => {
    const { fixture } = await createComponent();
    setStageBounds(fixture);
    const image = fixture.nativeElement.querySelector('img') as HTMLImageElement;
    const click = () => image.dispatchEvent(new MouseEvent('click', {
      bubbles: true, clientX: 160, clientY: 240,
    }));

    click();
    fixture.detectChanges();
    expect(fixture.componentInstance.zoom()).toBe(2);
    expect(image.draggable).toBe(false);

    fixture.componentInstance.onStagePointerDown(
      makePointerEvent(image, { pointerId: 1, pointerType: 'mouse', clientX: 160, clientY: 240 }),
    );
    fixture.componentInstance.onPointerMove(
      makePointerEvent(image, { pointerId: 1, pointerType: 'mouse', clientX: 190, clientY: 260 }),
    );
    fixture.componentInstance.stopPointerInteraction(
      makePointerEvent(image, { pointerId: 1, pointerType: 'mouse', clientX: 190, clientY: 260 }),
    );
    click();
    expect(fixture.componentInstance.zoom()).toBe(2);
    expect(fixture.componentInstance.panX()).toBe(30);

    click();
    fixture.detectChanges();
    expect(fixture.componentInstance.zoom()).toBe(1);
    expect(fixture.componentInstance.panX()).toBe(0);
    expect(image.draggable).toBe(true);
  });

  it('swipes left and right between items at base zoom', async () => {
    const { fixture } = await createComponent();
    const image = fixture.nativeElement.querySelector('img') as HTMLImageElement;

    setStageBounds(fixture);

    fixture.componentInstance.onStagePointerDown(
      makePointerEvent(image, { pointerId: 1, clientX: 240, clientY: 140 }),
    );
    fixture.componentInstance.stopPointerInteraction(
      makePointerEvent(image, { pointerId: 1, clientX: 120, clientY: 150 }),
    );

    expect(fixture.componentInstance.activeIndex()).toBe(1);

    fixture.componentInstance.onStagePointerDown(
      makePointerEvent(image, { pointerId: 2, clientX: 120, clientY: 150 }),
    );
    fixture.componentInstance.stopPointerInteraction(
      makePointerEvent(image, { pointerId: 2, clientX: 240, clientY: 145 }),
    );

    expect(fixture.componentInstance.activeIndex()).toBe(0);
  });

  it('ignores swipe navigation when zoomed in and pans instead', async () => {
    const { fixture } = await createComponent();
    const image = fixture.nativeElement.querySelector('img') as HTMLImageElement;

    setStageBounds(fixture);
    fixture.componentInstance['zoom'].set(2);

    fixture.componentInstance.onStagePointerDown(
      makePointerEvent(image, { pointerId: 1, clientX: 220, clientY: 140 }),
    );
    fixture.componentInstance.onPointerMove(
      makePointerEvent(image, { pointerId: 1, clientX: 70, clientY: 140 }),
    );
    fixture.componentInstance.stopPointerInteraction(
      makePointerEvent(image, { pointerId: 1, clientX: 70, clientY: 140 }),
    );

    expect(fixture.componentInstance.activeIndex()).toBe(0);
    expect(fixture.componentInstance.panX()).toBeLessThan(0);
  });

  it('pinches to zoom and clamps the maximum zoom level', async () => {
    const { fixture } = await createComponent();
    const image = fixture.nativeElement.querySelector('img') as HTMLImageElement;

    setStageBounds(fixture);

    fixture.componentInstance.onStagePointerDown(
      makePointerEvent(image, { pointerId: 1, clientX: 120, clientY: 140 }),
    );
    fixture.componentInstance.onStagePointerDown(
      makePointerEvent(image, { pointerId: 2, clientX: 200, clientY: 140 }),
    );
    fixture.componentInstance.onPointerMove(
      makePointerEvent(image, { pointerId: 2, clientX: 320, clientY: 140 }),
    );

    expect(fixture.componentInstance.zoom()).toBeGreaterThan(1);

    fixture.componentInstance.onPointerMove(
      makePointerEvent(image, { pointerId: 2, clientX: 2200, clientY: 140 }),
    );

    expect(fixture.componentInstance.zoom()).toBe(6);
  });

  it('resets zoom when navigating between items', async () => {
    const { fixture } = await createComponent();
    const image = fixture.nativeElement.querySelector('img') as HTMLImageElement;

    setStageBounds(fixture);
    fixture.componentInstance.onStagePointerDown(
      makePointerEvent(image, { pointerId: 1, clientX: 120, clientY: 140 }),
    );
    fixture.componentInstance.onStagePointerDown(
      makePointerEvent(image, { pointerId: 2, clientX: 200, clientY: 140 }),
    );
    fixture.componentInstance.onPointerMove(
      makePointerEvent(image, { pointerId: 2, clientX: 320, clientY: 140 }),
    );
    fixture.componentInstance['panX'].set(24);
    fixture.componentInstance['panY'].set(12);

    fixture.componentInstance.next();

    expect(fixture.componentInstance.zoom()).toBe(1);
    expect(fixture.componentInstance.panX()).toBe(0);
    expect(fixture.componentInstance.panY()).toBe(0);
    expect(fixture.componentInstance.dragging()).toBe(false);
  });

  it('builds the combined save payload, clears empty values, and patches gallery state', async () => {
    const updated = makeDetail('m1', {
      tags: ['hero'],
      is_nsfw_override: null,
      is_sensitive_override: null,
      entities: [
        {
          id: 'entity-3',
          entity_type: MediaEntityType.CHARACTER,
          entity_id: null,
          name: 'Rin Tohsaka',
          role: 'primary',
          source: 'manual',
          confidence: null,
        },
        {
          id: 'entity-4',
          entity_type: MediaEntityType.SERIES,
          entity_id: null,
          name: 'Fate/zero',
          role: 'primary',
          source: 'manual',
          confidence: null,
        },
      ],
      ocr_text_override: null,
      version: 2,
    });
    const update = vi.fn(() => of(updated));
    const recordLibraryClassificationFeedbackBulk = vi.fn(() => of({ processed: 2, skipped: 0 }));
    const { fixture, mediaService, galleryStore } = await createComponent({
      update,
      getLibraryClassificationSuggestions: vi.fn(() => of({
        suggested_characters: [{
          name: 'Saber Alter',
          confidence: 0.9,
          source: 'prototype',
          model_version: 'clip_onnx_v1',
          visual_similarity: 0.84,
          explanation: 'Matched trusted examples.',
        }],
        suggested_series: [],
      })),
      recordLibraryClassificationFeedbackBulk,
    });

    fixture.componentInstance.beginEdit();
    fixture.componentInstance.removeTag('Saber');
    fixture.componentInstance.removeTag('white hair');
    fixture.componentInstance.addTypedTag();
    fixture.componentInstance.selectTag('hero');
    fixture.componentInstance.removeCharacter('Saber Alter');
    fixture.componentInstance.selectCharacter('Rin Tohsaka');
    fixture.componentInstance.removeSeries('Fate/stay night');
    fixture.componentInstance.selectSeries('Fate/zero');
    fixture.componentInstance.updateOcrOverride('   ');
    fixture.componentInstance.save();
    await fixture.whenStable();

    expect(mediaService.update).toHaveBeenCalledWith('m1', {
      tags: ['hero'],
      entities: [
        { entity_type: MediaEntityType.CHARACTER, name: 'Rin Tohsaka' },
        { entity_type: MediaEntityType.SERIES, name: 'Fate/zero' },
      ],
      ocr_text_override: null,
      is_nsfw_override: null,
      is_sensitive_override: null,
      version: 1,
    });
    expect(galleryStore.patchItem).toHaveBeenCalledWith(updated);
    expect(recordLibraryClassificationFeedbackBulk).toHaveBeenCalledWith({
      items: expect.arrayContaining([
        expect.objectContaining({
          media_id: 'm1',
          suggested_name: 'Saber Alter',
          action: 'rejected',
          source: 'prototype',
        }),
        expect.objectContaining({
          media_id: 'm1',
          suggested_name: 'Rin Tohsaka',
          action: 'accepted',
          source: 'manual_correction',
        }),
      ]),
    });
    expect(fixture.componentInstance.editing()).toBe(false);
  });

  it('preserves apostrophes when manually adding a missing character name', async () => {
    const update = vi.fn(() =>
      of(
        makeDetail('m1', {
          entities: [
            {
              id: 'entity-3',
              entity_type: MediaEntityType.CHARACTER,
              entity_id: null,
              name: "Jeanne D'Arc (Fate)",
              role: 'primary',
              source: 'manual',
              confidence: null,
            },
          ],
        }),
      ),
    );
    const { fixture, mediaService } = await createComponent({
      get: vi.fn(() =>
        of(
          makeDetail('m1', {
            entities: [],
          }),
        ),
      ),
      update,
    });

    fixture.componentInstance.beginEdit();
    fixture.componentInstance.characterInputControl.setValue("  Jeanne D'Arc (Fate)  ");
    fixture.componentInstance.addTypedCharacter();
    fixture.componentInstance.save();
    await fixture.whenStable();

    expect(mediaService.update).toHaveBeenCalledWith(
      'm1',
      expect.objectContaining({
        entities: [{ entity_type: MediaEntityType.CHARACTER, name: "Jeanne D'Arc (Fate)" }],
      }),
    );
  });

  it('adds comma-separated tags, characters, and series only on paste', async () => {
    const { fixture } = await createComponent();
    const component = fixture.componentInstance;

    component.beginEdit();
    const tagPaste = makePasteEvent('hero, moonlight, Saber');
    const characterPaste = makePasteEvent('Rin Tohsaka, Archer');
    const seriesPaste = makePasteEvent('Fate/zero, Tsukihime');
    component.onTagPaste(tagPaste);
    component.onCharacterPaste(characterPaste);
    component.onSeriesPaste(seriesPaste);

    expect(tagPaste.preventDefault).toHaveBeenCalled();
    expect(characterPaste.preventDefault).toHaveBeenCalled();
    expect(seriesPaste.preventDefault).toHaveBeenCalled();
    expect(component.editableTags()).toEqual(['Saber', 'white hair', 'hero', 'moonlight']);
    expect(component.editableCharacters()).toEqual(['Saber Alter', 'Rin Tohsaka', 'Archer']);
    expect(component.editableSeries()).toEqual(['Fate/stay night', 'Fate/zero', 'Tsukihime']);

    const plainPaste = makePasteEvent('single value');
    component.onTagPaste(plainPaste);

    expect(plainPaste.preventDefault).not.toHaveBeenCalled();
    expect(component.editableTags()).toEqual(['Saber', 'white hair', 'hero', 'moonlight']);
  });

  it('renders content safety controls in edit mode and saves manual overrides', async () => {
    const updated = makeDetail('m1', {
      is_nsfw: true,
      is_sensitive: false,
      is_nsfw_override: true,
      is_sensitive_override: false,
      version: 2,
    });
    const update = vi.fn(() => of(updated));
    const { fixture, mediaService, galleryStore } = await createComponent({
      get: vi.fn(() =>
        of(
          makeDetail('m1', {
            is_nsfw: false,
            is_sensitive: true,
            is_nsfw_override: null,
            is_sensitive_override: true,
          }),
        ),
      ),
      update,
    });

    fixture.componentInstance.beginEdit();
    fixture.detectChanges();

    expect(fixture.nativeElement.textContent).toContain('Content Safety');
    expect(fixture.nativeElement.textContent).toContain('NSFW classification');
    expect(fixture.nativeElement.textContent).toContain('Sensitive classification');
    expect(fixture.componentInstance['draft']().nsfwOverride).toBeNull();
    expect(fixture.componentInstance['draft']().sensitiveOverride).toBe(true);

    fixture.componentInstance.updateNsfwOverride(true);
    fixture.componentInstance.updateSensitiveOverride(false);
    fixture.componentInstance.save();
    await fixture.whenStable();

    expect(mediaService.update).toHaveBeenCalledWith(
      'm1',
      expect.objectContaining({
        is_nsfw_override: true,
        is_sensitive_override: false,
        version: 1,
      }),
    );
    expect(galleryStore.patchItem).toHaveBeenCalledWith(updated);
  });

  it('clears manual classification overrides when automatic is selected', async () => {
    const { fixture, mediaService } = await createComponent({
      get: vi.fn(() =>
        of(
          makeDetail('m1', {
            is_nsfw_override: true,
            is_sensitive_override: false,
          }),
        ),
      ),
    });

    fixture.componentInstance.beginEdit();
    fixture.componentInstance.updateNsfwOverride(null);
    fixture.componentInstance.updateSensitiveOverride(null);
    fixture.componentInstance.save();
    await fixture.whenStable();

    expect(mediaService.update).toHaveBeenCalledWith(
      'm1',
      expect.objectContaining({
        is_nsfw_override: null,
        is_sensitive_override: null,
      }),
    );
  });

  it('shows save errors and load failures without crashing', async () => {
    const { fixture, mediaService } = await createComponent({
      get: vi.fn(() => throwError(() => new Error('detail failed'))),
      update: vi.fn(() => throwError(() => ({ status: 409 }))),
    });

    expect(fixture.nativeElement.textContent).toContain('Unable to load');

    const img = fixture.nativeElement.querySelector('img.inspector-media--image') as HTMLImageElement | null;
    img?.dispatchEvent(new Event('error'));
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent).toContain('Unable to load the media file.');

    fixture.componentInstance.save();
    expect(mediaService.update).toHaveBeenCalledTimes(1);
  });

  it('renders a clickable source link when an external ref only has a url', async () => {
    const url = 'https://x.com/example/status/1';
    const { fixture } = await createComponent({
      get: vi.fn(() =>
        of(
          makeDetail('m1', {
            external_refs: [
              {
                id: 'ref-1',
                provider: 'twitter',
                external_id: null,
                url,
              },
            ],
          }),
        ),
      ),
    });

    const sourceLink = fixture.nativeElement.querySelector('.inspector-field a') as HTMLAnchorElement | null;

    expect(sourceLink?.getAttribute('href')).toBe(url);
    expect(sourceLink?.textContent?.trim()).toBe(url);
  });
});
