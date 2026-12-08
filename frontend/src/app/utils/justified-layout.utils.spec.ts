import { describe, expect, it } from 'vitest';
import { MediaRead, MediaType, ProcessingStatus, TaggingStatus } from '../models/media';
import {
  JustifiedDayGroup,
  JustifiedMonthGroup,
  MonthLayoutSpacing,
  ROW_VIRTUALIZATION_THRESHOLD,
  aspectRatioForMedia,
  buildMonthRowLayout,
  buildSkeletonDayGroup,
  estimateBucketHeight,
  estimateMonthGroupHeight,
  findMediaVerticalOffsetInMonth,
  gridGap,
  justifyRows,
  justifySkeletonRows,
  preferredRowHeight,
  sliceVirtualMonthGroup,
} from './justified-layout.utils';

function makeMedia(id: string, width = 400, height = 300): MediaRead {
  return {
    id,
    filename: `${id}.jpg`,
    original_filename: `${id}.jpg`,
    media_type: MediaType.IMAGE,
    metadata: {
      file_size: 1024,
      width,
      height,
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
}

describe('justified-layout.utils', () => {
  it('prefers preview dimensions over metadata dimensions in aspectRatioForMedia', () => {
    const media: MediaRead = {
      ...makeMedia('m1', 400, 300),
      preview_width: 300,
      preview_height: 400,
    };

    expect(aspectRatioForMedia(media)).toBeCloseTo(0.75, 4);
    expect(aspectRatioForMedia(makeMedia('m2', 400, 300))).toBeCloseTo(4 / 3, 4);
  });

  it('computes responsive row heights and gaps', () => {
    expect(preferredRowHeight(380)).toBe(152);
    expect(preferredRowHeight(500)).toBe(168);
    expect(preferredRowHeight(768)).toBe(210);
    expect(preferredRowHeight(1200)).toBe(240);

    expect(gridGap(800)).toBe(12);
    expect(gridGap(1200)).toBe(16);
  });

  it('packs items into justified rows with stable row keys', () => {
    const items = [
      makeMedia('m1', 1600, 900),
      makeMedia('m2', 1600, 900),
      makeMedia('m3', 900, 1200),
      makeMedia('m4', 1200, 900),
    ];

    const rows = justifyRows(items, 1000, 240, 16);
    expect(rows.length).toBeGreaterThanOrEqual(2);
    expect(rows[0]!.key).toBe('m1');

    const fullRow = rows[0]!;
    const gapTotal = 16 * (fullRow.items.length - 1);
    const widthSum = fullRow.items.reduce((sum, item) => sum + item.width, 0);
    expect(widthSum + gapTotal).toBeCloseTo(1000, 1);
  });

  it('builds skeleton rows and caps rendered skeletons', () => {
    const rows = justifySkeletonRows(5, 1000, 240, 16);
    expect(rows[0]!.key).toBe('skeleton-0');
    expect(rows.flatMap((r) => r.items)).toHaveLength(5);

    const group = buildSkeletonDayGroup(
      { year: 2026, month: 3, count: 500 },
      1000,
      240,
      16,
      '2026-03',
      'March 2026',
    );
    expect(group.isSkeleton).toBe(true);
    expect(group.itemCount).toBe(500);
    expect(group.rows.flatMap((r) => r.items)).toHaveLength(240);
  });

  it('estimates month group and bucket heights consistently', () => {
    const rows = justifyRows([makeMedia('m1'), makeMedia('m2')], 1200, 240, 16);
    const monthHeight = estimateMonthGroupHeight(
      {
        year: 2026,
        month: 3,
        label: 'March 2026',
        days: [{ date: '2026-03-28', label: 'March 28, 2026', itemCount: 2, rows, isSkeleton: false }],
      },
      1200,
    );
    expect(monthHeight).toBeGreaterThan(200);

    expect(estimateBucketHeight({ year: 2026, month: 3, count: 0 }, 1200, 240, 16)).toBe(82);
    expect(estimateBucketHeight({ year: 2026, month: 3, count: 20 }, 1200, 240, 16)).toBeGreaterThan(
      estimateBucketHeight({ year: 2026, month: 3, count: 2 }, 1200, 240, 16),
    );
  });

  describe('within-month row virtualization layout and slicing', () => {
    const spacing: MonthLayoutSpacing = {
      dayHeaderHeight: 42,
      rowGap: 16,
      dayMargin: 28,
      monthPaddingBottom: 40,
    };

    function makeMultiDayMonth(dayCounts: number[]): JustifiedMonthGroup {
      const days: JustifiedDayGroup[] = dayCounts.map((count, dayIndex) => {
        const dayNum = String(dayCounts.length - dayIndex).padStart(2, '0');
        const items = Array.from({ length: count }, (_, idx) =>
          makeMedia(`d${dayIndex}-m${idx}`, 1200, 900),
        );
        return {
          date: `2026-03-${dayNum}`,
          label: `March ${dayNum}, 2026`,
          itemCount: count,
          rows: justifyRows(items, 1200, 240, 16),
          isSkeleton: false,
        };
      });
      return { year: 2026, month: 3, label: 'March 2026', days };
    }

    function computeRenderedSliceHeight(
      slice: ReturnType<typeof sliceVirtualMonthGroup>,
      layoutSpacing: MonthLayoutSpacing,
    ): number {
      const daysHeight = slice.days.reduce((sum, daySlice, dayIndex) => {
        const visibleRowsHeight = daySlice.visibleRows.reduce(
          (rowSum, row, rowIndex) =>
            rowSum + row.height + (rowIndex > 0 ? layoutSpacing.rowGap : 0),
          0,
        );
        const dayHeight =
          layoutSpacing.dayHeaderHeight +
          daySlice.topSpacerHeight +
          visibleRowsHeight +
          daySlice.bottomSpacerHeight;
        return sum + dayHeight + (dayIndex > 0 ? layoutSpacing.dayMargin : 0);
      }, 0);

      return (
        slice.topSpacerHeight +
        daysHeight +
        slice.bottomSpacerHeight +
        layoutSpacing.monthPaddingBottom
      );
    }

    it('bypasses inner row slicing for small months <= threshold and skeleton months', () => {
      const smallMonth = makeMultiDayMonth([4, 4, 4]);
      const smallLayout = buildMonthRowLayout(smallMonth, spacing);
      expect(smallLayout.totalRows).toBeLessThanOrEqual(ROW_VIRTUALIZATION_THRESHOLD);

      const smallSlice = sliceVirtualMonthGroup(smallMonth, smallLayout, 100, 300);
      expect(smallSlice.topSpacerHeight).toBe(0);
      expect(smallSlice.bottomSpacerHeight).toBe(0);
      expect(smallSlice.days).toHaveLength(smallMonth.days.length);
      for (let i = 0; i < smallSlice.days.length; i += 1) {
        expect(smallSlice.days[i]!.visibleRows).toEqual(smallMonth.days[i]!.rows);
        expect(smallSlice.days[i]!.topSpacerHeight).toBe(0);
        expect(smallSlice.days[i]!.bottomSpacerHeight).toBe(0);
      }

      const skeletonMonth: JustifiedMonthGroup = {
        ...makeMultiDayMonth([100]),
        skeletonHeight: 2000,
        days: [
          buildSkeletonDayGroup(
            { year: 2026, month: 3, count: 100 },
            1200,
            240,
            16,
            '2026-03',
            'March 2026',
          ),
        ],
      };
      const skeletonLayout = buildMonthRowLayout(skeletonMonth, spacing);
      const skeletonSlice = sliceVirtualMonthGroup(skeletonMonth, skeletonLayout, 0, 500);
      expect(skeletonSlice.topSpacerHeight).toBe(0);
      expect(skeletonSlice.bottomSpacerHeight).toBe(0);
      expect(skeletonSlice.days[0]!.visibleRows).toEqual(skeletonMonth.days[0]!.rows);
    });

    it('conserves exact height across arbitrary scroll windows in a 2,000-item month', () => {
      // 20 days x 100 items = 2,000 items
      const hugeMonth = makeMultiDayMonth(Array.from({ length: 20 }, () => 100));
      const layout = buildMonthRowLayout(hugeMonth, spacing);
      expect(layout.totalRows).toBeGreaterThan(ROW_VIRTUALIZATION_THRESHOLD);

      const windows: Array<[number, number]> = [
        [0, 1800],
        [layout.contentHeight * 0.25, layout.contentHeight * 0.25 + 2400],
        [layout.contentHeight * 0.5, layout.contentHeight * 0.5 + 2400],
        [layout.contentHeight - 1500, layout.contentHeight + 1200],
      ];

      for (const [start, end] of windows) {
        const slice = sliceVirtualMonthGroup(hugeMonth, layout, start, end);
        const totalRenderedRows = slice.days.reduce((sum, d) => sum + d.visibleRows.length, 0);
        expect(totalRenderedRows).toBeGreaterThan(0);
        expect(totalRenderedRows).toBeLessThan(30);
        expect(computeRenderedSliceHeight(slice, spacing)).toBeCloseTo(layout.totalHeight, 6);
      }
    });

    it('preserves full un-sliced JustifiedDayGroup on partially virtualized days', () => {
      const singleBigDay = makeMultiDayMonth([400]);
      const layout = buildMonthRowLayout(singleBigDay, spacing);
      const midY = layout.contentHeight * 0.5;
      const slice = sliceVirtualMonthGroup(singleBigDay, layout, midY, midY + 900);

      expect(slice.days).toHaveLength(1);
      const daySlice = slice.days[0]!;
      expect(daySlice.visibleRows.length).toBeLessThan(singleBigDay.days[0]!.rows.length);
      expect(daySlice.group).toBe(singleBigDay.days[0]!);
      expect(daySlice.group.rows.length).toBe(singleBigDay.days[0]!.rows.length);
      expect(daySlice.topSpacerHeight).toBeGreaterThan(0);
      expect(daySlice.bottomSpacerHeight).toBeGreaterThan(0);
      expect(computeRenderedSliceHeight(slice, spacing)).toBeCloseTo(layout.totalHeight, 6);
    });

    it('finds vertical offset for any media item inside a month layout', () => {
      const month = makeMultiDayMonth([120, 120, 120]);
      const layout = buildMonthRowLayout(month, spacing);

      const first = findMediaVerticalOffsetInMonth(layout, 'd0-m0');
      const last = findMediaVerticalOffsetInMonth(layout, 'd2-m119');
      const missing = findMediaVerticalOffsetInMonth(layout, 'does-not-exist');

      expect(first).not.toBeNull();
      expect(first!.top).toBe(spacing.dayHeaderHeight);
      expect(last).not.toBeNull();
      expect(last!.top).toBeGreaterThan(layout.contentHeight * 0.8);
      expect(last!.height).toBeGreaterThan(0);
      expect(missing).toBeNull();
    });
  });
});
