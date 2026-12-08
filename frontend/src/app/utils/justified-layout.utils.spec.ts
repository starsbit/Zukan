import { describe, expect, it } from 'vitest';
import { MediaRead, MediaType, ProcessingStatus, TaggingStatus } from '../models/media';
import {
  aspectRatioForMedia,
  buildSkeletonDayGroup,
  estimateBucketHeight,
  estimateMonthGroupHeight,
  gridGap,
  justifyRows,
  justifySkeletonRows,
  preferredRowHeight,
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
});
