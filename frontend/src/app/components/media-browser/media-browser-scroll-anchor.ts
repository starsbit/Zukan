import { TimelineBucket } from '../../models/timeline';
import { MonthMetric, clampNumber } from '../../utils/justified-layout.utils';

export interface ScrollAnchor {
  element: HTMLElement;
  top: number;
  month: HTMLElement | null;
  monthTop: number;
  scrollY: number;
}

export function isElementInViewport(element: HTMLElement): boolean {
  const { top, bottom } = element.getBoundingClientRect();
  return bottom > 0 && top < window.innerHeight;
}

export function readViewportHeight(fallbackElement?: HTMLElement | null): number {
  if (typeof window === 'undefined') {
    return fallbackElement?.clientHeight || 900;
  }

  return window.innerHeight || document.documentElement.clientHeight || 900;
}

export function readDocumentScrollTop(): number {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return 0;
  }

  return (
    window.scrollY ||
    document.scrollingElement?.scrollTop ||
    document.documentElement.scrollTop ||
    document.body.scrollTop ||
    0
  );
}

export function measureOffsetWithinContent(target: HTMLElement, content: HTMLElement): number {
  const contentRect = content.getBoundingClientRect();
  const targetRect = target.getBoundingClientRect();
  return targetRect.top - contentRect.top;
}

export function viewportShowsListElement(list: HTMLElement | null | undefined): boolean {
  if (!list || typeof document === 'undefined' || typeof document.elementFromPoint !== 'function') {
    return false;
  }

  const listRect = list.getBoundingClientRect();
  const hit = document.elementFromPoint(listRect.left + Math.min(24, listRect.width / 2), 160);
  return !!hit && list.contains(hit);
}

export function findScrollAnchor(
  list: HTMLElement | null | undefined,
  scrollY: number,
  inViewport: (element: HTMLElement) => boolean = isElementInViewport,
): ScrollAnchor | null {
  if (!list || typeof document === 'undefined' || typeof document.elementFromPoint !== 'function') {
    return null;
  }

  const listRect = list.getBoundingClientRect();
  if (listRect.top >= 0 || listRect.bottom <= 0) {
    return null;
  }

  const focused = document.activeElement?.closest<HTMLElement>('zukan-media-card') ?? null;
  const probeX = listRect.left + Math.min(24, listRect.width / 2);
  const candidates = [
    focused && list.contains(focused) && inViewport(focused) ? focused : null,
    ...[8, 64, 160].map(
      (probeY) =>
        document
          .elementFromPoint(probeX, probeY)
          ?.closest<HTMLElement>(
            'zukan-media-card, .media-browser__day-header, .media-browser__month',
          ) ?? null,
    ),
  ];

  for (const element of candidates) {
    if (element && list.contains(element)) {
      const month = element.closest<HTMLElement>('.media-browser__month');
      return {
        element,
        top: element.getBoundingClientRect().top,
        month,
        monthTop: month?.getBoundingClientRect().top ?? 0,
        scrollY,
      };
    }
  }

  return null;
}

export function hasScrollAnchorShifted(
  anchor: ScrollAnchor | null,
  currentScrollY: number,
): boolean {
  if (!anchor) {
    return false;
  }

  const scrolledSince = currentScrollY - anchor.scrollY;
  if (anchor.element.isConnected) {
    const delta = anchor.element.getBoundingClientRect().top - (anchor.top - scrolledSince);
    return Math.abs(delta) > 1;
  }
  if (anchor.month?.isConnected) {
    const delta = anchor.month.getBoundingClientRect().top - (anchor.monthTop - scrolledSince);
    return Math.abs(delta) > 1;
  }
  return false;
}

export function computeScrollAnchorRestoreDelta(
  anchor: ScrollAnchor | null,
  currentScrollY: number,
  pendingShift: number,
  viewportShowsList: boolean,
): number | null {
  const scrolledSince = anchor ? currentScrollY - anchor.scrollY : 0;
  if (anchor?.element.isConnected) {
    const delta = anchor.element.getBoundingClientRect().top - (anchor.top - scrolledSince);
    return Math.abs(delta) > 1 ? delta : null;
  }
  if (anchor?.month?.isConnected) {
    const delta = anchor.month.getBoundingClientRect().top - (anchor.monthTop - scrolledSince);
    return Math.abs(delta) > 1 ? delta : null;
  }
  if (pendingShift !== 0 && viewportShowsList) {
    return pendingShift;
  }
  return null;
}

export function findActiveMonthMetric(
  metrics: MonthMetric[],
  scrollTop: number,
): MonthMetric | null {
  let low = 0;
  let high = metrics.length - 1;
  let active = metrics[0] ?? null;
  const target = scrollTop + 1;

  while (low <= high) {
    const mid = Math.floor((low + high) / 2);
    const metric = metrics[mid]!;
    if (metric.offset <= target) {
      active = metric;
      low = mid + 1;
    } else {
      high = mid - 1;
    }
  }

  return active;
}

export function progressToLocalTop(
  progress: number,
  metrics: MonthMetric[],
  buckets: TimelineBucket[],
  totalHeight: number,
  maxScrollTop: number,
): number {
  const totalCount = buckets.reduce((sum, bucket) => sum + Math.max(bucket.count, 0), 0);
  const clamped = clampNumber(progress, 0, 1);
  if (metrics.length !== buckets.length || totalCount <= 0 || totalHeight <= 0) {
    return clamped * maxScrollTop;
  }

  if (clamped >= 1) {
    return maxScrollTop;
  }

  const targetCount = clamped * totalCount;
  let cumulative = 0;
  let y = totalHeight;
  for (let index = 0; index < metrics.length; index += 1) {
    const count = Math.max(buckets[index]!.count, 0);
    if (targetCount <= cumulative + count || index === metrics.length - 1) {
      const fraction = count > 0 ? clampNumber((targetCount - cumulative) / count, 0, 1) : 0;
      y = metrics[index]!.offset + fraction * metrics[index]!.height;
      break;
    }
    cumulative += count;
  }

  return Math.min(y, maxScrollTop);
}

export function localTopToProgress(
  localTop: number,
  metrics: MonthMetric[],
  buckets: TimelineBucket[],
  totalHeight: number,
  maxScrollTop: number,
): number {
  const totalCount = buckets.reduce((sum, bucket) => sum + Math.max(bucket.count, 0), 0);
  if (maxScrollTop <= 0) {
    return 0;
  }
  if (metrics.length !== buckets.length || totalCount <= 0 || totalHeight <= 0) {
    return clampNumber(localTop / maxScrollTop, 0, 1);
  }

  if (localTop >= maxScrollTop - 1) {
    return 1;
  }

  const y = Math.max(localTop, 0);
  const metric = findActiveMonthMetric(metrics, y - 1);
  if (!metric) {
    return 0;
  }

  let cumulative = 0;
  for (let index = 0; index < metrics.length; index += 1) {
    const count = Math.max(buckets[index]!.count, 0);
    if (metrics[index]!.key === metric.key) {
      const fraction =
        metric.height > 0 ? clampNumber((y - metric.offset) / metric.height, 0, 1) : 0;
      return clampNumber((cumulative + fraction * count) / totalCount, 0, 1);
    }
    cumulative += count;
  }

  return 1;
}
