import { TestBed } from '@angular/core/testing';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MediaService } from '../../../../services/media.service';
import { UploadStatusPreviewComponent } from './upload-status-preview.component';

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

describe('UploadStatusPreviewComponent', () => {
  afterEach(() => {
    FakeIntersectionObserver.instances = [];
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('uses buildThumbnailUrl once visible and falls back to buildPosterUrl then icon on error', async () => {
    vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver);
    const mediaService = {
      buildThumbnailUrl: vi.fn((id: string) => `/api/v1/media/${id}/thumbnail`),
      buildPosterUrl: vi.fn((id: string) => `/api/v1/media/${id}/poster`),
    };

    await TestBed.configureTestingModule({
      imports: [UploadStatusPreviewComponent],
      providers: [{ provide: MediaService, useValue: mediaService }],
    }).compileComponents();

    const fixture = TestBed.createComponent(UploadStatusPreviewComponent);
    fixture.componentRef.setInput('mediaId', 'm1');
    fixture.detectChanges();

    expect(fixture.nativeElement.querySelector('img')).toBeNull();

    FakeIntersectionObserver.instances[0].trigger();
    fixture.detectChanges();

    const img = fixture.nativeElement.querySelector('img') as HTMLImageElement;
    expect(img.getAttribute('src')).toBe('/api/v1/media/m1/thumbnail');

    img.dispatchEvent(new Event('error'));
    fixture.detectChanges();
    expect(img.getAttribute('src')).toBe('/api/v1/media/m1/poster');

    img.dispatchEvent(new Event('error'));
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector('img')).toBeNull();
    expect(fixture.componentInstance.failed()).toBe(true);
  });

  it('prefers clientPreviewUrl when provided', async () => {
    await TestBed.configureTestingModule({
      imports: [UploadStatusPreviewComponent],
      providers: [
        {
          provide: MediaService,
          useValue: {
            buildThumbnailUrl: vi.fn(),
            buildPosterUrl: vi.fn(),
          },
        },
      ],
    }).compileComponents();

    const fixture = TestBed.createComponent(UploadStatusPreviewComponent);
    fixture.componentRef.setInput('clientPreviewUrl', 'blob:local-preview');
    fixture.detectChanges();

    const img = fixture.nativeElement.querySelector('img') as HTMLImageElement;
    expect(img.getAttribute('src')).toBe('blob:local-preview');
  });
});
