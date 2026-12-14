import type { SavedOfferObservation } from '../types';

type DatedPrice = { amount: number; at: string };
type DatedState = { status: 'observed' | 'withdrawn'; at: string };
export type FavoriteReviewAnchor = { price?: DatedPrice; state: DatedState };
export type FavoriteChange = { kind: 'drop'; at: string; before: number; after: number } | { kind: 'withdrawn'; at: string };

function validStamp(value: unknown): value is string {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}T.*(?:Z|[+-]\d{2}:\d{2})$/i.test(value)) return false;
  const day = value.slice(0, 10), calendar = Date.parse(day + 'T00:00:00Z'), stamp = Date.parse(value);
  return Number.isFinite(stamp) && stamp <= Date.now() && Number.isFinite(calendar)
    && new Date(calendar).toISOString().slice(0, 10) === day;
}

function validPrice(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 1 && value <= 100_000_000_000;
}

export function validReviewAnchor(value?: FavoriteReviewAnchor): FavoriteReviewAnchor | undefined {
  if (!value || !(value.state?.status === 'observed' || value.state?.status === 'withdrawn') || !validStamp(value.state.at)) return;
  const price = value.price;
  const priced = price && validPrice(price.amount) && validStamp(price.at) && Date.parse(price.at) <= Date.parse(value.state.at);
  return !price || priced ? value : { state: value.state };
}

export function favoriteEvidence(item?: SavedOfferObservation, saved?: FavoriteReviewAnchor): FavoriteReviewAnchor | undefined {
  if (!item || (item.status !== 'observed' && item.status !== 'withdrawn')) return;
  const price = validPrice(item.latest_price) && validStamp(item.price_observed_at)
    ? { amount: item.latest_price, at: item.price_observed_at } : undefined;
  // Old API can prove an observation from the price's own date, never a withdrawal from a recheck date alone.
  const at = item.status_observed_at ?? (item.status === 'observed' ? price?.at : undefined);
  if (!validStamp(at) || (price && Date.parse(price.at) > Date.parse(at))) return;
  const prior = validReviewAnchor(saved);
  if (prior) {
    const delta = Date.parse(at) - Date.parse(prior.state.at);
    if (delta < 0 || delta === 0 && item.status !== prior.state.status) return;
  }
  return { state: { status: item.status, at }, price };
}

export function mergeReviewAnchor(value: FavoriteReviewAnchor | undefined, incoming: FavoriteReviewAnchor) {
  const prior = validReviewAnchor(value);
  if (!prior) return incoming;
  const t = Date.parse(incoming.state.at), p = Date.parse(prior.state.at);
  if (t < p || t === p && incoming.state.status !== prior.state.status) return prior;
  const state = t === p ? prior.state : incoming.state;
  const price = incoming.price && (!prior.price || Date.parse(incoming.price.at) > Date.parse(prior.price.at)) ? incoming.price : prior.price;
  return state === prior.state && price === prior.price ? prior : { state, price };
}

export function compareFavoriteReview(saved: FavoriteReviewAnchor | undefined, item: SavedOfferObservation | undefined):
  { anchor?: FavoriteReviewAnchor; change?: FavoriteChange; initial?: boolean } {
  const prior = validReviewAnchor(saved), incoming = favoriteEvidence(item, prior);
  if (!incoming) return {};
  const anchor = mergeReviewAnchor(prior, incoming);
  if (prior === anchor) return {};
  if (prior?.state.status === 'observed' && anchor.state.status === 'withdrawn') {
    return { anchor, change: { kind: 'withdrawn', at: anchor.state.at } };
  }
  if (prior?.state.status === 'observed' && anchor.state.status === 'observed' && prior.price && anchor.price
      && anchor.price !== prior.price && Math.round(anchor.price.amount) < Math.round(prior.price.amount)) {
    return { anchor, change: { kind: 'drop', at: anchor.price.at, before: prior.price.amount, after: anchor.price.amount } };
  }
  return { anchor, initial: !prior };
}
