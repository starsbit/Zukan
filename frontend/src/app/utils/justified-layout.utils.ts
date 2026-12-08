import { MediaRead } from '../models/media';
import { TimelineBucket } from '../models/timeline';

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
