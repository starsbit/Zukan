import { GalleryTimelineYear } from '../models/gallery-browser';
import { MediaRead } from '../models/media';
import { TimelineBucket } from '../models/timeline';
import { DayGroup } from './gallery-grouping.utils';

export interface JustifiedRowItem {
  media: MediaRead | null;
  width: number;
  height: number;
}

export interface JustifiedRow {
  key: string;
  items: JustifiedRowItem[];
  height: number;
}

export interface JustifiedDayGroup {
  date: string;
  label: string;
  itemCount: number;
  rows: JustifiedRow[];
  isSkeleton: boolean;
}

export interface JustifiedMonthGroup {
  year: number;
  month: number;
  label: string;
  days: JustifiedDayGroup[];
  skeletonHeight?: number | null;
}

export interface MonthMetric {
  key: string;
  year: number;
  month: number;
  offset: number;
  height: number;
}

export interface MonthLayoutSpacing {
  dayHeaderHeight: number;
  rowGap: number;
  dayMargin: number;
  monthPaddingBottom: number;
}

export interface DayRowLayout {
  date: string;
  dayTop: number;
  rowsTop: number;
  dayBottom: number;
  rows: Array<{ top: number; bottom: number; height: number; mediaIds: string[] }>;
}

export interface MonthRowLayout {
  days: DayRowLayout[];
  totalRows: number;
  contentHeight: number;
  totalHeight: number;
}

export interface VirtualDaySlice {
  group: JustifiedDayGroup;
  visibleRows: JustifiedRow[];
  topSpacerHeight: number;
  bottomSpacerHeight: number;
}

export interface VirtualMonthSlice {
  year: number;
  month: number;
  label: string;
  days: VirtualDaySlice[];
  topSpacerHeight: number;
  bottomSpacerHeight: number;
  skeletonHeight?: number | null;
}

export const ROW_VIRTUALIZATION_THRESHOLD = 16;
export const ROW_OVERSCAN_PX = 1200;
export const DESKTOP_GRID_GAP = 16;
export const MOBILE_GRID_GAP = 12;
export const MIN_ROW_HEIGHT = 120;
export const MIN_ROW_HEIGHT_COMPACT = 132;
export const MAX_ROW_HEIGHT = 320;
export const MAX_ROW_HEIGHT_COMPACT = 260;
export const DEFAULT_ROW_HEIGHT = 240;
export const COMPACT_ROW_HEIGHT = 168;
export const SKELETON_ASPECT_RATIO = 4 / 3;
export const SKELETON_RENDER_LIMIT = 240;
export const DAY_HEADER_ESTIMATE = 42;
export const DAY_SECTION_MARGIN = 28;
export const MONTH_SECTION_MARGIN = 40;

