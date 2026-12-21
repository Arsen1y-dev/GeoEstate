import { CITY_IDS } from './cities.mjs';
import type { ApartmentInput } from '../types';
export type ValuationDraft = { input: ApartmentInput; label: string; query: string; hasPoint: boolean; price?: number };
const STORAGE_KEY = 'geoestate-manual-drafts-v1';
type Drafts = Record<string, ValuationDraft>;
let memory: Drafts = {};
let writeBlocked = false;

const knownStrings = ['housing_class', 'renovation', 'building_type', 'bathroom_type', 'windows', 'description'] as const;
const knownNumbers = ['area_living', 'area_kitchen', 'floor', 'floors_total', 'building_year', 'ceiling_height'] as const;
const knownBooleans = ['is_newbuilding', 'is_apartments', 'has_furniture', 'has_appliances', 'has_passenger_elevator',
  'has_freight_elevator', 'parking_underground', 'deal_direct'] as const;
const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);

export function draftFrom(value: unknown, city: string): ValuationDraft | undefined {
  if (!value || typeof value !== 'object') return;
  const row = value as ValuationDraft;
  const original = row.input;
  if (!original || original.city !== city || !finite(original.area_total) || !finite(original.rooms)
      || !Number.isInteger(original.rooms) || original.rooms < 0 || original.rooms > 20 || original.area_total < 0
      || !finite(original.latitude) || !finite(original.longitude) || Math.abs(original.latitude) > 90 || Math.abs(original.longitude) > 180) return;
  const input: ApartmentInput = { city, area_total: original.area_total, rooms: original.rooms,
    latitude: original.latitude, longitude: original.longitude };
  for (const key of knownStrings) {
    if (typeof original[key] === 'string') input[key] = original[key].slice(0, key === 'description' ? 3500 : 80);
  }
  for (const key of knownNumbers) if (finite(original[key])) input[key] = original[key];
  for (const key of knownBooleans) if (typeof original[key] === 'boolean') input[key] = original[key];
  if (Array.isArray(original.nlp_tags)) input.nlp_tags = original.nlp_tags.filter(tag => typeof tag === 'string' && tag.length <= 80).slice(0, 30);
  const label = typeof row.label === 'string' ? row.label.slice(0, 240) : '';
  const query = typeof row.query === 'string' ? row.query.slice(0, 240) : label;
  const price = finite(row.price) ? row.price : undefined;
  return { input, label, query, hasPoint: row.hasPoint === true && !!label, price };
}

function readAll(): Drafts {
  if (writeBlocked) return memory;
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}');
    const valid: Drafts = {};
    for (const city of CITY_IDS) {
      const row = draftFrom(raw?.[city], city);
      if (row) valid[city] = row;
    }
    memory = valid;
  } catch { /* Use the in-memory drafts when browser storage is unavailable or corrupt. */ }
  return memory;
}

export function readValuationDraft(city: string) {
  return CITY_IDS.has(city) ? readAll()[city] : undefined;
}

export function writeValuationDraft(city: string, value?: ValuationDraft) {
  if (!CITY_IDS.has(city)) return;
  const previous = readAll();
  const next = { ...previous };
  const draft = draftFrom(value, city);
  if (draft) next[city] = draft;
  else if (previous[city]) delete next[city];
  else return;
  memory = next;
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(next)); } catch { writeBlocked = true; /* Still restorable during this tab's session. */ }
}
