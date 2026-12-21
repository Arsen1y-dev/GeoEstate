import { CITY_IDS } from './cities.mjs';
import type { RadarObservation, RadarOffer } from '../types';
import { hasUsableListingNumbers } from './listingReview';

export const SOURCE_NAMES: Record<string, string> = { avito: 'Авито', cian: 'Циан', yandex: 'Яндекс Недвижимость' };
export const CITIES = CITY_IDS;
// Broad coordinate sanity bounds, not jurisdiction boundaries. The catalogue supplies the city identity.
const CITY_BOUNDS: Record<string, [number, number, number, number]> = { moscow: [55.1, 56.2, 36.7, 38.4], spb: [59.45, 60.35, 29.4, 31.1], saratov: [51.2, 52.1, 45.5, 49], engels: [51.2, 52.1, 45.5, 49] };

export function offerKey(item: { city?: string; source?: string; offer_id: string }, city = '') {
  return `${item.city || city}:${item.source ?? ''}:${item.offer_id}`;
}

export function mapCoordinates(item: { city?: string; latitude?: number; longitude?: number }, fallback: string): [number, number] | undefined {
  const [south, north, west, east] = CITY_BOUNDS[item.city || fallback] ?? [];
  const { latitude, longitude } = item;
  return typeof latitude === 'number' && Number.isFinite(latitude) && typeof longitude === 'number' && Number.isFinite(longitude) && latitude >= south && latitude <= north && longitude >= west && longitude <= east
    ? [latitude, longitude] : undefined;
}

export function isRadarOffer(offer: unknown, city: string): offer is RadarOffer {
  if (!offer || typeof offer !== 'object') return false;
  const row = offer as RadarOffer;
  return typeof row.offer_id === 'string' && row.offer_id.length > 0 && typeof row.address === 'string'
    && typeof row.source === 'string' && Object.prototype.hasOwnProperty.call(SOURCE_NAMES, row.source)
    && (!row.city ? city !== 'engels' : row.city === city) && hasUsableListingNumbers(row);
}

export function externalOfferUrl(url?: string) {
  if (typeof url !== 'string') return undefined;
  try {
    const parsed = new URL(url);
    if (parsed.protocol === 'https:' && !parsed.username && !parsed.password && !parsed.port &&
      /^(?:[\w-]+\.)*(?:avito\.ru|realty\.yandex\.ru|cian\.ru)$/.test(parsed.hostname)) return parsed.href;
  } catch { /* Invalid external URL. */ }
  return undefined;
}

export const radarFiltersDefault = { minPrice: '', maxPrice: '', minArea: '', maxArea: '', dateType: 'publication', from: '', to: '', drop: false, favorites: false } as const;
export type RadarFilters = { minPrice: string; maxPrice: string; minArea: string; maxArea: string; dateType: 'publication' | 'first'; from: string; to: string; drop: boolean; favorites: boolean };

export function filtersError(filters: RadarFilters) {
  const check = (lower: string, upper: string) => {
    const min = lower ? Number(lower) : 0, max = upper ? Number(upper) : Infinity;
    return (!Number.isFinite(min) || (upper && !Number.isFinite(max)) || min < 0 || max < 0 || min > max);
  };
  if (check(filters.minPrice, filters.maxPrice) || check(filters.minArea, filters.maxArea)) return 'Проверьте диапазоны: нижняя граница не может быть больше верхней.';
  if (filters.from && filters.to && filters.from > filters.to) return 'Дата начала должна быть раньше даты конца.';
  return '';
}

const marketDayFormat: Record<string, Intl.DateTimeFormat> = Object.fromEntries([...CITIES].map(city => [city, new Intl.DateTimeFormat('sv-SE', {
  timeZone: (city === 'saratov' || city === 'engels') ? 'Europe/Saratov' : 'Europe/Moscow', year: 'numeric', month: '2-digit', day: '2-digit',
})]));

export function localMarketDay(iso: string | null | undefined, city: string) {
  if (typeof iso !== 'string' || !iso.includes('T') || !/(?:Z|[+-]\d{2}:\d{2})$/i.test(iso)) return '';
  const date = new Date(iso);
  return Number.isFinite(date.valueOf()) ? (marketDayFormat[city] ?? marketDayFormat.moscow).format(date) : '';
}

export function normalizeDateLabel(date?: string | null) {
  if (typeof date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return '';
  const parsed = new Date(`${date}T00:00:00Z`);
  if (!Number.isFinite(parsed.valueOf()) || parsed.toISOString().slice(0, 10) !== date) return '';
  return date;
}

export function matchesRadarFilters(item: RadarOffer, filters: RadarFilters, city: string, saved: Set<string>) {
  if (filters.minPrice && item.actual_price < Number(filters.minPrice) || filters.maxPrice && item.actual_price > Number(filters.maxPrice)
      || filters.minArea && item.area_total < Number(filters.minArea) || filters.maxArea && item.area_total > Number(filters.maxArea)) return false;
  if ((filters.minArea || filters.maxArea) && item.observed_fields && item.observed_area==null) return false;
  if (filters.drop && !(typeof item.price_drop_pct === 'number' && item.price_drop_pct > 0)) return false;
  if (filters.favorites && !saved.has(offerKey(item, city))) return false;
  if (filters.from || filters.to) {
    const value = filters.dateType === 'publication' ? normalizeDateLabel(item.published_on) : localMarketDay(item.first_seen_at, city);
    if (!value || filters.from && value < filters.from || filters.to && value > filters.to) return false;
  }
  return true;
}

export function radarChartPoints(raw: RadarObservation[], city: string) {
  const days = new Map<string, RadarObservation>();
  for (const point of raw) {
    if (!point || !Number.isFinite(point.price) || point.price <= 0 || point.is_closed || !localMarketDay(point.checked_at, city)) continue;
    const day = normalizeDateLabel(point.day) || localMarketDay(point.checked_at, city);
    const previous = days.get(day);
    if (!previous || Date.parse(point.checked_at) > Date.parse(previous.checked_at)) days.set(day, { ...point, day });
  }
  return [...days.values()].sort((a, b) => a.day!.localeCompare(b.day!));
}

const radarDayDisplay = new Intl.DateTimeFormat('ru-RU', { timeZone: 'UTC', day: 'numeric', month: 'short', year: 'numeric' });
export function radarDayLabel(day?: string | null) {
  return normalizeDateLabel(day) ? radarDayDisplay.format(new Date(`${day}T00:00:00Z`)) : null;
}
export function radarTimestampLabel(stamp: string | null | undefined, city: string) {
  return radarDayLabel(localMarketDay(stamp, city));
}
