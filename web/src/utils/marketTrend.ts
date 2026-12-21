import type { MarketAnalyticsDay } from '../types';

export const DAY_MS = 86400000;
export const trendDayMs = (day: string) => Date.parse(`${day}T00:00:00Z`);
export const trendHasPrice = (day?: MarketAnalyticsDay, minDailySample = 3) =>
  !!day && day.covered !== false && day.count >= minDailySample && Number.isFinite(day.median_ppm2) && day.median_ppm2! > 0;
export function observedMedians(series: MarketAnalyticsDay[], minDailySample: number, start?: string | null, end?: string | null) {
  return [...new Map(series.filter(day => trendHasPrice(day, minDailySample)
    && Number.isFinite(trendDayMs(day.day)) && trendDay(trendDayMs(day.day)) === day.day && (!start || day.day >= start) && (!end || day.day <= end))
    .map(day => [day.day, day])).values()].sort((a,b) => a.day.localeCompare(b.day));
}
export function observedPriceChange(points: MarketAnalyticsDay[]) {
  const first = points[0], last = points.at(-1);
  if (!first || !last || first.day === last.day || !first.median_ppm2 || !last.median_ppm2) return undefined;
  return { first, last, percent: 100 * (last.median_ppm2 - first.median_ppm2) / first.median_ppm2 };
}

export const trendDay = (milliseconds: number) => new Date(milliseconds).toISOString().slice(0, 10);

export function trendSegments(series: MarketAnalyticsDay[], minDailySample = 3) {
  const segments: MarketAnalyticsDay[][] = [];
  let previous: number | undefined;
  for (const point of observedMedians(series, minDailySample)) {
    const day = trendDayMs(point.day);
    if (previous != null && day === previous + DAY_MS) segments[segments.length - 1].push(point);
    else segments.push([point]);
    previous = day;
  }
  return segments;
}

export function trendCalendar(start: string, end: string, available: string[], showFull: boolean) {
  const requestedStart = trendDayMs(start), requestedEnd = trendDayMs(end);
  const known = available.map(trendDayMs).filter(day => Number.isFinite(day) && day >= requestedStart && day <= requestedEnd);
  if (!Number.isFinite(requestedStart) || !Number.isFinite(requestedEnd) ||
      requestedEnd < requestedStart || requestedEnd - requestedStart > 100 * DAY_MS || !known.length) return undefined;
  const first = Math.min(...known), last = Math.max(...known);
  return { start: showFull ? requestedStart : first, end: showFull ? requestedEnd : last, last,
    clipped: first !== requestedStart || last !== requestedEnd };
}
