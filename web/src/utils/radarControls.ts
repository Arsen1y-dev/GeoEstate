import type { RadarFilters } from './radar';

export type RadarControls = {
  discount: number; rooms: string; sort: string; includeArchive: boolean; filters: RadarFilters;
};

export function radarFilterCount({ discount, rooms, sort, includeArchive, filters }: RadarControls) {
  return [discount !== 15, rooms !== 'all', sort !== 'discount', includeArchive,
    !!(filters.minPrice || filters.maxPrice), !!(filters.minArea || filters.maxArea),
    !!(filters.from || filters.to), filters.drop, filters.favorites].filter(Boolean).length;
}
