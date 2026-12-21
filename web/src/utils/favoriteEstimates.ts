import { useSyncExternalStore } from 'react';
import { announceAction } from './actionNotice';
import type { Estimate } from '../types';
import { isEstimate } from './valuationPresentation';
import { restoreFavoriteOrder, type FavoritePosition } from './favoriteOrder';

const ESTIMATES_STORAGE_KEY = 'geoestate-favorite-estimates-v1';
export type FavoriteEstimate = { key: string; savedAt: number; estimate: Estimate };
const empty: FavoriteEstimate[] = [];

function favoriteIdentity(item: Estimate, legacy: boolean) {
  const { predicted_price, predicted_price_per_m2, confidence_interval, input_mode } = item.prediction;
  const snapshot = [predicted_price, predicted_price_per_m2, confidence_interval.lower_bound, confidence_interval.upper_bound, input_mode ?? null];
  const attributes = Object.entries(item.input).filter(([, value]) => value !== undefined).sort(([a],[b]) => a.localeCompare(b));
  const reference = item.listingReference;
  return JSON.stringify(legacy
    ? [item.label, item.price ?? null, attributes, snapshot]
    : [item.label, item.savedAt, attributes, snapshot, reference?.source ?? null, reference?.offerId ?? null]);
}

export const estimateFavoriteKey = (item: Estimate) => favoriteIdentity(item, false);

export function decodeFavoriteEstimates(value: string | null): FavoriteEstimate[] {
  try {
    const result = JSON.parse(value ?? '[]');
    if (!Array.isArray(result)) return empty;
    const seen = new Set<string>();
    const decoded: FavoriteEstimate[] = [];
    // Old keys included the asking price. Upgrade in memory, retaining genuinely
    // separate calculations; any legacy duplicates of the same calculation
    // keep the latest comparison.
    for (const entry of result.slice().sort((a, b) => (b?.savedAt ?? 0) - (a?.savedAt ?? 0))) {
      if (!entry || !Number.isFinite(entry.savedAt) || !isEstimate(entry.estimate)) continue;
      const key = estimateFavoriteKey(entry.estimate);
      if ((entry.key !== key && entry.key !== favoriteIdentity(entry.estimate, true)) || seen.has(key)) continue;
      seen.add(key);
      decoded.push({ ...entry, key });
    }
    return decoded;
  } catch { return empty; }
}
function initial() { try { return decodeFavoriteEstimates(localStorage.getItem(ESTIMATES_STORAGE_KEY)); } catch { return empty; } }
let stored = initial();
let persistedRaw: string | null | undefined;
try { persistedRaw=localStorage.getItem(ESTIMATES_STORAGE_KEY); }catch{/* Restricted browser storage. */}
function syncLatest() {
  try { const raw=localStorage.getItem(ESTIMATES_STORAGE_KEY); if(raw!==persistedRaw){ stored=decodeFavoriteEstimates(raw); persistedRaw=raw; } }
  catch { /* Keep in-memory state when storage is disabled. */ }
}
function persistState() {
  try { const raw=JSON.stringify(stored); localStorage.setItem(ESTIMATES_STORAGE_KEY,raw); persistedRaw=raw; }
  catch { /* Keep the current tab's in-memory state. */ }
}
const listeners = new Set<() => void>();
const notify = () => listeners.forEach(callback => callback());

if (typeof window !== 'undefined') window.addEventListener('storage', event => {
  if (event.key === ESTIMATES_STORAGE_KEY || event.key === null) { syncLatest(); notify(); }
});
const subscribe = (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; };
export const useFavoriteEstimates = () => useSyncExternalStore(subscribe, () => stored, () => empty);

export function setEstimateFavorite(estimate: Estimate, saved: boolean) {
  syncLatest();
  if (!isEstimate(estimate)) return;
  const key = estimateFavoriteKey(estimate);
  const previous = stored.find(entry => entry.key === key);
  if (saved ? previous?.estimate.price === estimate.price && previous != null : previous == null) return;
  const others = stored.filter(entry => entry.key !== key);
  stored = saved ? [{ key, savedAt: Date.now(), estimate }, ...others] : others;
  persistState();
  notify();
  announceAction(saved ? previous ? 'favoriteUpdated' : 'favoriteAdded' : 'favoriteRemoved');
}

export function undoFavoriteEstimate(entry: FavoriteEstimate, position: FavoritePosition) {
  syncLatest();
  const restored = restoreFavoriteOrder(stored, entry, position);
  if (restored === stored) return;
  stored = restored;
  persistState();
  notify();
}
