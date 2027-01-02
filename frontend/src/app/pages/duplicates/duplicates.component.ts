import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { RouterOutlet } from '@angular/router';
import { MatButtonModule } from '@angular/material/button';
import { MatIconModule } from '@angular/material/icon';
import { MatProgressSpinnerModule } from '@angular/material/progress-spinner';
import { MatSnackBar } from '@angular/material/snack-bar';
import { MatTooltipModule } from '@angular/material/tooltip';
import { LayoutComponent } from '../../components/layout/layout/layout.component';
import { MediaCardComponent } from '../../components/media-browser/media-card/media-card.component';
import { LookalikeGroup } from '../../models/lookalikes';
import { MediaRead } from '../../models/media';
import { MediaNavigator } from '../../services/media-navigator.service';
import { MediaClientService } from '../../services/web/media-client.service';

const PAGE_SIZE = 12;

type GroupState = 'idle' | 'busy';

@Component({
  selector: 'zukan-duplicates',
  imports: [
    LayoutComponent,
    MediaCardComponent,
    MatButtonModule,
    MatIconModule,
    MatProgressSpinnerModule,
    MatTooltipModule,
    RouterOutlet,
  ],
  templateUrl: './duplicates.component.html',
  styleUrl: './duplicates.component.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class DuplicatesComponent {
  private readonly destroyRef = inject(DestroyRef);
  private readonly client = inject(MediaClientService);
  private readonly navigator = inject(MediaNavigator);
  private readonly snackBar = inject(MatSnackBar);

  readonly groups = signal<LookalikeGroup[]>([]);
  readonly totalGroups = signal(0);
  readonly totalItems = signal(0);
  readonly pendingFingerprints = signal(0);
  readonly loading = signal(false);
  readonly error = signal('');
  /** Per group: the media ids ticked as "keep". */
  readonly keep = signal<Record<string, string[]>>({});
  readonly groupState = signal<Record<string, GroupState>>({});
  readonly resolved = signal(0);

  readonly hasMore = computed(() => this.groups().length + this.resolved() < this.totalGroups());

  constructor() {
    this.load(true);
  }

  load(reset = false): void {
    if (this.loading()) {
      return;
    }
    this.loading.set(true);
    this.error.set('');
    const offset = reset ? 0 : this.groups().length;
    this.client
      .getLookalikes(offset, PAGE_SIZE)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (page) => {
          const groups = reset ? page.groups : [...this.groups(), ...page.groups];
          // The fresh total already leaves out the groups resolved so far.
          this.resolved.set(0);
          this.groups.set(groups);
          this.totalGroups.set(page.total_groups);
          this.totalItems.set(page.total_items);
          this.pendingFingerprints.set(page.pending_fingerprints);
          this.keep.update((current) => {
            const next = reset ? {} : { ...current };
            for (const group of page.groups) {
              next[group.key] ??= [group.suggested_keep_id];
            }
            return next;
          });
          this.loading.set(false);
        },
        error: () => {
          this.error.set('Could not load look-alikes.');
          this.loading.set(false);
        },
      });
  }

  isKept(group: LookalikeGroup, media: MediaRead): boolean {
    return (this.keep()[group.key] ?? []).includes(media.id);
  }

  toggleKeep(group: LookalikeGroup, media: MediaRead): void {
    this.keep.update((current) => {
      const kept = current[group.key] ?? [];
      const next = kept.includes(media.id)
        ? kept.filter((id) => id !== media.id)
        : [...kept, media.id];
      return { ...current, [group.key]: next };
    });
  }

  keptCount(group: LookalikeGroup): number {
    return (this.keep()[group.key] ?? []).length;
  }

  trashCount(group: LookalikeGroup): number {
    return group.items.length - this.keptCount(group);
  }

  busy(group: LookalikeGroup): boolean {
    return this.groupState()[group.key] === 'busy';
  }

  open(media: MediaRead): void {
    this.navigator.open(media.id);
  }

  formatSize(bytes: number | null | undefined): string {
    if (!bytes) {
      return '';
    }
    if (bytes >= 1024 * 1024) {
      return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
    }
    return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  }

  describe(media: MediaRead): string {
    const meta = media.metadata;
    return [
      meta.width && meta.height ? `${meta.width}×${meta.height}` : '',
      this.formatSize(meta.file_size),
    ]
      .filter(Boolean)
      .join(' · ');
  }

  /** Keep the ticked items, trash the rest (their albums, favorite and sources move over). */
  keepSelected(group: LookalikeGroup): void {
    const keepIds = this.orderedKeep(group);
    const trashIds = group.items.map((m) => m.id).filter((id) => !keepIds.includes(id));
    if (keepIds.length === 0 || trashIds.length === 0) {
      return;
    }
    this.run(group, this.client.keepLookalikes(keepIds, trashIds), (result) => {
      const extras = [
        result.albums_merged ? `${result.albums_merged} album${result.albums_merged === 1 ? '' : 's'}` : '',
        result.sources_merged ? `${result.sources_merged} source${result.sources_merged === 1 ? '' : 's'}` : '',
        result.favorite_merged ? 'favorite' : '',
      ].filter(Boolean);
      return (
        `Moved ${result.trashed} to the trash.` +
        (extras.length ? ` Carried over: ${extras.join(', ')}.` : '')
      );
    });
  }

  /** Stack the whole group under the first ticked item. */
  stack(group: LookalikeGroup): void {
    const cover = this.orderedKeep(group)[0] ?? group.suggested_keep_id;
    this.run(
      group,
      this.client.createStack(cover, group.items.map((m) => m.id)),
      (stack) => `Stacked ${stack.items.length} versions. The gallery shows the cover only.`,
    );
  }

  notDuplicates(group: LookalikeGroup): void {
    this.run(
      group,
      this.client.ignoreLookalikes(group.items.map((m) => m.id)),
      () => 'Marked as different pictures.',
    );
  }

  private orderedKeep(group: LookalikeGroup): string[] {
    const kept = new Set(this.keep()[group.key] ?? []);
    return group.items.map((m) => m.id).filter((id) => kept.has(id));
  }

  private run<T>(
    group: LookalikeGroup,
    request: import('rxjs').Observable<T>,
    message: (result: T) => string,
  ): void {
    if (this.busy(group)) {
      return;
    }
    this.groupState.update((state) => ({ ...state, [group.key]: 'busy' }));
    request.pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: (result) => {
        this.groups.update((groups) => groups.filter((g) => g.key !== group.key));
        this.resolved.update((count) => count + 1);
        this.groupState.update((state) => {
          const next = { ...state };
          delete next[group.key];
          return next;
        });
        this.snackBar.open(message(result), 'Close', { duration: 5000 });
        if (this.groups().length < 4 && this.hasMore()) {
          this.load(true);
        }
      },
      error: () => {
        this.groupState.update((state) => ({ ...state, [group.key]: 'idle' }));
        this.snackBar.open('That did not work. Nothing was changed.', 'Close', { duration: 5000 });
      },
    });
  }
}
