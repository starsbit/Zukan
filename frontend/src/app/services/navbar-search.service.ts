import { computed, Injectable, signal } from '@angular/core';
import { MediaType, NsfwFilter, SensitiveFilter, TagFilterMode } from '../models/media';
import { MediaSearchParams } from './web/media-client.service';

export type SearchChipType = 'tag' | 'character' | 'series' | 'ocr';
export type MetadataFilterType = Exclude<SearchChipType, 'ocr'>;
export type SearchQueryParams = Record<string, string | string[] | number | boolean | null>;

export interface SearchParamReader {
  get(name: string): string | null;
  getAll(name: string): string[];
}

export interface SearchChip {
  type: SearchChipType;
  value: string;
}

export interface AppliedSearchState {
  tags: string[];
  characterNames: string[];
  seriesNames: string[];
  ocrText: string | null;
  advanced: AdvancedSearchFilters;
}

export interface AdvancedSearchFilters {
  excludeTags: string[];
  mode: TagFilterMode | null;
  characterMode: TagFilterMode | null;
  seriesMode: TagFilterMode | null;
  nsfw: NsfwFilter | null;
  sensitive: SensitiveFilter | null;
  status: string | null;
  favorited: boolean | null;
  mediaTypes: MediaType[];
  sortBy: MediaSearchParams['sort_by'] | null;
  sortOrder: MediaSearchParams['sort_order'] | null;
  capturedYear: number | null;
  capturedMonth: number | null;
  capturedDay: number | null;
  capturedAfter: string | null;
  capturedBefore: string | null;
  capturedBeforeYear: number | null;
  uploadedYear: number | null;
  uploadedMonth: number | null;
  uploadedDay: number | null;
  uploadedAfter: string | null;
  uploadedBefore: string | null;
  uploadedBeforeYear: number | null;
}

const SEARCH_QUERY_PARAM_NAMES = [
  'tag',
  'character_name',
  'series_name',
  'ocr_text',
  'exclude_tag',
  'mode',
  'character_mode',
  'series_mode',
  'nsfw',
  'sensitive',
  'status',
  'favorited',
  'media_type',
  'sort_by',
  'sort_order',
  'captured_year',
  'captured_month',
  'captured_day',
  'captured_after',
  'captured_before',
  'captured_before_year',
  'uploaded_year',
  'uploaded_month',
  'uploaded_day',
  'uploaded_after',
  'uploaded_before',
  'uploaded_before_year',
] as const;

type SearchQueryParamName = (typeof SEARCH_QUERY_PARAM_NAMES)[number];

const TAG_FILTER_MODES = new Set<string>(Object.values(TagFilterMode));
const NSFW_FILTERS = new Set<string>(Object.values(NsfwFilter));
const SENSITIVE_FILTERS = new Set<string>(Object.values(SensitiveFilter));
const MEDIA_TYPES = new Set<string>(Object.values(MediaType));
const SORT_BY_VALUES = new Set<string>(['captured_at', 'uploaded_at', 'filename', 'file_size']);
const SORT_ORDER_VALUES = new Set<string>(['asc', 'desc']);

type AdvancedFilterFieldKind =
  | { kind: 'stringArray'; allowed?: Set<string>; deduplicateOnNormalize?: boolean }
  | { kind: 'string' }
  | { kind: 'boolean' }
  | { kind: 'integer' }
  | { kind: 'enum'; allowed: Set<string> };

interface AdvancedFilterFieldSpec<K extends keyof AdvancedSearchFilters = keyof AdvancedSearchFilters> {
  key: K;
  param: SearchQueryParamName & keyof MediaSearchParams;
  spec: AdvancedFilterFieldKind;
}

