import type { AnomalyItem, ListingReference, RadarEstimate } from '../types';

export function requiresListingReview(item: Pick<AnomalyItem, 'actual_price' | 'predicted_price'>): boolean {
  // Safety flag, not proof of an invalid listing or a fair-price threshold.
  return item.actual_price > 0 && item.predicted_price > 0 && item.actual_price <= item.predicted_price / 2;
}

export function matchedRadarEstimate(snapshot: RadarEstimate | undefined, reference: ListingReference | undefined, city: string) {
  if (!snapshot || !reference || !city || !reference.offerId || !reference.source ||
      snapshot.city !== city || snapshot.source !== reference.source || snapshot.offerId !== reference.offerId ||
      !Number.isFinite(snapshot.predictedPrice) || snapshot.predictedPrice <= 0 ||
      !Number.isFinite(snapshot.askingPrice) || snapshot.askingPrice <= 0) return undefined;
  return snapshot;
}

export function priceWarning(price?: number, prediction?: number, saved?: RadarEstimate) {
  if (!price || !Number.isFinite(price)) return;
  if (prediction && requiresListingReview({ actual_price: price, predicted_price: prediction })) return 'current';
  // A different model result doesn't resolve the original anomaly. Editing the seller's price does invalidate the old flag.
  if (saved && price === saved.askingPrice && (requiresListingReview({ actual_price: price, predicted_price: saved.predictedPrice }) || (saved.historicalPrice != null && requiresListingReview({ actual_price: price, predicted_price: saved.historicalPrice })))) return 'saved';
}

export function hasUsableListingNumbers(item: Pick<AnomalyItem, 'actual_price' | 'predicted_price' | 'area_total' | 'undervalued_pct'> & {rooms:number|null}): boolean {
  return [item.actual_price, item.predicted_price, item.area_total].every(value => Number.isFinite(value) && value > 0) &&
    (item.rooms === null || Number.isInteger(item.rooms) && item.rooms >= 0 && item.rooms <= 10) && Number.isFinite(item.undervalued_pct);
}
