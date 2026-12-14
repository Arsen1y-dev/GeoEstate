import { useSyncExternalStore } from 'react';
import type { RadarOffer } from '../types';
import { CITIES, isRadarOffer, offerKey, SOURCE_NAMES } from './radar';
import { mergeReviewAnchor, type FavoriteReviewAnchor } from './favoriteReview';
import { restoreFavoriteOrder, type FavoritePosition } from './favoriteOrder';

const STORAGE_KEY = 'geoestate-favorite-offers-v1';
export type FavoriteOffer = { key: string; savedAt: number; offer: RadarOffer; review?: FavoriteReviewAnchor };
const empty: FavoriteOffer[] = [];

function decode(value: string | null): FavoriteOffer[] {
  try {
    const result = JSON.parse(value ?? '[]');
    if (!Array.isArray(result)) return empty;
    const seen = new Set<string>();
    return result.filter(entry => {
      if (!entry || !entry.offer || !Number.isFinite(entry.savedAt)) return false;
      const city = entry.offer.city;
      if (!CITIES.has(city) || !Object.prototype.hasOwnProperty.call(SOURCE_NAMES, entry.offer.source) || !isRadarOffer(entry.offer, city)
          || entry.key !== offerKey(entry.offer) || seen.has(entry.key)) return false;
      seen.add(entry.key);
      return true;
    });
  } catch { return empty; }
}

function initial() { try { return decode(localStorage.getItem(STORAGE_KEY)); } catch { return empty; } }
let stored = initial();
const listeners = new Set<() => void>();
const emit = () => listeners.forEach(fn => fn());

if (typeof window !== 'undefined') window.addEventListener('storage', event => {
  if (event.key === STORAGE_KEY || event.key === null) { stored = decode(event.newValue); emit(); }
});

const subscribe = (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; };
export const useFavoriteOffers = () => useSyncExternalStore(subscribe, () => stored, () => empty);

export function setOfferFavorite(offer: RadarOffer, fallbackCity: string, saved: boolean) {
  const city = offer.city || fallbackCity;
  if (!CITIES.has(city) || !Object.prototype.hasOwnProperty.call(SOURCE_NAMES, offer.source ?? '') || !isRadarOffer(offer, city)) return;
  const key = offerKey(offer, city);
  if (stored.some(entry => entry.key === key) === saved) return;
  stored = saved ? [{ key, savedAt: Date.now(), offer: { ...offer, city } }, ...stored] : stored.filter(entry => entry.key !== key);
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(stored)); } catch { /* Keep state in this tab if storage is blocked. */ }
  emit();
}

export function undoFavoriteOffer(entry: FavoriteOffer, position: FavoritePosition) {
  const restored = restoreFavoriteOrder(stored, entry, position);
  if (restored === stored) return;
  stored = restored;
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(stored)); } catch { /* Keep in-memory restoration. */ }
  emit();
}

export function saveFavoriteReviews(updates: { key: string; savedAt: number; anchor: FavoriteReviewAnchor }[]) {
  if (!updates.length) return;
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
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(stored)); } catch { /* Current tab still retains the review. */ }
  emit();
}
