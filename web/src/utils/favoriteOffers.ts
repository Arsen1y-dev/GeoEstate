import { useSyncExternalStore } from 'react';
import { announceAction } from './actionNotice';
import type { ListingSnapshot, MarketListingTarget, RadarOffer } from '../types';
import { CITIES, externalOfferUrl, isRadarOffer, mapCoordinates, offerKey, radarTimestampLabel, SOURCE_NAMES } from './radar';
import { addressMatchesMarket } from './cities.mjs';
import { mergeReviewAnchor, type FavoriteReviewAnchor } from './favoriteReview';
import { restoreFavoriteOrder, type FavoritePosition } from './favoriteOrder';

const STORAGE_KEY = 'geoestate-favorite-offers-v1';
export type MarketOnlyOffer = MarketListingTarget & {
  market_only: true; city: 'engels'; source: string;
  rooms: number | null; area_total: number; price_observed_at: string;
};
export type SavedListing = RadarOffer | MarketOnlyOffer;
export type FavoriteOffer = { key: string; savedAt: number; offer: SavedListing; review?: FavoriteReviewAnchor };

function isSavedListing(offer: SavedListing, city: string) {
  if (!('market_only' in offer)) return isRadarOffer(offer, city);
  return offer.market_only === true && city === 'engels' && offer.city === city && typeof offer.address === 'string'
    && !!offer.address.trim() && /^\d{1,32}$/.test(offer.offer_id)
    && !!externalOfferUrl(offer.url) && (offer.latitude == null && offer.longitude == null || !!mapCoordinates(offer, city))
    && !!radarTimestampLabel(offer.price_observed_at, city) && Date.parse(offer.price_observed_at) <= Date.now()
    && offer.is_closed === false && Number.isFinite(offer.actual_price) && offer.actual_price > 0
    && (offer.rooms === null || Number.isInteger(offer.rooms) && offer.rooms >= 0 && offer.rooms <= 10)
    && Number.isFinite(offer.area_total) && offer.area_total >= 10 && offer.area_total <= 500;
}

export function marketFavorite(row: ListingSnapshot, includePoint = true): MarketOnlyOffer | undefined {
  if (row?.city !== 'engels' || row.status !== 'observed' || !row.observed_at || row.price == null
      || row.area_total == null || !Object.prototype.hasOwnProperty.call(SOURCE_NAMES, row.source)) return;
  const offer: MarketOnlyOffer = { market_only:true, city:'engels', source:row.source, offer_id:row.offer_id,
    address:row.address, url:row.url, actual_price:row.price, is_closed:false, rooms:row.rooms ?? null, area_total:row.area_total,
    latitude:includePoint ? row.latitude ?? undefined : undefined, longitude:includePoint ? row.longitude ?? undefined : undefined, price_observed_at:row.observed_at };
  return isSavedListing(offer,'engels') && addressMatchesMarket('engels', offer.address) ? offer : undefined;
}
const empty: FavoriteOffer[] = [];

export function decodeFavoriteOffers(value: string | null): FavoriteOffer[] {
  try {
    const result = JSON.parse(value ?? '[]');
    if (!Array.isArray(result)) return empty;
    const seen = new Set<string>();
    return result.filter(entry => {
      if (!entry || !entry.offer || !Number.isFinite(entry.savedAt)) return false;
      const city = entry.offer.city;
      if (!CITIES.has(city) || !Object.prototype.hasOwnProperty.call(SOURCE_NAMES, entry.offer.source) || !isSavedListing(entry.offer, city)
          || entry.key !== offerKey(entry.offer) || seen.has(entry.key)) return false;
      seen.add(entry.key);
      return true;
    });
  } catch { return empty; }
}

function initial() { try { return decodeFavoriteOffers(localStorage.getItem(STORAGE_KEY)); } catch { return empty; } }
let stored = initial();
let persistedRaw: string | null | undefined;
try { persistedRaw=localStorage.getItem(STORAGE_KEY); }catch{/* Restricted browser storage. */}
function syncLatest() {
  try { const raw=localStorage.getItem(STORAGE_KEY); if(raw!==persistedRaw){ stored=decodeFavoriteOffers(raw); persistedRaw=raw; } }
  catch { /* Keep in-memory state when storage is disabled. */ }
}
function persistState() {
  try { const raw=JSON.stringify(stored); localStorage.setItem(STORAGE_KEY,raw); persistedRaw=raw; }
  catch { /* Keep the current tab's in-memory state. */ }
}
let externalRevision=0;
const listeners = new Set<() => void>();
const emit = () => listeners.forEach(fn => fn());

if (typeof window !== 'undefined') window.addEventListener('storage', event => {
  if (event.key === STORAGE_KEY || event.key === null) { const before=stored.map(row=>row.key).sort().join("|"); syncLatest(); if(before!==stored.map(row=>row.key).sort().join("|")) externalRevision++; emit(); }
});

const subscribe = (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; };
export const useFavoriteOfferSyncRevision=()=>useSyncExternalStore(subscribe,()=>externalRevision,()=>0);
export const useFavoriteOffers = () => useSyncExternalStore(subscribe, () => stored, () => empty);

export function setOfferFavorite(offer: SavedListing, fallbackCity: string, saved: boolean) {
  syncLatest();
  const city = offer.city || fallbackCity;
  if (!CITIES.has(city) || !Object.prototype.hasOwnProperty.call(SOURCE_NAMES, offer.source ?? '') || !isSavedListing(offer, city) || saved && !addressMatchesMarket(city, offer.address)) return;
  const key = offerKey(offer, city);
  if (stored.some(entry => entry.key === key) === saved) return;
  const normalized = 'market_only' in offer ? offer : { ...offer, city };
  stored = saved ? [{ key, savedAt: Date.now(), offer: normalized }, ...stored] : stored.filter(entry => entry.key !== key);
  persistState();
  emit();
  announceAction(saved ? 'favoriteAdded' : 'favoriteRemoved');
}

export function undoFavoriteOffer(entry: FavoriteOffer, position: FavoritePosition) {
  syncLatest();
  const restored = restoreFavoriteOrder(stored, entry, position);
  if (restored === stored) return;
  stored = restored;
  persistState();
  emit();
}

export function saveFavoriteReviews(updates: { key: string; savedAt: number; anchor: FavoriteReviewAnchor }[]) {
  if (!updates.length) return;
  syncLatest();
  const byKey = new Map(updates.map(update => [update.key, update]));
  let changed = false;
  const next = stored.map(entry => {
    const update = byKey.get(entry.key);
    if (!update || update.savedAt !== entry.savedAt) return entry;
    const review = mergeReviewAnchor(entry.review, update.anchor);
    if (review === entry.review) return entry;
    changed = true;
    return { ...entry, review };
  });
  if (!changed) return;
  stored = next;
  persistState();
  emit();
}