const ADVANCED_FILTER_FIELDS: readonly AdvancedFilterFieldSpec[] = [
  { key: 'excludeTags', param: 'exclude_tag', spec: { kind: 'stringArray' } },
  { key: 'mode', param: 'mode', spec: { kind: 'enum', allowed: TAG_FILTER_MODES } },
  { key: 'characterMode', param: 'character_mode', spec: { kind: 'enum', allowed: TAG_FILTER_MODES } },
  { key: 'seriesMode', param: 'series_mode', spec: { kind: 'enum', allowed: TAG_FILTER_MODES } },
  { key: 'nsfw', param: 'nsfw', spec: { kind: 'enum', allowed: NSFW_FILTERS } },
  { key: 'sensitive', param: 'sensitive', spec: { kind: 'enum', allowed: SENSITIVE_FILTERS } },
  { key: 'status', param: 'status', spec: { kind: 'string' } },
  { key: 'favorited', param: 'favorited', spec: { kind: 'boolean' } },
  { key: 'mediaTypes', param: 'media_type', spec: { kind: 'stringArray', allowed: MEDIA_TYPES } },
  { key: 'sortBy', param: 'sort_by', spec: { kind: 'enum', allowed: SORT_BY_VALUES } },
  { key: 'sortOrder', param: 'sort_order', spec: { kind: 'enum', allowed: SORT_ORDER_VALUES } },
  { key: 'capturedYear', param: 'captured_year', spec: { kind: 'integer' } },
  { key: 'capturedMonth', param: 'captured_month', spec: { kind: 'integer' } },
  { key: 'capturedDay', param: 'captured_day', spec: { kind: 'integer' } },
  { key: 'capturedAfter', param: 'captured_after', spec: { kind: 'string' } },
  { key: 'capturedBefore', param: 'captured_before', spec: { kind: 'string' } },
  { key: 'capturedBeforeYear', param: 'captured_before_year', spec: { kind: 'integer' } },
  { key: 'uploadedYear', param: 'uploaded_year', spec: { kind: 'integer' } },
  { key: 'uploadedMonth', param: 'uploaded_month', spec: { kind: 'integer' } },
  { key: 'uploadedDay', param: 'uploaded_day', spec: { kind: 'integer' } },
  { key: 'uploadedAfter', param: 'uploaded_after', spec: { kind: 'string' } },
  { key: 'uploadedBefore', param: 'uploaded_before', spec: { kind: 'string' } },
  { key: 'uploadedBeforeYear', param: 'uploaded_before_year', spec: { kind: 'integer' } },
];

const EMPTY_ADVANCED_FILTERS: AdvancedSearchFilters = {
  excludeTags: [],
  mode: null,
  characterMode: null,
  seriesMode: null,
  nsfw: null,
  sensitive: null,
  status: null,
  favorited: null,
  mediaTypes: [],
  sortBy: null,
  sortOrder: null,
  capturedYear: null,
  capturedMonth: null,
  capturedDay: null,
  capturedAfter: null,
  capturedBefore: null,
  capturedBeforeYear: null,
  uploadedYear: null,
  uploadedMonth: null,
  uploadedDay: null,
  uploadedAfter: null,
  uploadedBefore: null,
  uploadedBeforeYear: null,
};

@Injectable({ providedIn: 'root' })
export class NavbarSearchService {
  readonly searchQueryParamNames = [...SEARCH_QUERY_PARAM_NAMES];

  private readonly _draftChips = signal<SearchChip[]>([]);
  private readonly _draftText = signal('');
  private readonly _applied = signal<AppliedSearchState>({
    tags: [],
    characterNames: [],
    seriesNames: [],
    ocrText: null,
    advanced: EMPTY_ADVANCED_FILTERS,
  });
  private skipNextUrlSync = false;

  readonly draftChips = this._draftChips.asReadonly();
  readonly draftText = this._draftText.asReadonly();
  readonly applied = this._applied.asReadonly();
  readonly advancedFilters = computed(() => this._applied().advanced);
  readonly activeAdvancedFilterCount = computed(() => {
    const filters = this._applied().advanced;
    return ADVANCED_FILTER_FIELDS.reduce((count, field) => {
      const value = filters[field.key];
      const active = Array.isArray(value) ? value.length > 0 : value != null;
      return count + (active ? 1 : 0);
    }, 0);
  });
  readonly appliedParams = computed<MediaSearchParams>(() => {
    const applied = this._applied();
    const params: MediaSearchParams = {
      tag: applied.tags.length > 0 ? applied.tags : undefined,
      character_name: applied.characterNames.length > 0 ? applied.characterNames : undefined,
      series_name: applied.seriesNames.length > 0 ? applied.seriesNames : undefined,
      ocr_text: applied.ocrText ?? undefined,
    };
    const mutable = params as Record<string, unknown>;
    for (const field of ADVANCED_FILTER_FIELDS) {
      const value = applied.advanced[field.key];
      mutable[field.param] = Array.isArray(value)
        ? value.length > 0
          ? value
          : undefined
        : value ?? undefined;
    }
    return params;
  });

  setText(value: string): void {
    this._draftText.set(value);
  }

  hydrateFromQueryParams(params: SearchParamReader): void {
    const state = this.stateFromQueryParams(params);
    if (this.searchStatesMatch(state, this._applied())) {
      return;
    }

    const chips: SearchChip[] = [
      ...state.tags.map((value) => ({ type: 'tag' as const, value })),
      ...state.characterNames.map((value) => ({ type: 'character' as const, value })),
      ...state.seriesNames.map((value) => ({ type: 'series' as const, value })),
      ...(state.ocrText ? [{ type: 'ocr' as const, value: state.ocrText }] : []),
    ];

    this._draftChips.set(chips);
    this._draftText.set('');
    this._applied.set(state);
  }

