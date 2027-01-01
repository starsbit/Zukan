import { BreakpointObserver } from '@angular/cdk/layout';
import { ChangeDetectionStrategy, Component, DestroyRef, computed, effect, ElementRef, inject, Injector, signal, viewChild } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { FormControl, ReactiveFormsModule } from '@angular/forms';
import { MatAutocompleteModule, MatAutocompleteSelectedEvent, MatAutocompleteTrigger } from '@angular/material/autocomplete';
import { MatButtonModule } from '@angular/material/button';
import { MatDialog, MatDialogModule } from '@angular/material/dialog';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatIconModule } from '@angular/material/icon';
import { MatInputModule } from '@angular/material/input';
import { ActivatedRoute, Router } from '@angular/router';
import { SearchFiltersDialogComponent } from '../search-filters-dialog/search-filters-dialog.component';
import { AuthStore } from '../../../../services/web/auth.store';
import { TagsClientService } from '../../../../services/web/tags-client.service';
import { MediaClientService } from '../../../../services/web/media-client.service';
import { NavbarSearchService, SearchChip } from '../../../../services/navbar-search.service';
import { parseMediaUrl } from '../../../../services/media-navigator.service';
import { debounceTime, distinctUntilChanged, forkJoin, of, switchMap } from 'rxjs';
import {
  formatMetadataName,
  normalizeMetadataNameForSubmission,
} from '../../../../utils/media-display.utils';
import { MatSnackBar } from '@angular/material/snack-bar';
import { MatTooltipModule } from '@angular/material/tooltip';
import { AlbumsClientService } from '../../../../services/web/albums-client.service';
import { SmartAlbumQuery } from '../../../../models/albums';
import {
  AlbumFormDialogComponent,
  AlbumFormDialogValue,
} from '../../../album/album-form-dialog/album-form-dialog.component';

type SuggestionType = 'tag' | 'character' | 'series';

interface SearchSuggestion {
  type: SuggestionType;
  value: string;
  label: string;
  subtitle: string;
}