export function clampNumber(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

export function preferredRowHeight(contentWidth: number): number {
  if (contentWidth < 420) {
    return 152;
  }
  if (contentWidth < 560) {
    return COMPACT_ROW_HEIGHT;
  }
  if (contentWidth < 900) {
    return 210;
  }
  return DEFAULT_ROW_HEIGHT;
}

export function gridGap(contentWidth: number): number {
  return contentWidth < 1024 ? MOBILE_GRID_GAP : DESKTOP_GRID_GAP;
}

export function aspectRatioForMedia(media: MediaRead): number {
  const width = media.preview_width ?? media.metadata.width ?? 1;
  const height = media.preview_height ?? media.metadata.height ?? 1;
  return Math.max(width, 1) / Math.max(height, 1);
}

export function justifyRows(
  items: MediaRead[],
  contentWidth: number,
  targetRowHeight: number,
  gap: number,
): JustifiedRow[] {
  const rows: JustifiedRow[] = [];
  let rowItems: MediaRead[] = [];
  let aspectSum = 0;
  const minRowHeight = contentWidth < 1024 ? MIN_ROW_HEIGHT_COMPACT : MIN_ROW_HEIGHT;
  const maxRowHeight = contentWidth < 1024 ? MAX_ROW_HEIGHT_COMPACT : MAX_ROW_HEIGHT;

  const pushRow = (justify: boolean): void => {
    if (rowItems.length === 0) {
      return;
    }

    const gapWidth = gap * Math.max(rowItems.length - 1, 0);
    const naturalHeight = (contentWidth - gapWidth) / Math.max(aspectSum, 0.1);
    const rowHeight = justify
      ? clampNumber(naturalHeight, minRowHeight, maxRowHeight)
      : Math.min(targetRowHeight, maxRowHeight);

    const widths = rowItems.map((item) => rowHeight * aspectRatioForMedia(item));
    if (justify) {
      const totalWidth = widths.reduce((sum, width) => sum + width, 0);
      const scale = totalWidth > 0 ? (contentWidth - gapWidth) / totalWidth : 1;
      for (let index = 0; index < widths.length; index += 1) {
        widths[index] *= scale;
      }
    }

    rows.push({
      key: rowItems[0]!.id,
      height: rowHeight,
      items: rowItems.map((media, index) => ({
        media,
        width: Math.max(widths[index] ?? rowHeight, 1),
        height: rowHeight,
      })),
    });

    rowItems = [];
    aspectSum = 0;
  };

  for (const item of items) {
    rowItems.push(item);
    aspectSum += aspectRatioForMedia(item);

    const gapWidth = gap * Math.max(rowItems.length - 1, 0);
    const projectedHeight = (contentWidth - gapWidth) / Math.max(aspectSum, 0.1);
    if (projectedHeight <= targetRowHeight) {
      pushRow(true);
    }
  }

  pushRow(false);
  return rows;
}

export function justifySkeletonRows(
  count: number,
  contentWidth: number,
  targetRowHeight: number,
  gap: number,
): JustifiedRow[] {
  const rows: JustifiedRow[] = [];
  let remaining = count;
  const minH = contentWidth < 1024 ? MIN_ROW_HEIGHT_COMPACT : MIN_ROW_HEIGHT;
  const maxH = contentWidth < 1024 ? MAX_ROW_HEIGHT_COMPACT : MAX_ROW_HEIGHT;

  while (remaining > 0) {
    const itemsPerRow = Math.max(
      1,
      Math.floor((contentWidth + gap) / (targetRowHeight * SKELETON_ASPECT_RATIO + gap)),
    );
    const batch = Math.min(itemsPerRow, remaining);
    const gapWidth = gap * Math.max(batch - 1, 0);
    const naturalH = (contentWidth - gapWidth) / (batch * SKELETON_ASPECT_RATIO);
    const isFullRow = batch === itemsPerRow && remaining > batch;
    const rowH = isFullRow ? clampNumber(naturalH, minH, maxH) : Math.min(targetRowHeight, maxH);
    const baseW = rowH * SKELETON_ASPECT_RATIO;
    const items: JustifiedRowItem[] = Array.from({ length: batch }, () => ({
      media: null,
      width: baseW,
      height: rowH,
    }));
    if (isFullRow) {
      const totalW = items.reduce((s, item) => s + item.width, 0);
      const scale = (contentWidth - gapWidth) / totalW;
      for (const item of items) {
        item.width *= scale;
      }
    }
    rows.push({ key: `skeleton-${rows.length}`, height: rowH, items });
    remaining -= batch;
  }
  return rows;
}

export function buildSkeletonDayGroup(
  bucket: TimelineBucket,
  contentWidth: number,
  rowHeight: number,
  gap: number,
  monthKey: string,
  label: string,
  fillHeight: number | null = null,
): JustifiedDayGroup {
  const itemsPerRow = Math.max(
    1,
    Math.floor((contentWidth + gap) / (rowHeight * SKELETON_ASPECT_RATIO + gap)),
  );
  const rowsToFill = fillHeight ? Math.ceil(fillHeight / (rowHeight + gap)) : Infinity;
  const count = Math.min(bucket.count, SKELETON_RENDER_LIMIT, rowsToFill * itemsPerRow);
  return {
    date: monthKey,
    label,
    itemCount: bucket.count,
    rows: justifySkeletonRows(count, contentWidth, rowHeight, gap),
    isSkeleton: true,
  };
}

export function estimateMonthGroupHeight(group: JustifiedMonthGroup, contentWidth: number): number {
  const gap = gridGap(contentWidth);
  const daysHeight = group.days.reduce((sum, day, dayIndex) => {
    const rowsHeight = day.rows.reduce(
      (rowSum, row, rowIndex) => rowSum + row.height + (rowIndex > 0 ? gap : 0),
      0,
    );
    return sum + DAY_HEADER_ESTIMATE + rowsHeight + (dayIndex > 0 ? DAY_SECTION_MARGIN : 0);
  }, 0);
  return daysHeight + MONTH_SECTION_MARGIN;
}

export function estimateBucketHeight(
  bucket: TimelineBucket,
  contentWidth: number,
  rowHeight: number,
  gap: number,
): number {
  const count = Math.max(bucket.count, 0);
  if (count === 0) {
    return DAY_HEADER_ESTIMATE + MONTH_SECTION_MARGIN;
  }

  const minH = contentWidth < 1024 ? MIN_ROW_HEIGHT_COMPACT : MIN_ROW_HEIGHT;
  const maxH = contentWidth < 1024 ? MAX_ROW_HEIGHT_COMPACT : MAX_ROW_HEIGHT;
  const itemsPerRow = Math.max(
    1,
    Math.floor((contentWidth + gap) / (rowHeight * SKELETON_ASPECT_RATIO + gap)),
  );
  const justifiedRows = Math.floor(Math.max(count - 1, 0) / itemsPerRow);
  const totalRows = Math.ceil(count / itemsPerRow);
  const gapWidth = gap * Math.max(itemsPerRow - 1, 0);
  const naturalH = (contentWidth - gapWidth) / (itemsPerRow * SKELETON_ASPECT_RATIO);
  const justifiedRowHeight = clampNumber(naturalH, minH, maxH);
  const trailingRowHeight = Math.min(rowHeight, maxH);
  const rowsHeight =
    justifiedRows * justifiedRowHeight
    + trailingRowHeight
    + gap * Math.max(totalRows - 1, 0);
  return DAY_HEADER_ESTIMATE + rowsHeight + MONTH_SECTION_MARGIN;
}

export function monthLayoutSpacingForViewport(
  viewportWidth: number,
  dayHeaderHeight: number,
): MonthLayoutSpacing {
  if (viewportWidth <= 479) {
    return { dayHeaderHeight, rowGap: 10, dayMargin: 18, monthPaddingBottom: 26 };
  }
  if (viewportWidth <= 767) {
    return { dayHeaderHeight, rowGap: 12, dayMargin: 22, monthPaddingBottom: 32 };
  }
  return { dayHeaderHeight, rowGap: 16, dayMargin: 28, monthPaddingBottom: 40 };
}

/** Computes exact cumulative vertical coordinates for every day and row in a month. */
export function buildMonthRowLayout(
  monthGroup: JustifiedMonthGroup,
  spacing: MonthLayoutSpacing,
): MonthRowLayout {
  const days: DayRowLayout[] = [];
  let cursorY = 0;
  let totalRows = 0;

  for (let dayIndex = 0; dayIndex < monthGroup.days.length; dayIndex += 1) {
    const day = monthGroup.days[dayIndex]!;
    if (dayIndex > 0) {
      cursorY += spacing.dayMargin;
    }

    const dayTop = cursorY;
    const rowsTop = dayTop + spacing.dayHeaderHeight;
    let rowCursor = rowsTop;
    const rows: DayRowLayout['rows'] = [];

    for (let rowIndex = 0; rowIndex < day.rows.length; rowIndex += 1) {
      const row = day.rows[rowIndex]!;
      if (rowIndex > 0) {
        rowCursor += spacing.rowGap;
      }
      const top = rowCursor;
      const bottom = top + row.height;
      rows.push({
        top,
        bottom,
        height: row.height,
        mediaIds: row.items
          .map((item) => item.media?.id)
          .filter((id): id is string => id !== undefined),
      });
      rowCursor = bottom;
    }

    const dayBottom = rows.length > 0 ? rows[rows.length - 1]!.bottom : rowsTop;
    days.push({
      date: day.date,
      dayTop,
      rowsTop,
      dayBottom,
      rows,
    });
    cursorY = dayBottom;
    totalRows += day.rows.length;
  }

  const contentHeight = days.length > 0 ? days[days.length - 1]!.dayBottom : 0;
  return {
    days,
    totalRows,
    contentHeight,
    totalHeight: contentHeight + spacing.monthPaddingBottom,
  };
}

/** Slices a month into visible days/rows plus exact top/bottom spacer heights. */
export function sliceVirtualMonthGroup(
  monthGroup: JustifiedMonthGroup,
  layout: MonthRowLayout,
  windowStart: number,
  windowEnd: number,
  threshold = ROW_VIRTUALIZATION_THRESHOLD,
): VirtualMonthSlice {
  const isSkeleton =
    monthGroup.skeletonHeight != null || monthGroup.days.some((day) => day.isSkeleton);

  if (isSkeleton || layout.totalRows <= threshold) {
    return {
      year: monthGroup.year,
      month: monthGroup.month,
      label: monthGroup.label,
      days: monthGroup.days.map((group) => ({
        group,
        visibleRows: group.rows,
        topSpacerHeight: 0,
        bottomSpacerHeight: 0,
      })),
      topSpacerHeight: 0,
      bottomSpacerHeight: 0,
      skeletonHeight: monthGroup.skeletonHeight ?? null,
    };
  }

  const firstDayIndex = layout.days.findIndex(
    (day) => day.dayBottom >= windowStart && day.dayTop <= windowEnd,
  );
  if (firstDayIndex === -1) {
    const aboveWindow = windowEnd < 0;
    return {
      year: monthGroup.year,
      month: monthGroup.month,
      label: monthGroup.label,
      days: [],
      topSpacerHeight: aboveWindow ? 0 : layout.contentHeight,
      bottomSpacerHeight: aboveWindow ? layout.contentHeight : 0,
      skeletonHeight: monthGroup.skeletonHeight ?? null,
    };
  }

  let lastDayIndex = firstDayIndex;
  for (let index = firstDayIndex + 1; index < layout.days.length; index += 1) {
    if (layout.days[index]!.dayTop <= windowEnd) {
      lastDayIndex = index;
    } else {
      break;
    }
  }

  const firstRenderedDay = layout.days[firstDayIndex]!;
  const lastRenderedDay = layout.days[lastDayIndex]!;
  const topSpacerHeight = firstRenderedDay.dayTop;
  const bottomSpacerHeight = Math.max(layout.contentHeight - lastRenderedDay.dayBottom, 0);

  const days: VirtualDaySlice[] = [];
  for (let dayIndex = firstDayIndex; dayIndex <= lastDayIndex; dayIndex += 1) {
    const group = monthGroup.days[dayIndex]!;
    const dayLayout = layout.days[dayIndex]!;

    if (dayLayout.rows.length === 0) {
      days.push({
        group,
        visibleRows: [],
        topSpacerHeight: 0,
        bottomSpacerHeight: 0,
      });
      continue;
    }

    const startRow = dayLayout.rows.findIndex(
      (row) => row.bottom >= windowStart && row.top <= windowEnd,
    );
    if (startRow === -1) {
      days.push({
        group,
        visibleRows: [],
        topSpacerHeight: 0,
        bottomSpacerHeight: Math.max(dayLayout.dayBottom - dayLayout.rowsTop, 0),
      });
      continue;
    }

    let endRow = startRow + 1;
    while (endRow < dayLayout.rows.length && dayLayout.rows[endRow]!.top <= windowEnd) {
      endRow += 1;
    }

    days.push({
      group,
      visibleRows: group.rows.slice(startRow, endRow),
      topSpacerHeight: startRow > 0 ? dayLayout.rows[startRow]!.top - dayLayout.rowsTop : 0,
      bottomSpacerHeight:
        endRow < dayLayout.rows.length
          ? Math.max(dayLayout.dayBottom - dayLayout.rows[endRow - 1]!.bottom, 0)
          : 0,
    });
  }

  return {
    year: monthGroup.year,
    month: monthGroup.month,
    label: monthGroup.label,
    days,
    topSpacerHeight,
    bottomSpacerHeight,
    skeletonHeight: monthGroup.skeletonHeight ?? null,
  };
}

/** Finds the vertical offset and height of the row containing `mediaId` within a month layout. */
export function findMediaVerticalOffsetInMonth(
  layout: MonthRowLayout,
  mediaId: string,
): { top: number; height: number } | null {
  for (const day of layout.days) {
    for (const row of day.rows) {
      if (row.mediaIds.includes(mediaId)) {
        return { top: row.top, height: row.height };
      }
    }
  }
  return null;
}

export function formatMonthKey(year: number, month: number): string {
  return `${year}-${String(month).padStart(2, '0')}`;
}

export function buildJustifiedMonthGroups(options: {
  dayGroups: DayGroup[];
  timeline: TimelineBucket[];
  contentWidth: number;
  includeSkeletons: () => boolean;
  formatMonthLabel: (year: number, month: number) => string;
}): JustifiedMonthGroup[] {
  const { dayGroups, timeline, contentWidth, includeSkeletons, formatMonthLabel } = options;
  const rowHeight = preferredRowHeight(contentWidth);
  const gap = gridGap(contentWidth);

  const realGroupsByMonth = new Map<string, DayGroup[]>();
  for (const group of dayGroups) {
    const key = group.date.slice(0, 7);
    if (!realGroupsByMonth.has(key)) {
      realGroupsByMonth.set(key, []);
    }
    realGroupsByMonth.get(key)!.push(group);
  }

  if (timeline.length === 0 && dayGroups.length > 0) {
    const monthMap = new Map<string, JustifiedMonthGroup>();
    const result: JustifiedMonthGroup[] = [];
    for (const group of dayGroups) {
      const key = group.date.slice(0, 7);
      const [year = 0, month = 0] = key.split('-').map(Number);
      if (!monthMap.has(key)) {
        const mg: JustifiedMonthGroup = {
          year,
          month,
          label: formatMonthLabel(year, month),
          days: [],
        };
        monthMap.set(key, mg);
        result.push(mg);
      }
      monthMap.get(key)!.days.push({
        date: group.date,
        label: group.label,
        itemCount: group.items.length,
        rows: justifyRows(group.items, contentWidth, rowHeight, gap),
        isSkeleton: false,
      });
    }
    return result;
  }

  const result: JustifiedMonthGroup[] = [];
  for (const bucket of timeline) {
    const key = formatMonthKey(bucket.year, bucket.month);
    const monthLabel = formatMonthLabel(bucket.year, bucket.month);
    const monthGroup: JustifiedMonthGroup = {
      year: bucket.year,
      month: bucket.month,
      label: monthLabel,
      days: [],
    };

    if (realGroupsByMonth.has(key)) {
      for (const group of realGroupsByMonth.get(key)!) {
        monthGroup.days.push({
          date: group.date,
          label: group.label,
          itemCount: group.items.length,
          rows: justifyRows(group.items, contentWidth, rowHeight, gap),
          isSkeleton: false,
        });
      }
    } else if (includeSkeletons()) {
      monthGroup.days.push(
        buildSkeletonDayGroup(bucket, contentWidth, rowHeight, gap, key, monthLabel),
      );
    }

    if (monthGroup.days.length > 0) {
      result.push(monthGroup);
    }
  }
  return result;
}

export function buildTimelineYearEntries(
  buckets: TimelineBucket[],
  renderedMonthKeys: ReadonlySet<string>,
  monthSectionId: (year: number, month: number) => string,
): GalleryTimelineYear[] {
  if (buckets.length === 0) {
    return [];
  }

  const totalCount = buckets.reduce((sum, bucket) => sum + Math.max(bucket.count, 0), 0);
  const years: GalleryTimelineYear[] = [];
  const yearMap = new Map<number, GalleryTimelineYear>();
  let cumulativeCount = 0;

  for (const bucket of buckets) {
    let entry = yearMap.get(bucket.year);
    if (!entry) {
      entry = { year: bucket.year, count: 0, months: [] };
      yearMap.set(bucket.year, entry);
      years.push(entry);
    }

    entry.count += bucket.count;
    entry.months.push({
      year: bucket.year,
      month: bucket.month,
      count: bucket.count,
      position: totalCount > 0 ? (cumulativeCount / totalCount) * 100 : 0,
      rendered: renderedMonthKeys.has(formatMonthKey(bucket.year, bucket.month)),
      anchorId: monthSectionId(bucket.year, bucket.month),
    });
    cumulativeCount += Math.max(bucket.count, 0);
  }

  return years;
}

export function computeEstimateScale(options: {
  buckets: TimelineBucket[];
  measuredHeights: Record<string, number>;
  loadedCounts: Map<string, number>;
  contentWidth: number;
  currentScale: number;
  minScale: number;
  maxScale: number;
}): number | null {
  const { buckets, measuredHeights, loadedCounts, contentWidth, currentScale, minScale, maxScale } =
    options;
  const rowHeight = preferredRowHeight(contentWidth);
  const gap = gridGap(contentWidth);
  let measuredSum = 0;
  let estimatedSum = 0;
  for (const bucket of buckets) {
    const key = formatMonthKey(bucket.year, bucket.month);
    const height = measuredHeights[key];
    if (height === undefined || (loadedCounts.get(key) ?? 0) < bucket.count) {
      continue;
    }
    measuredSum += height;
    estimatedSum += estimateBucketHeight(bucket, contentWidth, rowHeight, gap);
  }

  if (estimatedSum <= 0) {
    return null;
  }

  const next = clampNumber(measuredSum / estimatedSum, minScale, maxScale);
  return Math.abs(next - currentScale) / currentScale > 0.02 ? next : null;
}

export function buildVirtualMonthMetrics(options: {
  buckets: TimelineBucket[];
  justifiedGroups: JustifiedMonthGroup[];
  measuredHeights: Record<string, number>;
  layouts: Map<string, MonthRowLayout>;
  loadedCounts: Map<string, number>;
  contentWidth: number;
  estimateScale: number;
}): MonthMetric[] {
  const {
    buckets,
    justifiedGroups,
    measuredHeights,
    layouts,
    loadedCounts,
    contentWidth,
    estimateScale,
  } = options;
  const rowHeight = preferredRowHeight(contentWidth);
  const gap = gridGap(contentWidth);

  if (buckets.length === 0) {
    let offset = 0;
    return justifiedGroups.map((group) => {
      const key = formatMonthKey(group.year, group.month);
      const height =
        measuredHeights[key] ??
        layouts.get(key)?.totalHeight ??
        estimateMonthGroupHeight(group, contentWidth);
      const metric = { key, year: group.year, month: group.month, offset, height };
      offset += height;
      return metric;
    });
  }

  const groups = new Map(
    justifiedGroups
      .filter((group) => group.days.some((day) => !day.isSkeleton))
      .map((group) => [formatMonthKey(group.year, group.month), group] as const),
  );
  let offset = 0;
  return buckets.map((bucket) => {
    const key = formatMonthKey(bucket.year, bucket.month);
    const group = groups.get(key);
    const loaded = loadedCounts.get(key) ?? 0;
    const baseHeight = group
      ? layouts.get(key)?.totalHeight ?? estimateMonthGroupHeight(group, contentWidth)
      : null;
    const groupHeight =
      baseHeight !== null && loaded > 0 ? baseHeight * Math.max(bucket.count / loaded, 1) : null;
    const height =
      measuredHeights[key] ??
      groupHeight ??
      estimateBucketHeight(bucket, contentWidth, rowHeight, gap) * estimateScale;
    const metric = { key, year: bucket.year, month: bucket.month, offset, height };
    offset += height;
    return metric;
  });
}

export function buildRenderedMonthMetrics(
  metrics: MonthMetric[],
  scrollTop: number,
  viewportHeight: number,
  overscanPx: number,
): MonthMetric[] {
  if (metrics.length === 0) {
    return [];
  }

  const last = metrics[metrics.length - 1]!;
  const maxTop = Math.max(last.offset + last.height - viewportHeight, 0);
  const top = Math.min(scrollTop, maxTop);
  const from = Math.max(top - overscanPx, 0);
  const to = top + viewportHeight + overscanPx;
  return metrics.filter((metric) => metric.offset + metric.height >= from && metric.offset <= to);
}

export function buildVirtualMonthSlices(options: {
  timeline: TimelineBucket[];
  justifiedGroups: JustifiedMonthGroup[];
  virtualMetrics: MonthMetric[];
  renderedMetrics: MonthMetric[];
  layouts: Map<string, MonthRowLayout>;
  spacing: MonthLayoutSpacing;
  scrollTop: number;
  viewportHeight: number;
  contentWidth: number;
  monthHasMore: (key: string) => boolean;
  formatMonthLabel: (year: number, month: number) => string;
}): VirtualMonthSlice[] {
  const {
    timeline,
    justifiedGroups,
    virtualMetrics,
    renderedMetrics,
    layouts,
    spacing,
    scrollTop,
    viewportHeight,
    contentWidth,
    monthHasMore,
    formatMonthLabel,
  } = options;
  const metricsByKey = new Map(renderedMetrics.map((metric) => [metric.key, metric] as const));
  const lastMetric = virtualMetrics[virtualMetrics.length - 1];
  const maxTop = lastMetric ? Math.max(lastMetric.offset + lastMetric.height - viewportHeight, 0) : 0;
  const localTop = Math.min(scrollTop, maxTop);

  const sliceMonth = (group: JustifiedMonthGroup, monthOffset: number): VirtualMonthSlice => {
    const key = formatMonthKey(group.year, group.month);
    const layout = layouts.get(key) ?? buildMonthRowLayout(group, spacing);
    return sliceVirtualMonthGroup(
      group,
      layout,
      localTop - monthOffset - ROW_OVERSCAN_PX,
      localTop - monthOffset + viewportHeight + ROW_OVERSCAN_PX,
    );
  };

  if (timeline.length === 0) {
    return justifiedGroups
      .filter((group) => metricsByKey.has(formatMonthKey(group.year, group.month)))
      .map((group) =>
        sliceMonth(group, metricsByKey.get(formatMonthKey(group.year, group.month))!.offset),
      );
  }

  const loadedGroups = new Map(
    justifiedGroups.map((group) => [formatMonthKey(group.year, group.month), group] as const),
  );
  const rowHeight = preferredRowHeight(contentWidth);
  const gap = gridGap(contentWidth);
  const result: VirtualMonthSlice[] = [];

  for (const bucket of timeline) {
    const key = formatMonthKey(bucket.year, bucket.month);
    const metric = metricsByKey.get(key);
    if (!metric) {
      continue;
    }

    const loaded = loadedGroups.get(key);
    if (loaded && loaded.days.some((day) => !day.isSkeleton)) {
      const loadedCount = loaded.days.reduce((sum, day) => sum + day.itemCount, 0);
      const remaining = bucket.count - loadedCount;
      if (monthHasMore(key) && remaining > 0) {
        const partialMonth: JustifiedMonthGroup = {
          ...loaded,
          days: [
            ...loaded.days,
            {
              ...buildSkeletonDayGroup(
                { ...bucket, count: remaining },
                contentWidth,
                rowHeight,
                gap,
                key,
                formatMonthLabel(bucket.year, bucket.month),
                metric.height,
              ),
              date: `${key}-more`,
              label: 'Loading more…',
            },
          ],
          skeletonHeight: metric.height,
        };
        result.push(sliceMonth(partialMonth, metric.offset));
        continue;
      }
      result.push(sliceMonth(loaded, metric.offset));
      continue;
    }

    const monthLabel = formatMonthLabel(bucket.year, bucket.month);
    const skeletonMonth: JustifiedMonthGroup = {
      year: bucket.year,
      month: bucket.month,
      label: monthLabel,
      days: [
        buildSkeletonDayGroup(
          bucket,
          contentWidth,
          rowHeight,
          gap,
          key,
          monthLabel,
          metric.height,
        ),
      ],
      skeletonHeight: metric.height,
    };
    result.push(sliceMonth(skeletonMonth, metric.offset));
  }

  return result;
}