  toQueryParams(state: AppliedSearchState = this._applied()): SearchQueryParams {
    const params: SearchQueryParams = {};
    this.setArrayParam(params, 'tag', state.tags);
    this.setArrayParam(params, 'character_name', state.characterNames);
    this.setArrayParam(params, 'series_name', state.seriesNames);
    this.setScalarParam(params, 'ocr_text', state.ocrText);

    for (const field of ADVANCED_FILTER_FIELDS) {
      const value = state.advanced[field.key];
      if (field.spec.kind === 'stringArray') {
        this.setArrayParam(params, field.param, value as readonly string[]);
      } else {
        this.setScalarParam(
          params,
          field.param,
          value as string | number | boolean | null | undefined,
        );
      }
    }
    return params;
  }

  toQueryParamsWithClears(state: AppliedSearchState = this._applied()): SearchQueryParams {
    const params = this.toQueryParams(state);
    for (const name of SEARCH_QUERY_PARAM_NAMES) {
      if (!(name in params)) {
        params[name] = null;
      }
    }
    return params;
  }

  queryParamsMatch(params: SearchParamReader, state: AppliedSearchState = this._applied()): boolean {
    const current = this.toQueryParams(this.stateFromQueryParams(params));
    const next = this.toQueryParams(state);
    return this.queryParamKey(current) === this.queryParamKey(next);
  }

  suppressNextUrlSync(): void {
    this.skipNextUrlSync = true;
  }

  consumeUrlSyncSuppression(): boolean {
    const skip = this.skipNextUrlSync;
    this.skipNextUrlSync = false;
    return skip;
  }

  addTag(value: string): void {
    this.addMetadataFilter('tag', value);
  }

  addCharacter(value: string): void {
    this.addMetadataFilter('character', value);
  }

  addSeries(value: string): void {
    this.addMetadataFilter('series', value);
  }

  addMetadataFilter(type: MetadataFilterType, value: string): void {
    const normalized = value.trim();
    if (!normalized) {
      return;
    }

    const lowerValue = normalized.toLowerCase();
    this.updateDraftChips((chips) =>
      chips.some((chip) => chip.type === type && chip.value.toLowerCase() === lowerValue)
        ? chips
        : [...chips, { type, value: normalized }],
    );
    this._draftText.set('');
  }

  setOcr(value: string): void {
    const normalized = value.trim();
    this.updateDraftChips((chips) => {
      const withoutOcr = chips.filter((chip) => chip.type !== 'ocr');
      return normalized ? [...withoutOcr, { type: 'ocr', value: normalized }] : withoutOcr;
    });
    this._draftText.set('');
  }

  removeChip(chip: SearchChip): void {
    this.updateDraftChips((chips) =>
      chips.filter((candidate) => !(candidate.type === chip.type && candidate.value === chip.value)),
    );
  }

  removeLastChip(): void {
    this.updateDraftChips((chips) => chips.slice(0, -1));
  }

  setAdvancedFilters(filters: Partial<AdvancedSearchFilters>): void {
    this._applied.update((current) => ({
      ...current,
      advanced: this.normalizeAdvancedFilters({
        ...current.advanced,
        ...filters,
      }),
    }));
  }

  apply(): void {
    const pendingText = this._draftText().trim();
    if (pendingText) {
      this.setOcr(pendingText);
    }

    const chips = this._draftChips();
    this._applied.set({
      tags: chips.filter((chip) => chip.type === 'tag').map((chip) => chip.value),
      characterNames: chips.filter((chip) => chip.type === 'character').map((chip) => chip.value),
      seriesNames: chips.filter((chip) => chip.type === 'series').map((chip) => chip.value),
      ocrText: chips.find((chip) => chip.type === 'ocr')?.value ?? null,
      advanced: this._applied().advanced,
    });
  }

  clear(): void {
    this._draftChips.set([]);
    this._draftText.set('');
    this._applied.set({
      tags: [],
      characterNames: [],
      seriesNames: [],
      ocrText: null,
      advanced: EMPTY_ADVANCED_FILTERS,
    });
  }

  private updateDraftChips(updater: (chips: SearchChip[]) => SearchChip[]): void {
    const current = this._draftChips();
    const next = updater(current);
    if (next === current) {
      return;
    }

    this._draftChips.set(next);
    this.syncAppliedChips();
  }

