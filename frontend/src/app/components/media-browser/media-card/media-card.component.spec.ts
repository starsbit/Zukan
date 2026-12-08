import { TestBed } from '@angular/core/testing';
import { of, throwError } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MediaRead, MediaType, ProcessingStatus, TaggingStatus } from '../../../models/media';
import { AuthService } from '../../../services/auth.service';
import { MediaService } from '../../../services/media.service';
import { AuthStore } from '../../../services/web/auth.store';
import { MediaCardComponent } from './media-card.component';

class FakeIntersectionObserver {
  static instances: FakeIntersectionObserver[] = [];

  constructor(private readonly callback: IntersectionObserverCallback) {
    FakeIntersectionObserver.instances.push(this);
  }

  observe = vi.fn();
  unobserve = vi.fn();
  disconnect = vi.fn();

  trigger(isIntersecting = true): void {
    this.callback([{ isIntersecting } as IntersectionObserverEntry], this as unknown as IntersectionObserver);
  }
}

function makeMedia(overrides: Partial<MediaRead> = {}): MediaRead {
  const media: MediaRead = {
    id: 'm1',
    filename: 'media.jpg',
    original_filename: null,
    media_type: MediaType.IMAGE,
    metadata: {
      file_size: 10,
      width: 400,
      height: 300,
      duration_seconds: null,
      frame_count: null,
      mime_type: 'image/jpeg',
      captured_at: '2026-03-28T12:00:00Z',
    },
    version: 1,
    uploaded_at: '2026-03-28T12:00:00Z',
    deleted_at: null,
    tags: [],
    ocr_text_override: null,
    is_nsfw: false,
    tagging_status: TaggingStatus.DONE,
    tagging_error: null,
    thumbnail_status: ProcessingStatus.DONE,
    poster_status: ProcessingStatus.NOT_APPLICABLE,
    ocr_text: null,
    is_favorited: false,
  };

  return {
    ...media,
    ...overrides,
  };
}

function createMediaServiceMock() {
  return {
    buildPreviewUrl: vi.fn((id: string, version?: number | null) =>
      `/api/v1/media/${id}/preview${version != null ? `?v=${version}` : ''}`,
    ),
    buildFileUrl: vi.fn((id: string, version?: number | null) =>
      `/api/v1/media/${id}/file${version != null ? `?v=${version}` : ''}`,
    ),
    buildThumbnailUrl: vi.fn((id: string, version?: number | null) =>
      `/api/v1/media/${id}/thumbnail${version != null ? `?v=${version}` : ''}`,
    ),
    buildPosterUrl: vi.fn((id: string, version?: number | null) =>
      `/api/v1/media/${id}/poster${version != null ? `?v=${version}` : ''}`,
    ),
  };
}

