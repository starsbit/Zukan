import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  Injector,
  computed,
  effect,
  inject,
  signal,
  input,
  output,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatDialog } from '@angular/material/dialog';
import { LazyViewportDirective } from '../../directives/lazy-viewport.directive';
import { MediaType } from '../../models/media';
import { TodayStoriesViewerResult, TodayStoryItem } from '../../models/today-stories';
import { MediaSearchParams } from '../../services/web/media-client.service';
import { MediaService } from '../../services/media.service';
import { TodayStoriesStore } from './today-stories.store';
import { TodayStoriesViewerComponent } from './today-stories-viewer.component';

@Component({
  selector: 'zukan-today-stories-rail',
  standalone: true,
  imports: [LazyViewportDirective],
  templateUrl: './today-stories-rail.component.html',
  styleUrl: './today-stories-rail.component.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
  providers: [TodayStoriesStore],
})
export class TodayStoriesRailComponent {
  readonly params = input.required<MediaSearchParams>();
  readonly revealRequested = output<TodayStoryItem>();
  readonly openRequested = output<TodayStoryItem>();

  private readonly destroyRef = inject(DestroyRef);
  private readonly dialog = inject(MatDialog);
  private readonly injector = inject(Injector);
  private readonly mediaService = inject(MediaService);
  protected readonly store = inject(TodayStoriesStore);
  private readonly requestedPreviewIds = new Set<string>();

  readonly groups = this.store.groups;
  readonly hasItems = this.store.hasItems;
  readonly previewUrls = signal<Record<string, string>>({});
  readonly initials = computed(() => 'YA');

  constructor() {
    effect(() => {
      this.store.setParams(this.params());
    });
  }

  loadPreview(item: TodayStoryItem): void {
    if (this.previewUrls()[item.id] || this.requestedPreviewIds.has(item.id)) {
      return;
    }

    this.requestedPreviewIds.add(item.id);
    const url = item.media_type === MediaType.VIDEO
      ? this.mediaService.buildPosterUrl(item.id, item.version)
      : this.mediaService.buildThumbnailUrl(item.id, item.version);

    this.previewUrls.update((current) => ({ ...current, [item.id]: url }));
  }

  onPreviewError(mediaId: string): void {
    this.previewUrls.update((current) => {
      if (!(mediaId in current)) {
        return current;
      }
      const next = { ...current };
      delete next[mediaId];
      return next;
    });
  }

  openStory(yearsAgo: number): void {
    const group = this.groups().find((candidate) => candidate.yearsAgo === yearsAgo);
    if (!group) {
      return;
    }

    const dialogRef = this.dialog.open<TodayStoriesViewerComponent, unknown, TodayStoriesViewerResult>(TodayStoriesViewerComponent, {
      data: { yearsAgo, initialIndex: 0 },
      width: '100%',
      height: '100%',
      maxWidth: '100%',
      maxHeight: '100%',
      autoFocus: false,
      panelClass: 'today-stories-viewer-panel',
      injector: Injector.create({
        providers: [{ provide: TodayStoriesStore, useValue: this.store }],
        parent: this.injector,
      }),
    });

    dialogRef.afterClosed()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((result) => {
        if (result?.action === 'reveal') {
          this.revealRequested.emit(result.item);
        } else if (result?.action === 'open') {
          this.openRequested.emit(result.item);
        }
      });
  }
}