  private syncAppliedChips(): void {
    const chips = this._draftChips();
    this._applied.update((current) => ({
      ...current,
      tags: chips.filter((chip) => chip.type === 'tag').map((chip) => chip.value),
      characterNames: chips.filter((chip) => chip.type === 'character').map((chip) => chip.value),
      seriesNames: chips.filter((chip) => chip.type === 'series').map((chip) => chip.value),
      ocrText: chips.find((chip) => chip.type === 'ocr')?.value ?? null,
    }));
  }

  private normalizeAdvancedFilters(filters: AdvancedSearchFilters): AdvancedSearchFilters {
    const normalized: Record<string, unknown> = {};
    for (const field of ADVANCED_FILTER_FIELDS) {
      const raw = filters[field.key];
      switch (field.spec.kind) {
        case 'stringArray': {
          const items = raw as string[];
          normalized[field.key] = field.spec.allowed
            ? [...items]
            : items.map((item) => item.trim()).filter(Boolean);
          break;
        }
        case 'string':
          normalized[field.key] = (raw as string | null)?.trim() || null;
          break;
        default:
          normalized[field.key] = raw;
      }
    }
    return normalized as unknown as AdvancedSearchFilters;
  }

  private stateFromQueryParams(params: SearchParamReader): AppliedSearchState {
    const parsedAdvanced: Record<string, unknown> = {};
    for (const field of ADVANCED_FILTER_FIELDS) {
      switch (field.spec.kind) {
        case 'stringArray': {
          const values = this.uniqueTrimmed(params.getAll(field.param));
          parsedAdvanced[field.key] = field.spec.allowed
            ? values.filter((value) => (field.spec as { allowed: Set<string> }).allowed.has(value))
            : values;
          break;
        }
        case 'string':
          parsedAdvanced[field.key] = params.get(field.param)?.trim() || null;
          break;
        case 'boolean':
          parsedAdvanced[field.key] = this.parseBoolean(params.get(field.param));
          break;
        case 'integer':
          parsedAdvanced[field.key] = this.parseInteger(params.get(field.param));
          break;
        case 'enum':
          parsedAdvanced[field.key] = this.parseEnum(params.get(field.param), field.spec.allowed);
          break;
      }
    }

    return {
      tags: this.uniqueTrimmed(params.getAll('tag')),
      characterNames: this.uniqueTrimmed(params.getAll('character_name')),
      seriesNames: this.uniqueTrimmed(params.getAll('series_name')),
      ocrText: params.get('ocr_text')?.trim() || null,
      advanced: this.normalizeAdvancedFilters(parsedAdvanced as unknown as AdvancedSearchFilters),
    };
  }

  private parseEnum(value: string | null, allowed: Set<string>): string | null {
    const normalized = value?.trim() ?? '';
    return allowed.has(normalized) ? normalized : null;
  }

  private parseBoolean(value: string | null): boolean | null {
    if (value === 'true') {
      return true;
    }

    if (value === 'false') {
      return false;
    }

    return null;
  }

  private parseInteger(value: string | null): number | null {
    const normalized = value?.trim() ?? '';
    if (!/^-?\d+$/.test(normalized)) {
      return null;
    }

    const parsed = Number.parseInt(normalized, 10);
    return Number.isSafeInteger(parsed) ? parsed : null;
  }

  private uniqueTrimmed(values: string[]): string[] {
    const seen = new Set<string>();
    const result: string[] = [];
    for (const value of values) {
      const normalized = value.trim();
      const key = normalized.toLowerCase();
      if (!normalized || seen.has(key)) {
        continue;
      }

      seen.add(key);
      result.push(normalized);
    }

    return result;
  }

  private setArrayParam(params: SearchQueryParams, name: string, values: readonly string[]): void {
    const normalized = this.uniqueTrimmed([...values]);
    if (normalized.length > 0) {
      params[name] = normalized;
    }
  }

  private setScalarParam(
    params: SearchQueryParams,
    name: string,
    value: string | number | boolean | null | undefined,
  ): void {
    if (value !== null && value !== undefined && value !== '') {
      params[name] = value;
    }
  }

  private queryParamKey(params: SearchQueryParams): string {
    return Object.keys(params)
      .filter((name) => params[name] !== null)
      .sort()
      .map((name) => {
        const value = params[name];
        const values = Array.isArray(value) ? value : [value];
        return `${name}=${values.map((item) => `${item}`).join('\u0000')}`;
      })
      .join('\u0001');
  }

  private searchStatesMatch(left: AppliedSearchState, right: AppliedSearchState): boolean {
    return (
      this.queryParamKey(this.toQueryParams(left)) === this.queryParamKey(this.toQueryParams(right))
    );
  }
}