describe('MediaCardComponent', () => {
  beforeEach(() => {
    FakeIntersectionObserver.instances = [];
    vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('waits for viewport entry before setting native preview src', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({ version: 2 }));
    fixture.detectChanges();

    expect(fixture.nativeElement.querySelector('img')).toBeNull();
    expect(mediaService.buildPreviewUrl).not.toHaveBeenCalled();

    FakeIntersectionObserver.instances[0].trigger();
    fixture.detectChanges();

    expect(mediaService.buildPreviewUrl).toHaveBeenCalledWith('m1', 2);
    expect(fixture.nativeElement.querySelector('img')?.getAttribute('src')).toBe('/api/v1/media/m1/preview?v=2');

    const card = fixture.nativeElement.querySelector('.media-card') as HTMLElement;
    for (const event of ['mouseenter', 'mouseleave']) {
      card.dispatchEvent(new Event(event));
      fixture.detectChanges();
      expect(fixture.nativeElement.querySelector('img')?.getAttribute('src')).toBe('/api/v1/media/m1/preview?v=2');
    }
  });

  it('never requests asset URLs for optimistic: media ids', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({
      id: 'optimistic:temp-1',
      client_is_optimistic: true,
    }));
    fixture.detectChanges();

    FakeIntersectionObserver.instances[0].trigger();
    fixture.detectChanges();

    expect(fixture.nativeElement.querySelector('img')).toBeNull();
    expect(fixture.nativeElement.querySelector('.media-card__placeholder')).not.toBeNull();
    expect(mediaService.buildPreviewUrl).not.toHaveBeenCalled();
    expect(mediaService.buildFileUrl).not.toHaveBeenCalled();
  });

  it('swaps GIF src to buildFileUrl only while hovered', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({
      media_type: MediaType.GIF,
      version: 3,
    }));
    fixture.detectChanges();

    FakeIntersectionObserver.instances[0].trigger();
    fixture.detectChanges();

    expect(mediaService.buildFileUrl).not.toHaveBeenCalled();
    expect(fixture.nativeElement.querySelector('img')?.getAttribute('src')).toBe('/api/v1/media/m1/preview?v=3');

    const card = fixture.nativeElement.querySelector('.media-card') as HTMLElement;
    card.dispatchEvent(new Event('mouseenter'));
    fixture.detectChanges();

    expect(mediaService.buildFileUrl).toHaveBeenCalledWith('m1', 3);
    expect(fixture.nativeElement.querySelector('img')?.getAttribute('src')).toBe('/api/v1/media/m1/file?v=3');

    card.dispatchEvent(new Event('mouseleave'));
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector('img')?.getAttribute('src')).toBe('/api/v1/media/m1/preview?v=3');
  });

  it('renders a muted looping video with poster preview on hover', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({
      id: 'video-1',
      media_type: MediaType.VIDEO,
      poster_status: ProcessingStatus.DONE,
      version: 2,
    }));
    fixture.detectChanges();

    FakeIntersectionObserver.instances[0].trigger();
    fixture.detectChanges();

    expect(fixture.nativeElement.querySelector('img')?.getAttribute('src')).toBe('/api/v1/media/video-1/preview?v=2');

    const card = fixture.nativeElement.querySelector('.media-card') as HTMLElement;
    card.dispatchEvent(new Event('mouseenter'));
    fixture.detectChanges();

    expect(mediaService.buildFileUrl).toHaveBeenCalledWith('video-1', 2);
    const video = fixture.nativeElement.querySelector('video') as HTMLVideoElement | null;
    expect(video).not.toBeNull();
    expect(video?.getAttribute('src')).toBe('/api/v1/media/video-1/file?v=2');
    expect(video?.getAttribute('poster')).toBe('/api/v1/media/video-1/preview?v=2');
    expect(video?.muted).toBe(true);
    expect(video?.loop).toBe(true);

    card.dispatchEvent(new Event('mouseleave'));
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector('video')).toBeNull();
    expect(fixture.nativeElement.querySelector('img')?.getAttribute('src')).toBe('/api/v1/media/video-1/preview?v=2');
  });

  it('renders dominant_color before image load and clears it once loaded', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({
      dominant_color: '#123456',
      preview_width: 300,
      preview_height: 400,
    }));
    fixture.detectChanges();

    expect(fixture.componentInstance.aspectRatio()).toBe(0.75);

    const surface = fixture.nativeElement.querySelector('.media-card__surface') as HTMLElement;
    expect(surface.style.backgroundColor).toBe('rgb(18, 52, 86)');
    expect(fixture.nativeElement.querySelector('.media-card__placeholder--shimmer')).not.toBeNull();

    FakeIntersectionObserver.instances[0].trigger();
    fixture.detectChanges();

    const img = fixture.nativeElement.querySelector('img') as HTMLImageElement;
    expect(img.classList.contains('media-card__image--loaded')).toBe(false);
    expect(fixture.nativeElement.querySelector('.media-card__loading-mask')).not.toBeNull();

    img.dispatchEvent(new Event('load'));
    fixture.detectChanges();

    expect(img.classList.contains('media-card__image--loaded')).toBe(true);
    expect(fixture.nativeElement.querySelector('.media-card__loading-mask')).toBeNull();
    expect(surface.style.backgroundColor).toBe('');
  });

  it('renders a client preview immediately for optimistic media', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({
      thumbnail_status: ProcessingStatus.PENDING,
      client_preview_url: 'blob:local-preview',
      client_is_optimistic: true,
    }));
    fixture.detectChanges();

    expect(fixture.nativeElement.querySelector('img')?.getAttribute('src')).toBe('blob:local-preview');
    expect(mediaService.buildPreviewUrl).not.toHaveBeenCalled();
  });

  it('shows the processing spinner while tagging is pending', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({
      tagging_status: TaggingStatus.PENDING,
      thumbnail_status: ProcessingStatus.DONE,
      poster_status: ProcessingStatus.NOT_APPLICABLE,
    }));
    fixture.detectChanges();

    expect(fixture.nativeElement.querySelector('[aria-label="Processing"]')).not.toBeNull();
  });

  it('shows a centered placeholder spinner while media is still processing without a preview', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({
      thumbnail_status: ProcessingStatus.PENDING,
      poster_status: ProcessingStatus.NOT_APPLICABLE,
    }));
    fixture.detectChanges();

    expect(fixture.nativeElement.querySelector('.media-card__placeholder-spinner')).not.toBeNull();
    expect(fixture.nativeElement.querySelector('.media-card__placeholder--loading')).not.toBeNull();
    expect(fixture.nativeElement.querySelector('img')).toBeNull();
  });

  it('shows the selection control on hover when selectable', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia());
    fixture.componentRef.setInput('selectable', true);
    fixture.detectChanges();

    expect(fixture.nativeElement.querySelector('.media-card__selection-button')).toBeNull();

    const card = fixture.nativeElement.querySelector('.media-card') as HTMLElement;
    card.dispatchEvent(new Event('mouseenter'));
    fixture.detectChanges();

    expect(fixture.nativeElement.querySelector('.media-card__selection-button')).not.toBeNull();
  });

  it('keeps the selection control visible while selection mode is active', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia());
    fixture.componentRef.setInput('selectable', true);
    fixture.componentRef.setInput('selectionMode', true);
    fixture.detectChanges();

    expect(fixture.nativeElement.querySelector('.media-card__selection-button')).not.toBeNull();
  });

  it('emits selectionToggled from the selection button', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia());
    fixture.componentRef.setInput('selectable', true);
    fixture.componentRef.setInput('selectionMode', true);
    fixture.detectChanges();

    let toggled: MediaRead | null = null;
    fixture.componentInstance.selectionToggled.subscribe((media) => {
      toggled = media;
    });

    (fixture.nativeElement.querySelector('.media-card__selection-button') as HTMLButtonElement).click();

    expect((toggled as MediaRead | null)?.id).toBe('m1');
  });

  it('long-presses on touch to enter selection without activating the card', async () => {
    vi.useFakeTimers();
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia());
    fixture.componentRef.setInput('selectable', true);
    fixture.detectChanges();

    let toggled: MediaRead | null = null;
    let activated: MediaRead | null = null;
    fixture.componentInstance.selectionToggled.subscribe((media) => {
      toggled = media;
    });
    fixture.componentInstance.activated.subscribe((media) => {
      activated = media;
    });

    const card = fixture.nativeElement.querySelector('.media-card') as HTMLElement;
    card.dispatchEvent(
      new PointerEvent('pointerdown', {
        pointerId: 1,
        pointerType: 'touch',
        clientX: 120,
        clientY: 160,
        bubbles: true,
      }),
    );

    await vi.advanceTimersByTimeAsync(1000);
    fixture.detectChanges();

    expect((toggled as MediaRead | null)?.id).toBe('m1');

    card.dispatchEvent(
      new PointerEvent('pointerup', {
        pointerId: 1,
        pointerType: 'touch',
        clientX: 120,
        clientY: 160,
        bubbles: true,
      }),
    );
    card.click();

    expect(activated).toBeNull();
  });

  it('emits favoriteToggled when the favorite button is clicked', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({ is_favorited: false }));
    fixture.componentRef.setInput('showFavorite', true);
    fixture.detectChanges();

    const card = fixture.nativeElement.querySelector('.media-card') as HTMLElement;
    card.dispatchEvent(new Event('mouseenter'));
    fixture.detectChanges();

    let emitted: MediaRead | null = null;
    fixture.componentInstance.favoriteToggled.subscribe((m) => { emitted = m; });

    const btn = fixture.nativeElement.querySelector('.media-card__favorite-button') as HTMLButtonElement;
    expect(btn).not.toBeNull();
    btn.click();

    expect((emitted as MediaRead | null)?.id).toBe('m1');
  });

  it('only renders the favorite button while hovered or focused and omits favorite count', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia());
    fixture.componentRef.setInput('showFavorite', true);
    fixture.detectChanges();

    const card = fixture.nativeElement.querySelector('.media-card') as HTMLElement;
    expect(fixture.nativeElement.querySelector('.media-card__favorite-button')).toBeNull();

    card.dispatchEvent(new Event('mouseenter'));
    fixture.detectChanges();

    expect(fixture.nativeElement.querySelector('.media-card__favorite-button')).not.toBeNull();
    expect(fixture.nativeElement.querySelector('.media-card__favorite-count')).toBeNull();

    card.dispatchEvent(new Event('mouseleave'));
    card.dispatchEvent(new FocusEvent('focusin'));
    fixture.detectChanges();

    expect(fixture.nativeElement.querySelector('.media-card__favorite-button')).not.toBeNull();
  });

  it('does not emit activated when the favorite button is clicked', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia());
    fixture.componentRef.setInput('showFavorite', true);
    fixture.detectChanges();

    const card = fixture.nativeElement.querySelector('.media-card') as HTMLElement;
    card.dispatchEvent(new Event('mouseenter'));
    fixture.detectChanges();

    let activated: MediaRead | null = null;
    fixture.componentInstance.activated.subscribe((m) => { activated = m; });

    (fixture.nativeElement.querySelector('.media-card__favorite-button') as HTMLButtonElement).click();

    expect(activated).toBeNull();
  });

  it('shows filled heart when media is already favorited', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({ is_favorited: true }));
    fixture.componentRef.setInput('showFavorite', true);
    fixture.detectChanges();

    const card = fixture.nativeElement.querySelector('.media-card') as HTMLElement;
    card.dispatchEvent(new Event('mouseenter'));
    fixture.detectChanges();

    const btn = fixture.nativeElement.querySelector('.media-card__favorite-button') as HTMLButtonElement;
    expect(btn.getAttribute('aria-pressed')).toBe('true');
    expect(btn.querySelector('mat-icon')?.textContent?.trim()).toBe('favorite');
  });

  it('toggles selection on card click while in selection mode', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia());
    fixture.componentRef.setInput('selectionMode', true);
    fixture.detectChanges();

    let toggled: MediaRead | null = null;
    let activated: MediaRead | null = null;
    fixture.componentInstance.selectionToggled.subscribe((media) => {
      toggled = media;
    });
    fixture.componentInstance.activated.subscribe((media) => {
      activated = media;
    });

    (fixture.nativeElement.querySelector('.media-card') as HTMLElement).click();

    expect((toggled as MediaRead | null)?.id).toBe('m1');
    expect(activated).toBeNull();
  });

  it('does not emit activated for optimistic media that is still processing', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({
      client_is_optimistic: true,
      tagging_status: TaggingStatus.PROCESSING,
      thumbnail_status: ProcessingStatus.PROCESSING,
    }));
    fixture.detectChanges();

    let activated: MediaRead | null = null;
    fixture.componentInstance.activated.subscribe((media) => {
      activated = media;
    });

    const card = fixture.nativeElement.querySelector('.media-card') as HTMLElement;
    card.click();

    expect(activated).toBeNull();
    expect(card.getAttribute('role')).toBeNull();
    expect(card.getAttribute('tabindex')).toBe('-1');
    expect(card.getAttribute('aria-disabled')).toBe('true');
  });

  it('does not emit selection or favorite events for optimistic media that is still processing', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({
      client_is_optimistic: true,
      tagging_status: TaggingStatus.PENDING,
      thumbnail_status: ProcessingStatus.PENDING,
    }));
    fixture.componentRef.setInput('selectable', true);
    fixture.componentRef.setInput('selectionMode', true);
    fixture.componentRef.setInput('showFavorite', true);
    fixture.detectChanges();

    const card = fixture.nativeElement.querySelector('.media-card') as HTMLElement;
    card.dispatchEvent(new Event('mouseenter'));
    fixture.detectChanges();

    let toggled: MediaRead | null = null;
    let favorited: MediaRead | null = null;
    fixture.componentInstance.selectionToggled.subscribe((media) => {
      toggled = media;
    });
    fixture.componentInstance.favoriteToggled.subscribe((media) => {
      favorited = media;
    });

    const selectionButton = fixture.nativeElement.querySelector('.media-card__selection-button') as HTMLButtonElement;
    const favoriteButton = fixture.nativeElement.querySelector('.media-card__favorite-button') as HTMLButtonElement;

    expect(selectionButton.disabled).toBe(true);
    expect(favoriteButton.disabled).toBe(true);

    selectionButton.click();
    favoriteButton.click();

    expect(toggled).toBeNull();
    expect(favorited).toBeNull();
  });

  it('populates synchronous drag data using buildFileUrl for non-video media', async () => {
    const mediaService = createMediaServiceMock();

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({ id: 'm1', version: 4 }));
    fixture.detectChanges();

    const setData = vi.fn();
    const dataTransfer = {
      effectAllowed: 'none',
      setData,
    } as unknown as DataTransfer;

    const dragEvent = {
      dataTransfer,
      preventDefault: vi.fn(),
    } as unknown as DragEvent;

    fixture.componentInstance.onDragStart(dragEvent);

    expect(dragEvent.preventDefault).not.toHaveBeenCalled();
    expect(mediaService.buildFileUrl).toHaveBeenCalledWith('m1', 4);
    expect(setData).toHaveBeenCalledWith('application/x-zukan-media', 'm1');
    expect(setData).toHaveBeenCalledWith(
      'DownloadURL',
      expect.stringContaining('/api/v1/media/m1/file?v=4'),
    );
  });

  it('refreshes media session once on image error when authenticated and marks failed if retry fails', async () => {
    const mediaService = createMediaServiceMock();
    const ensureMediaSession = vi.fn(() => of(void 0));

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [
        { provide: MediaService, useValue: mediaService },
        { provide: AuthStore, useValue: { isAuthenticated: () => true } },
        { provide: AuthService, useValue: { ensureMediaSession } },
      ],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({ id: 'm1', version: 1 }));
    fixture.detectChanges();

    FakeIntersectionObserver.instances[0].trigger();
    fixture.detectChanges();

    const img = fixture.nativeElement.querySelector('img') as HTMLImageElement;
    expect(img.getAttribute('src')).toBe('/api/v1/media/m1/preview?v=1');

    img.dispatchEvent(new Event('error'));
    fixture.detectChanges();

    expect(ensureMediaSession).toHaveBeenCalledTimes(1);
    expect(ensureMediaSession).toHaveBeenCalledWith(true);
    expect(fixture.nativeElement.querySelector('img')?.getAttribute('src')).toBe(
      '/api/v1/media/m1/preview?v=1&retry=1',
    );
    expect(fixture.componentInstance.failed()).toBe(false);

    // Second error for the same media id does not retry again and marks failed
    (fixture.nativeElement.querySelector('img') as HTMLImageElement).dispatchEvent(new Event('error'));
    fixture.detectChanges();

    expect(ensureMediaSession).toHaveBeenCalledTimes(1);
    expect(fixture.componentInstance.failed()).toBe(true);
    expect(fixture.nativeElement.querySelector('img')).toBeNull();
  });

  it('marks failed when ensureMediaSession errors on image error', async () => {
    const mediaService = createMediaServiceMock();
    const ensureMediaSession = vi.fn(() => throwError(() => new Error('unauthorized')));

    await TestBed.configureTestingModule({
      imports: [MediaCardComponent],
      providers: [
        { provide: MediaService, useValue: mediaService },
        { provide: AuthStore, useValue: { isAuthenticated: () => true } },
        { provide: AuthService, useValue: { ensureMediaSession } },
      ],
    }).compileComponents();

    const fixture = TestBed.createComponent(MediaCardComponent);
    fixture.componentRef.setInput('media', makeMedia({ id: 'm1' }));
    fixture.detectChanges();

    FakeIntersectionObserver.instances[0].trigger();
    fixture.detectChanges();

    (fixture.nativeElement.querySelector('img') as HTMLImageElement).dispatchEvent(new Event('error'));
    fixture.detectChanges();

    expect(fixture.componentInstance.failed()).toBe(true);
    expect(fixture.nativeElement.querySelector('img')).toBeNull();
  });
});
