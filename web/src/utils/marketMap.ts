import type { MarketFeature, MarketMapQuery } from '../types';

export type MarketBounds = Pick<MarketMapQuery, 'min_price' | 'max_price' | 'min_area' | 'max_area' | 'rooms'>;
export const emptyMarketFilters = { min_price: '', max_price: '', min_area: '', max_area: '', rooms: '' };
export type MarketDraft = typeof emptyMarketFilters;

export function marketFilters(draft: MarketDraft): MarketBounds | null {
  const values = Object.fromEntries(Object.entries(draft).map(([key, val]) => [key, val === '' ? undefined : Number(val)])) as MarketBounds;
  if (Object.values(values).some(v => v !== undefined && (!Number.isFinite(v) || v < 0))) return null;
  if ((values.min_price ?? 0) > (values.max_price ?? 1e11) || (values.max_price ?? 0) > 1e11
      || (values.min_area ?? 0) > (values.max_area ?? 500) || (values.max_area ?? 0) > 500
      || (values.rooms !== undefined && (!Number.isInteger(values.rooms) || values.rooms > 10))) return null;
  return values;
}

export function findMarketCell(features: MarketFeature[], latitude: number, longitude: number) {
  return features.find(({ geometry }) => {
    const ring = geometry.coordinates[0] ?? [];
    let inside = false;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const [x, y] = ring[i], [prevX, prevY] = ring[j];
      if ((y > latitude) !== (prevY > latitude) && longitude < (prevX - x) * (latitude - y) / (prevY - y) + x) inside = !inside;
    }
    return inside;
  });
}

export const changeBands = [
  { color: '#155a9d', label: '−10% и ниже' }, { color: '#69a7d4', label: 'от −10% до −3%' },
  { color: '#eeece7', label: 'от −3% до +3%' }, { color: '#e8a56d', label: 'от +3% до +10%' },
  { color: '#ad5735', label: '+10% и выше' }, { color: '#78818d', label: 'Мало истории' },
];

export function changeColor(value: number | null) {
  return changeBands[value === null || !Number.isFinite(value) ? 5 : value <= -10 ? 0 : value < -3 ? 1 : value <= 3 ? 2 : value < 10 ? 3 : 4].color;
}
