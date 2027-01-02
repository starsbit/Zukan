import { TestBed } from '@angular/core/testing';
import { MatDialog } from '@angular/material/dialog';
import { of } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MediaType, ProcessingStatus, TaggingStatus } from '../../models/media';
import { GalleryStore } from '../../services/gallery.store';
import { MediaService } from '../../services/media.service';
import { MediaClientService } from '../../services/web/media-client.service';
import { TodayStoriesRailComponent } from './today-stories-rail.component';

describe('TodayStoriesRailComponent', () => {
  // "N years ago" is counted from today; only the date is pinned, timers stay real.
  beforeEach(() => void vi.setSystemTime(new Date('2026-04-02T12:00:00Z')));
  afterEach(() => void vi.useRealTimers());

  it('renders one card per years-ago group and opens the matching group', async () => {
    const dialog = { open: vi.fn((..._args: unknown[]) => ({ afterClosed: () => of(undefined) })) };
    const mediaClient = {
      search: vi.fn(() => of({
        items: [
          makeMedia('m1', '2024-04-02T12:00:00Z'),
          makeMedia('m2', '2024-04-02T08:00:00Z'),
          makeMedia('m3', '2023-04-02T12:00:00Z'),
        ],
        total: 3,
        next_cursor: null,
        has_more: false,
        page_size: 100,
      })),
    };

    await TestBed.configureTestingModule({
      imports: [TodayStoriesRailComponent],
      providers: [
        { provide: MatDialog, useValue: dialog },
        { provide: MediaClientService, useValue: mediaClient },
        { provide: GalleryStore, useValue: { patchItem: vi.fn(), removeItem: vi.fn() } },
        {
          provide: MediaService,
          useValue: {
            buildThumbnailUrl: vi.fn((id: string, version?: number | null) =>
              `/api/v1/media/${id}/thumbnail${version != null ? `?v=${version}` : ''}`,
            ),
            buildPosterUrl: vi.fn((id: string, version?: number | null) =>
              `/api/v1/media/${id}/poster${version != null ? `?v=${version}` : ''}`,
            ),
          },
        },
      ],
    }).compileComponents();

    const fixture = TestBed.createComponent(TodayStoriesRailComponent);
    fixture.componentRef.setInput('params', { captured_month: 4, captured_day: 2, captured_before_year: 2026 });
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    const cards = fixture.nativeElement.querySelectorAll('.today-stories__card');
    expect(cards.length).toBe(2);
    expect(fixture.nativeElement.textContent).toContain('2 years ago');
    expect(fixture.nativeElement.textContent).toContain('3 years ago');
    expect(fixture.nativeElement.textContent).not.toContain('Flashbacks');
    expect(fixture.nativeElement.textContent).not.toContain('Public memories');
    expect(fixture.nativeElement.textContent).not.toContain('memories');

    (cards[0] as HTMLButtonElement).click();

    expect(dialog.open).toHaveBeenCalled();
    expect((dialog.open.mock.calls[0]?.[1] as { data?: unknown } | undefined)?.data).toEqual({
      yearsAgo: 2,
      initialIndex: 0,
    });
  });

  it('emits reveal and open requests from the viewer close result', async () => {
    const closeResults: unknown[] = [
      { action: 'reveal', item: { id: 'm1' } },
      { action: 'open', item: { id: 'm1' } },
    ];
    const dialog = { open: vi.fn(() => ({ afterClosed: () => of(closeResults.shift()) })) };
    const mediaClient = {
      search: vi.fn(() => of({
        items: [makeMedia('m1', '2024-04-02T12:00:00Z')],
        total: 1,
        next_cursor: null,
        has_more: false,
        page_size: 100,
      })),
    };

    await TestBed.configureTestingModule({
      imports: [TodayStoriesRailComponent],
      providers: [
        { provide: MatDialog, useValue: dialog },
        { provide: MediaClientService, useValue: mediaClient },
        { provide: GalleryStore, useValue: { patchItem: vi.fn(), removeItem: vi.fn() } },
        {
          provide: MediaService,
          useValue: {
            buildThumbnailUrl: vi.fn((id: string, version?: number | null) =>
              `/api/v1/media/${id}/thumbnail${version != null ? `?v=${version}` : ''}`,
            ),
            buildPosterUrl: vi.fn((id: string, version?: number | null) =>
              `/api/v1/media/${id}/poster${version != null ? `?v=${version}` : ''}`,
            ),
          },
        },
      ],
    }).compileComponents();

    const fixture = TestBed.createComponent(TodayStoriesRailComponent);
    fixture.componentRef.setInput('params', { captured_month: 4, captured_day: 2, captured_before_year: 2026 });
    const revealed: string[] = [];
    const opened: string[] = [];
    fixture.componentInstance.revealRequested.subscribe((item) => revealed.push(item.id));
    fixture.componentInstance.openRequested.subscribe((item) => opened.push(item.id));
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();

    const yearsAgo = fixture.componentInstance.groups()[0]!.yearsAgo;
    fixture.componentInstance.openStory(yearsAgo);
    fixture.componentInstance.openStory(yearsAgo);

    expect(revealed).toEqual(['m1']);
    expect(opened).toEqual(['m1']);
  });
});

function makeMedia(id: string, capturedAt: string) {
  return {
    id,
    filename: `${id}.jpg`,
    original_filename: `${id}.jpg`,
    media_type: MediaType.IMAGE,
    metadata: {
      file_size: 10,
      width: 100,
      height: 100,
      duration_seconds: null,
      frame_count: null,
      mime_type: 'image/jpeg',
      captured_at: capturedAt,
    },
    version: 1,
    uploaded_at: capturedAt,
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
}