@Component({
  selector: 'zukan-navbar-search',
  standalone: true,
  imports: [
    ReactiveFormsModule,
    MatAutocompleteModule,
    MatButtonModule,
    MatDialogModule,
    MatFormFieldModule,
    MatIconModule,
    MatInputModule,
    MatTooltipModule,
  ],
  templateUrl: './navbar-search.component.html',
  styleUrl: './navbar-search.component.scss',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class NavbarSearchComponent {
  private static readonly MOBILE_QUERY = '(max-width: 1023px)';

  private readonly breakpointObserver = inject(BreakpointObserver);
  private readonly authStore = inject(AuthStore);
  private readonly destroyRef = inject(DestroyRef);
  private readonly dialog = inject(MatDialog);
  private readonly mediaClient = inject(MediaClientService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly searchService = inject(NavbarSearchService);
  private readonly tagsClient = inject(TagsClientService);
  private readonly injector = inject(Injector);
  private readonly snackBar = inject(MatSnackBar, { optional: true });

  readonly autocompleteTrigger = viewChild(MatAutocompleteTrigger);
  readonly searchInput = viewChild<ElementRef<HTMLInputElement>>('searchInput');

  readonly chips = this.searchService.draftChips;
  readonly disabled = computed(() => !this.authStore.isAuthenticated());
  readonly query = new FormControl(
    { value: this.searchService.draftText(), disabled: this.disabled() },
    { nonNullable: true },
  );
  readonly activeAdvancedFilterCount = this.searchService.activeAdvancedFilterCount;
  /** The applied search as GET /media/search parameters, ready to save as a smart album. */
  readonly savableSearch = computed<SmartAlbumQuery | null>(() => {
    if (typeof this.searchService.toQueryParams !== 'function') {
      return null;
    }
    const applied = this.searchService.applied?.();
    const params = applied ? this.searchService.toQueryParams(applied) : this.searchService.toQueryParams();
    const query: SmartAlbumQuery = {};
    for (const [key, raw] of Object.entries(params)) {
      if (raw == null || (Array.isArray(raw) && raw.length === 0)) {
        continue;
      }
      if (Array.isArray(raw)) {
        query[key] =
          key === 'tag' || key === 'exclude_tag'
            ? raw.map((value) => normalizeMetadataNameForSubmission(value) || value.trim())
            : raw.map((value) => value.trim());
      } else {
        query[key] = raw;
      }
    }
    const filterKeys = Object.keys(query).filter((key) => key !== 'sort_by' && key !== 'sort_order');
    return filterKeys.length > 0 ? query : null;
  });
  readonly tagSuggestions = signal<SearchSuggestion[]>([]);
  readonly characterSuggestions = signal<SearchSuggestion[]>([]);
  readonly seriesSuggestions = signal<SearchSuggestion[]>([]);
  readonly isMobile = signal(false);
  readonly mobileExpanded = signal(false);
  readonly shouldShowMobileSummary = computed(() => this.isMobile() && !this.mobileExpanded());
  readonly showSearchField = computed(() => !this.isMobile() || this.mobileExpanded());
  readonly mobileSummaryLabel = computed(() => {
    const chips = this.chips();
    const query = this.query.value.trim();
    if (chips.length > 0) {
      return chips
        .slice(0, 2)
        .map((chip) => this.chipLabel(chip))
        .join(', ');
    }

    if (query) {
      return `Search: ${query}`;
    }

    return 'Search media';
  });

  constructor() {
    this.breakpointObserver.observe(NavbarSearchComponent.MOBILE_QUERY)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(({ matches }) => {
        this.isMobile.set(matches);
        if (!matches) {
          this.mobileExpanded.set(false);
        }
      });

    this.route.queryParamMap
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((params) => {
        this.hydrateSearchFromQueryParams(params);
      });

    effect(() => {
      const value = this.searchService.draftText();
      if (value !== this.query.value) {
        this.query.setValue(value, { emitEvent: false });
      }

      if (this.disabled()) {
        this.query.disable({ emitEvent: false });
        return;
      }

      this.query.enable({ emitEvent: false });
    });

    effect(() => {
      this.readAppliedSearchState();
      if (this.consumeUrlSyncSuppression()) {
        return;
      }

      const params = this.route.snapshot.queryParamMap;
      if (this.queryParamsMatch(params) || parseMediaUrl(this.router.url).mediaId !== null) {
        return;
      }

      void this.router.navigate([], {
        relativeTo: this.route,
        queryParams: this.toQueryParamsWithClears(),
        queryParamsHandling: 'merge',
      });
    });

    this.query.valueChanges.pipe(
      takeUntilDestroyed(this.destroyRef),
      debounceTime(150),
      distinctUntilChanged(),
      switchMap((value) => {
        this.searchService.setText(value);
        const query = value.trim();
        if (!this.authStore.isAuthenticated() || !query) {
          return of({ tags: [], characters: [], series: [] });
        }

        return forkJoin({
          tags: this.tagsClient.list({ q: query, page_size: 6 }),
          characters: this.mediaClient.getCharacterSuggestions(query, 6),
          series: this.mediaClient.getSeriesSuggestions(query, 6),
        });
      }),
    ).subscribe(({ tags, characters, series }) => {
      const query = this.query.value.trim().toLowerCase();
      const activeTags = new Set(
        this.chips()
          .filter((chip) => chip.type === 'tag')
          .map((chip) => chip.value.toLowerCase()),
      );
      const activeCharacters = new Set(
        this.chips()
          .filter((chip) => chip.type === 'character')
          .map((chip) => chip.value.toLowerCase()),
      );
      const activeSeries = new Set(
        this.chips()
          .filter((chip) => chip.type === 'series')
          .map((chip) => chip.value.toLowerCase()),
      );

      this.tagSuggestions.set(
        'items' in tags
          ? tags.items
              .filter((tag) => !activeTags.has(tag.name.toLowerCase()))
              .map((tag) => ({
                type: 'tag' as const,
                value: tag.name,
                label: formatMetadataName(tag.name),
                subtitle: `${tag.media_count} matches`,
              }))
              .sort((left, right) => this.compareSuggestions(left.value, right.value, query))
          : [],
      );
      this.characterSuggestions.set(
        characters
          .filter((character) => !activeCharacters.has(character.name.toLowerCase()))
          .map((character) => ({
            type: 'character' as const,
            value: character.name,
            label: formatMetadataName(character.name),
            subtitle: `${character.media_count} matches`,
          }))
          .sort((left, right) => this.compareSuggestions(left.value, right.value, query)),
      );
      this.seriesSuggestions.set(
        series
          .filter((item) => !activeSeries.has(item.name.toLowerCase()))
          .map((item) => ({
            type: 'series' as const,
            value: item.name,
            label: formatMetadataName(item.name),
            subtitle: `${item.media_count} matches`,
          }))
          .sort((left, right) => this.compareSuggestions(left.value, right.value, query)),
      );
    });
  }

  chipLabel(chip: SearchChip): string {
    return chip.type === 'ocr' ? `OCR: "${chip.value}"` : formatMetadataName(chip.value);
  }

  chipIcon(chip: SearchChip): string {
    switch (chip.type) {
      case 'tag':
        return 'sell';
      case 'character':
        return 'face';
      case 'series':
        return 'auto_stories';
      case 'ocr':
        return 'text_fields';
    }
  }

  hasSuggestions(): boolean {
    return this.tagSuggestions().length + this.characterSuggestions().length + this.seriesSuggestions().length > 0;
  }

  hasSearchValue(): boolean {
    return this.chips().length > 0 || this.query.value.trim().length > 0;
  }

  openMobileSearch(): void {
    this.mobileExpanded.set(true);
    setTimeout(() => this.searchInput()?.nativeElement.focus());
  }

  collapseMobileSearch(): void {
    this.mobileExpanded.set(false);
    this.autocompleteTrigger()?.closePanel();
  }

  onSuggestionSelected(event: MatAutocompleteSelectedEvent): void {
    const suggestion = event.option.value as SearchSuggestion;
    if (suggestion.type === 'tag') {
      this.searchService.addTag(suggestion.value);
    } else if (suggestion.type === 'character') {
      this.searchService.addCharacter(suggestion.value);
    } else {
      this.searchService.addSeries(suggestion.value);
    }

    this.resetInput(true);
    this.clearSuggestions();
  }

  onRemoveChip(chip: SearchChip): void {
    this.searchService.removeChip(chip);
  }

  onBackspace(): void {
    if (!this.query.value.trim()) {
      this.searchService.removeLastChip();
    }
  }

  onEnter(event: Event): void {
    const autocompleteTrigger = this.autocompleteTrigger();
    if (autocompleteTrigger?.panelOpen && autocompleteTrigger.activeOption) {
      return;
    }

    event.preventDefault();
    if (!this.authStore.isAuthenticated()) {
      return;
    }

    this.searchService.setText(this.query.value);
    this.searchService.apply();
    this.resetInput(false);
    this.clearSuggestions();
  }

  onEscape(event: Event): void {
    event.preventDefault();
    this.clearAll();
  }

  clearAll(): void {
    this.searchService.clear();
    this.resetInput(false);
    this.clearSuggestions();
    this.autocompleteTrigger()?.closePanel();
  }

  saveAsSmartAlbum(): void {
    const query = this.savableSearch();
    if (!query) {
      return;
    }
    const albumsClient = this.injector.get(AlbumsClientService);
    const initialName = this.chips()
      .map((chip) => formatMetadataName(chip.value))
      .join(', ')
      .slice(0, 120);
    this.dialog
      .open(AlbumFormDialogComponent, {
        data: {
          title: 'Save search as smart album',
          confirmLabel: 'Create smart album',
          initialName,
          initialIsNsfw: query['nsfw'] === 'only',
        },
        maxWidth: '560px',
        width: '100%',
      })
      .afterClosed()
      .subscribe((value: AlbumFormDialogValue | undefined) => {
        if (!value) {
          return;
        }
        albumsClient
          .create({ ...value, smart_query: query })
          .subscribe({
            next: (album) => {
              const ref = this.snackBar?.open(
                `Smart album "${album.name}" created with ${album.media_count} item${album.media_count === 1 ? '' : 's'}.`,
                'Open',
                { duration: 6000 },
              );
              ref?.onAction().subscribe(() => {
                void this.router.navigate(['/album', album.id]);
              });
            },
            error: () => {
              this.snackBar?.open('Could not create the smart album.', 'Close', { duration: 5000 });
            },
          });
      });
  }

  openFilters(): void {
    const dialogRef = this.dialog.open(SearchFiltersDialogComponent, {
      width: 'min(720px, calc(100vw - 32px))',
      maxWidth: 'calc(100vw - 32px)',
      data: {
        filters: this.searchService.advancedFilters(),
      },
    });

    dialogRef.afterClosed().subscribe((filters) => {
      if (!filters) {
        return;
      }

      this.searchService.setAdvancedFilters(filters);
    });
  }

  private clearSuggestions(): void {
    this.tagSuggestions.set([]);
    this.characterSuggestions.set([]);
    this.seriesSuggestions.set([]);
  }

  private resetInput(emitEvent: boolean): void {
    this.query.reset('', { emitEvent });
    const input = this.searchInput()?.nativeElement;
    if (input) {
      input.value = '';
    }
  }

  private compareSuggestions(left: string, right: string, query: string): number {
    const leftExact = left.toLowerCase().startsWith(query) ? 0 : 1;
    const rightExact = right.toLowerCase().startsWith(query) ? 0 : 1;
    return leftExact - rightExact || left.localeCompare(right);
  }

  private hydrateSearchFromQueryParams(params: Parameters<NavbarSearchService['hydrateFromQueryParams']>[0]): void {
    if (typeof this.searchService.hydrateFromQueryParams === 'function') {
      this.searchService.hydrateFromQueryParams(params);
    }
  }

  private consumeUrlSyncSuppression(): boolean {
    return typeof this.searchService.consumeUrlSyncSuppression === 'function'
      ? this.searchService.consumeUrlSyncSuppression()
      : false;
  }

  private queryParamsMatch(params: Parameters<NavbarSearchService['queryParamsMatch']>[0]): boolean {
    return typeof this.searchService.queryParamsMatch === 'function'
      ? this.searchService.queryParamsMatch(params)
      : true;
  }

  private toQueryParamsWithClears(): ReturnType<NavbarSearchService['toQueryParamsWithClears']> {
    return typeof this.searchService.toQueryParamsWithClears === 'function'
      ? this.searchService.toQueryParamsWithClears()
      : {};
  }

  private readAppliedSearchState(): void {
    if (typeof this.searchService.applied === 'function') {
      this.searchService.applied();
    }
  }
}
