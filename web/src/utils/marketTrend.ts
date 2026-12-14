import type { MarketAnalyticsDay } from '../types';

export const DAY_MS = 86400000;
export const trendDayMs = (day: string) => Date.parse(`${day}T00:00:00Z`);
export const trendHasPrice = (day?: MarketAnalyticsDay) => Number.isFinite(day?.median_ppm2);
export const trendDay = (milliseconds: number) => new Date(milliseconds).toISOString().slice(0, 10);

export function trendSegments(series: MarketAnalyticsDay[]) {
  const segments: MarketAnalyticsDay[][] = [];
  let previous: number | undefined;
  for (const point of series) {
    const day = trendDayMs(point.day);
    if (!trendHasPrice(point)) { previous = undefined; continue; }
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
