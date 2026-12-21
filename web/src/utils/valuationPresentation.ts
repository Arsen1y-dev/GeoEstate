import { CITY_IDS } from './cities.mjs';
import type { Estimate } from '../types';

const HISTORY_KEY = 'geoestate-estimate-history-v1';
const MAX_PER_CITY = 10;

export function isEstimate(value: unknown): value is Estimate {
  if (!value || typeof value !== 'object') return false;
  const row = value as Estimate;
  return typeof row.label === 'string' && row.label.length <= 240 &&
    !!row.input && CITY_IDS.has(row.input.city ?? '') && Number.isFinite(row.input.area_total) &&
    Number.isFinite(row.input.latitude) && Number.isFinite(row.input.longitude) &&
    Number.isFinite(row.input.rooms) && Number.isFinite(row.savedAt) &&
    !!row.prediction && Number.isFinite(row.prediction.predicted_price) &&
    Number.isFinite(row.prediction.predicted_price_per_m2) && !!row.prediction.confidence_interval;
}

export function readEstimateHistory(): Estimate[] {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(HISTORY_KEY) ?? '[]');
    return Array.isArray(parsed) ? cappedHistory(parsed.filter(isEstimate)) : [];
  } catch { return []; }
}

function cappedHistory(history: Estimate[]): Estimate[] {
  const counts = new Map<string, number>();
  return history.filter(row => {
    const city = row.input.city!;
    const count = counts.get(city) ?? 0;
    counts.set(city, count + 1);
    return count < MAX_PER_CITY;
  });
}

export function addEstimate(history: Estimate[], item: Estimate): Estimate[] {
  const same = (old: Estimate) => old.label === item.label && old.price === item.price && JSON.stringify(old.input) === JSON.stringify(item.input);
  return cappedHistory([item, ...history.filter(old => !same(old))]);
}

export function writeEstimateHistory(history: Estimate[]) {
  try { localStorage.setItem(HISTORY_KEY, JSON.stringify(history)); } catch { /* History works in memory if storage is restricted. */ }
}

export function presentationPrice(price: number, lower: number, upper: number) {
  const step = price >= 10_000_000 ? 50_000 : price >= 1_000_000 ? 10_000 : 1000;
  return { price: Math.round(price / step) * step, lower: Math.max(0, Math.floor(lower / step) * step), upper: Math.ceil(upper / step) * step };
}

// Keep location labels untouched in saved drafts, estimates and favorite keys.
export function valuationLocationName(label: string): string {
  return label.startsWith('Точка на карте · ') ? 'Точка на карте' : label;
}

export const observationDate = (value?: string | number | null) => {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? null : new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'short', year: 'numeric' }).format(date);
};

export function sellerPriceForComparison(value?: number) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 1 && value <= 100_000_000_000 ? value : undefined;
}

export function estimateWithSellerPrice(estimate: Estimate, price?: number): Estimate {
  return estimate.price === price ? estimate : { ...estimate, price };
}

export function sellerComparisonText(price: number, estimate: number,
  range: { lower_bound: number; upper_bound: number } | undefined, formatRub: (value: number) => string) {
  const difference = price - estimate;
  const absolute = Math.abs(difference);
  const step = absolute >= 1_000_000 ? 100_000 : absolute >= 100_000 ? 10_000 : 1000;
  const rounded = Math.round(absolute / step) * step;
  const position = difference === 0 ? 'Цена совпадает с ориентиром'
    : absolute < 1000 ? `Цена ${difference > 0 ? 'выше' : 'ниже'} ориентира менее чем на ${formatRub(1000)}`
    : `Примерно на ${formatRub(rounded)} ${difference > 0 ? 'выше' : 'ниже'} ориентира`;
  if (!range) return `${position}.`;
  if (price < range.lower_bound) return `${position}. Цена ниже диапазона оценки.`;
  if (price > range.upper_bound) return `${position}. Цена выше диапазона оценки.`;
  if (price === range.lower_bound && price === range.upper_bound) return `${position} и на границе диапазона оценки.`;
  if (price === range.lower_bound) return `${position} и на нижней границе диапазона оценки.`;
  if (price === range.upper_bound) return `${position} и на верхней границе диапазона оценки.`;
  return `${position}${difference === 0 ? ' и' : ', но'} внутри диапазона оценки.`;
}
