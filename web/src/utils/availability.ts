import type { ApartmentInput, AvailabilityFields, RadarOffer } from '../types';
type Row = AvailabilityFields & { is_closed?: boolean; snapshot_status?: string; status?: string };
export function availabilityState(row?: Row | null, now = Date.now()) {
  if (!row) return 'unchecked';
  const observed = row.snapshot_status ?? row.status;
  if (row.is_closed || observed === 'withdrawn' || row.availability === 'withdrawn') return 'withdrawn';
  if (observed !== 'observed' || row.availability === 'unchecked') return 'unchecked';
  if (row.availability === 'stale') return 'stale';
  const checked = Date.parse(row.checked_at ?? row.last_recheck_at ?? '');
  if (!Number.isFinite(checked) || checked > now) return 'unchecked';
  if (row.status_observed_at && Date.parse(row.status_observed_at) > checked) return 'unchecked';
  return now - checked > 86400000 ? 'stale' : 'active';
}
export const availabilityLabel = (row?: Row | null) => ({active:'Подтверждено активно', stale:'Проверка устарела', withdrawn:'Снято', unchecked:'Не проверялось'})[availabilityState(row)];
export const availabilityRank = (row?: Row | null) => ({active:0, stale:1, unchecked:2, withdrawn:3})[availabilityState(row)];
const numbers = ['area_living','area_kitchen','ceiling_height','floor','floors_total','building_year'] as const;
const strings = ['housing_class','renovation','building_type','bathroom_type','windows'] as const;
const booleans = ['is_newbuilding','is_apartments','has_furniture','has_appliances','has_passenger_elevator','has_freight_elevator','parking_underground','deal_direct'] as const;
// Never spread raw server JSON into form state or disclose description, seller details or seller price.
export function valuationFields(value: unknown): Partial<ApartmentInput> {
  const result: Partial<ApartmentInput> = {};
  if (!value || typeof value !== 'object') return result;
  const raw = value as Record<string,unknown>;
  for (const key of numbers) if (typeof raw[key] === 'number' && Number.isFinite(raw[key])) result[key] = raw[key];
  for (const key of strings) if (typeof raw[key] === 'string') result[key] = raw[key];
  for (const key of booleans) if (typeof raw[key] === 'boolean') result[key] = raw[key];
  if (Array.isArray(raw.nlp_tags) && raw.nlp_tags.every(x=>typeof x==='string')) result.nlp_tags = raw.nlp_tags;
  return result;
}
export type GroupedOffer = RadarOffer & { relatedOffers?: RadarOffer[]; otherPrices?: RadarOffer[] };
export function groupOffers(rows: RadarOffer[]): GroupedOffer[] {
  const houses = new Map<string,Map<number,{card: GroupedOffer,row: RadarOffer}>>(), cards: GroupedOffer[] = [];
  for (const row of rows) {
    const {address, rooms, floor, floors_total, area_total, actual_price, latitude, longitude} = row;
    if (!address?.trim() || !/\d/.test(address) || !row.offer_id || !row.source ||
        !Number.isInteger(rooms) || !Number.isInteger(floor) || floor == null || floor < 1 ||
        !Number.isInteger(floors_total) || floors_total == null || floors_total < floor ||
        ![area_total,actual_price,latitude,longitude].every(v => typeof v==='number' && Number.isFinite(v) && v>0)) { cards.push(row); continue; }
    const key = JSON.stringify([row.city,address.trim().toLowerCase().replace(/\s+/g,' '),rooms,floor,floors_total,area_total,latitude,longitude,availabilityState(row)==='withdrawn']);
    if (!houses.has(key)) houses.set(key,new Map());
    const groups = houses.get(key)!; const first=groups.get(actual_price);
    if (!first) { const card={...row,relatedOffers:[] as RadarOffer[]}; groups.set(actual_price,{card,row}); cards.push(card); }
    else first.card.relatedOffers!.push(row);
  }
  for(const groups of houses.values()) if(groups.size>1) for(const {card} of groups.values())
    card.otherPrices=[...groups.values()].map(item=>item.row).filter(other=>other.actual_price!==card.actual_price && (other.source!==card.source || other.offer_id!==card.offer_id));
  return cards;
}
