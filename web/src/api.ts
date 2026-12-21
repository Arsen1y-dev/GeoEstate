import {
  ApartmentInput,
  PredictionResult,
  ExplanationResult,
  AnomaliesResult,
  ActualityCheckResult,
  PriceHistoryResponse,
  H3LayerResult,
  H3SliceType,
  ModelInfo,
  CityModelSummary,
} from './types';

const BASE_PREFIX = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/$/, '');
const API_BASE = `${BASE_PREFIX}/api/v1`;

async function request(url: string, init?: RequestInit, timeout = 15000): Promise<Response> {
  const controller = new AbortController();
  const external=init?.signal;
  const abort=()=>controller.abort();
  if(external?.aborted) abort(); else external?.addEventListener("abort",abort,{once:true});
  const timer = setTimeout(abort, timeout);
  try {
    return await fetch(url, { ...init, signal: controller.signal });
  } finally {
    clearTimeout(timer);
    external?.removeEventListener("abort",abort);
  }
}

export async function checkHealth(): Promise<{ status: string; model_loaded: boolean; explainer_loaded?: boolean }> {
  const res = await request(`${BASE_PREFIX}/health`, undefined, 5000);
  if (!res.ok) throw new Error(`Health check failed: ${res.statusText}`);
  return res.json();
}

export async function fetchModelInfo(city?: string): Promise<ModelInfo> {
  const query = city ? `?city=${encodeURIComponent(city)}` : '';
  const res = await request(`${API_BASE}/model-info${query}`);
  if (!res.ok) throw new Error(`Failed to fetch model info: ${res.statusText}`);
  return res.json();
}

export async function fetchEngelsCapabilities(): Promise<CityModelSummary> {
  const res = await request(`${API_BASE}/model-info?city=engels`);
  if (!res.ok) throw new Error('Engels capabilities unavailable');
  const data = await res.json();
  if (!data || data.city !== 'engels') throw new Error('Invalid Engels capabilities');
  return data;
}

export async function predictPrice(input: ApartmentInput, signal?: AbortSignal): Promise<PredictionResult> {
  const res = await request(`${API_BASE}/predict`, {
    signal,
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  });
  if (!res.ok) {
    const errorData = await res.json().catch(() => ({}));
    throw new Error(errorData.detail || `Prediction error: ${res.statusText}`);
  }
  const data = await res.json() as PredictionResult;
  if (!data || !finiteValue(data.predicted_price) || data.predicted_price <= 0
    || !finiteValue(data.predicted_price_per_m2) || data.predicted_price_per_m2 <= 0
    || !data.confidence_interval || !finiteValue(data.confidence_interval.lower_bound)
    || !finiteValue(data.confidence_interval.upper_bound) || data.confidence_interval.lower_bound < 0
    || data.confidence_interval.upper_bound < data.confidence_interval.lower_bound
    || data.spatial_metrics != null && ![data.spatial_metrics.dist_center_km, data.spatial_metrics.dist_metro_m, data.spatial_metrics.urban_quality_index].every(finiteValue)) {
    throw new Error('Invalid prediction response');
  }
  return data;
}

export async function explainPrice(input: ApartmentInput, signal?: AbortSignal): Promise<ExplanationResult> {
  const res = await request(`${API_BASE}/explain`, {
    signal,
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  });
  if (!res.ok) {
    const errorData = await res.json().catch(() => ({}));
    throw new Error(errorData.detail || `Explainability error: ${res.statusText}`);
  }
  const data = await res.json() as ExplanationResult;
  if (!data || !finiteValue(data.base_value_rub) || !Array.isArray(data.shap_contributions)
    || !data.shap_contributions.every(f => f && typeof f.feature_name === 'string'
      && typeof f.feature_label_ru === 'string' && finiteValue(f.shap_value_rub))) throw new Error('Invalid explanation response');
  return data;
}

export async function fetchAnomalies(
  limit = 100,
  minUndervaluedPct = 15.0,
  city = 'moscow',
  includeClosed = true,
  onlyClosed = false
): Promise<AnomaliesResult> {
  const params = new URLSearchParams({
    limit: String(limit),
    min_undervalued_pct: String(minUndervaluedPct),
    city,
    include_closed: String(includeClosed),
  });
  if (onlyClosed) {
    params.set('only_closed', 'true');
  }
  const res = await request(`${API_BASE}/anomalies?${params.toString()}`);
  if (!res.ok) throw new Error(`Failed to fetch anomalies: ${res.statusText}`);
  const data: AnomaliesResult = await res.json();
  if (!Array.isArray(data.items)) throw new Error('Invalid anomalies response');
  return data;
}

export async function checkListingActuality(
  offerId: string,
  city: string,
  url?: string,
  source?: string
): Promise<ActualityCheckResult> {
  const res = await request(`${API_BASE}/check-actuality`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      offer_id: offerId,
      city,
      ...(url ? { url } : {}),
      ...(source ? { source } : {}),
    }),
  });
  if (!res.ok) {
    const errorData = await res.json().catch(() => ({}));
    throw new Error(errorData.detail || `Actuality check failed: ${res.statusText}`);
  }
  return res.json();
}

export async function fetchPriceHistory(offerId: string, city: string): Promise<PriceHistoryResponse> {
  const res = await request(
    `${API_BASE}/price-history/${encodeURIComponent(offerId)}?city=${encodeURIComponent(city)}`
  );
  if (!res.ok) throw new Error(`Failed to fetch price history: ${res.statusText}`);
  return res.json();
}

export async function fetchH3Layers(
  resolution = 8,
  minListings = 1,
  city = 'moscow',
  slice: H3SliceType = 'all'
): Promise<H3LayerResult> {
  const res = await request(
    `${API_BASE}/h3-layers?resolution=${resolution}&min_listings=${minListings}&city=${encodeURIComponent(city)}&slice=${encodeURIComponent(slice)}`
  );
  if (!res.ok) throw new Error(`Failed to fetch H3 layers: ${res.statusText}`);
  const data: H3LayerResult = await res.json();
  if (!Array.isArray(data.features)) throw new Error('Invalid H3 response');
  return data;
}

async function getCatalog<T>(endpoint: string, params: URLSearchParams, signal?: AbortSignal): Promise<T> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) abort();
  else signal?.addEventListener('abort', abort, { once: true });
  const timer = setTimeout(abort, 20_000);
  try {
    const response = await fetch(`${API_BASE}/valuation-catalog/${endpoint}?${params}`, { signal: controller.signal });
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      throw new Error(typeof body?.detail === 'string' ? body.detail : 'Локальная выгрузка недоступна.');
    }
    return await response.json() as T;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', abort);
  }
}

export function fetchBuilding(city: string, address: string, signal?: AbortSignal) {
  return getCatalog<import('./types').HouseFields>('building', new URLSearchParams({ city, address }), signal);
}

export function fetchListingSnapshot(city: string, url: string, signal?: AbortSignal) {
  return getCatalog<import('./types').ListingSnapshot>('listing', new URLSearchParams({ city, url }), signal);
}

export function fetchEngelsObservations(limit: number, offset: number, signal: AbortSignal, address?: string) {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (address) params.set('address', address);
  return getCatalog<{ items: import('./types').ListingSnapshot[]; total: number }>('engels-observations', params, signal);
}

export function fetchNearby(input: ApartmentInput, listing?: import('./types').ListingReference, signal?: AbortSignal) {
  const query = new URLSearchParams({ city: input.city ?? 'moscow', latitude: String(input.latitude), longitude: String(input.longitude),
    area: String(input.area_total), rooms: String(input.rooms) });
  if (listing?.offerId) query.set('exclude_id', listing.offerId);
  if (listing?.source) query.set('exclude_source', listing.source);
  return getCatalog<{ radius_km: number; items: import('./types').ListingSnapshot[] }>('nearby', query, signal);
}

function marketParams(query: import('./types').MarketMapQuery) {
  return new URLSearchParams(Object.entries(query).filter(([, value]) => value !== undefined).map(([key, value]) => [key, String(value)]));
}

async function getMarket<T>(path: string, query: URLSearchParams, signal: AbortSignal): Promise<T> {
  const response = await fetch(`${API_BASE}/market-map/${path}?${query}`, { signal });
  if (!response.ok) throw new Error('Market data unavailable');
  return response.json();
}

export async function fetchMarketLayers(query: import('./types').MarketMapQuery, minListings: number, period: number, signal: AbortSignal) {
  const params = marketParams(query);
  params.set('min_listings', String(minListings));
  params.set('period', String(period));
  const data = await getMarket<import('./types').MarketMapResult>('layers', params, signal);
  if (!Array.isArray(data?.features) || !Number.isFinite(data?.listings_count)
      || !data.features.every(row => row?.type === 'Feature' && typeof row.properties?.h3_index === 'string'
        && Number.isFinite(row.properties?.centroid_lat) && Number.isFinite(row.properties?.centroid_lon)
        && row.geometry?.type === 'Polygon' && Array.isArray(row.geometry.coordinates) && row.geometry.coordinates.length > 0
        && row.geometry.coordinates.every(ring => Array.isArray(ring) && ring.length >= 4
          && ring.every(point => Array.isArray(point) && Number.isFinite(point[0]) && Number.isFinite(point[1]))))) throw new Error('Invalid map data');
  return data;
}

export async function fetchMarketArea(query: import('./types').MarketMapQuery, cell: string, offset: number, signal: AbortSignal) {
  const params = marketParams(query);
  params.set('limit', '12');
  params.set('offset', String(offset));
  const data = await getMarket<import('./types').MarketAreaResult>(`areas/${encodeURIComponent(cell)}`, params, signal);
  if (!Array.isArray(data?.items) || !Number.isFinite(data?.total) || data.total < 0 || data.items.some(row =>
    !row || typeof row.offer_id !== 'string' || typeof row.source !== 'string' || typeof row.address !== 'string'
      || !Number.isFinite(row.price) || (row.price ?? 0) <= 0 || !Number.isFinite(row.area_total) || (row.area_total ?? 0) <= 0
      || typeof row.url !== 'string' || !/^https:\/\/(?:[\w-]+\.)*(?:avito\.ru|cian\.ru|realty\.yandex\.ru)\//i.test(row.url))) {
    throw new Error('Invalid area data');
  }
  return data;
}

export async function fetchOfferRadar(city: string, cutoff: number, signal: AbortSignal, includeVersioned=false, includeArchive=true) {
  const query = new URLSearchParams({ city, min_undervalued_pct: String(cutoff), ...(includeVersioned ? {include_versioned:"true"} : {}), include_archive:String(includeArchive) });
  const response = await fetch(`${API_BASE}/offer-radar?${query}`, { signal });
  if (!response.ok) throw new Error('Offer radar unavailable');
  const data: import('./types').OfferRadarResult = await response.json();
  if (!Array.isArray(data?.items)) throw new Error('Invalid offers response');
  return data;
}

export async function fetchRadarHistory(city: string, source: string, offerId: string, signal: AbortSignal) {
  const target = `${encodeURIComponent(source)}/${encodeURIComponent(offerId)}`;
  const response = await fetch(`${API_BASE}/offer-radar/${target}?${new URLSearchParams({ city })}`, { signal });
  if (!response.ok) throw new Error('Verified history unavailable');
  const data = await response.json() as { city: string; source: string; offer_id: string; history: import('./types').RadarObservation[] };
  if (data?.city !== city || data?.offer_id !== offerId || data?.source !== source || !Array.isArray(data?.history)) throw new Error('Invalid history response');
  return data.history;
}

const finiteValue = (value: unknown) => typeof value === 'number' && Number.isFinite(value);
const countValue = (value: unknown) => Number.isInteger(value) && Number(value) >= 0;
const nullableMetric = (value: unknown) => value == null || finiteValue(value);
const dateValue = (value: unknown) => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value) && Number.isFinite(Date.parse(`${value}T00:00:00Z`));

export async function fetchMarketAnalytics(city: string, period: number, signal: AbortSignal, scope?: 'live' | 'historical_only') {
  const query = new URLSearchParams({ city, period: String(period) });
  if (city === 'engels' && scope === 'live') query.set('observation_scope', scope);
  const response = await fetch(`${API_BASE}/market-analytics?${query}`, { signal });
  if (!response.ok) throw new Error('Analytical sample unavailable');
  const data = await response.json() as import('./types').MarketAnalyticsResult;
  const historicalOnly = data?.observation_scope === 'historical_only';
  if (scope && data?.observation_scope !== scope) throw new Error('Unexpected observation scope');
  if (!Array.isArray(data?.cities) || (historicalOnly && (city !== 'engels' || data.availability_evaluated !== false)) || (data.start != null && !dateValue(data.start)) || (data.end != null && !dateValue(data.end))
    || data.cities.some(row => !row || typeof row.city !== 'string' || typeof row.available !== 'boolean'
      || !Array.isArray(row.series) || !row.series.every(point => point && dateValue(point.day) && countValue(point.count)
        && nullableMetric(point.median_ppm2) && (point.appeared == null || countValue(point.appeared)) && (point.withdrawn == null || countValue(point.withdrawn)))
      || !countValue(row.unique_offers) || !countValue(row.price_observations)
      || (historicalOnly
        ? row.city !== city || [row.latest_offer_count,row.appeared,row.withdrawn,row.paired_count,row.decreased_count,row.decrease_pct,row.median_decrease_pct].some(value => value != null)
        : !countValue(row.paired_count) || !countValue(row.decreased_count))
      || !nullableMetric(row.median_ppm2) || !nullableMetric(row.decrease_pct) || !nullableMetric(row.median_decrease_pct))) throw new Error('Invalid analytical data');
  if (data.selected != null && (typeof data.selected.city !== 'string' || !countValue(data.selected.distribution_count)
      || !Array.isArray(data.selected.distribution) || !data.selected.distribution.every(bin => bin && finiteValue(bin.from)
        && (bin.to === null || finiteValue(bin.to)) && countValue(bin.count))
      || !Array.isArray(data.selected.zones) || !data.selected.zones.every(zone => zone && typeof zone.h3_index === 'string'
        && zone.h3_index.length > 0 && finiteValue(zone.latitude) && finiteValue(zone.longitude)
        && Math.abs(zone.latitude) <= 90 && Math.abs(zone.longitude) <= 180 && countValue(zone.count)
        && nullableMetric(zone.median_ppm2) && (zone.last_day == null || dateValue(zone.last_day))))) throw new Error('Invalid geographical data');
  return data;
}

export async function fetchResearchEvidence(signal: AbortSignal) {
  const response = await fetch(`${API_BASE}/research-evidence`, { signal });
  if (!response.ok) throw new Error('Saved reports unavailable');
  const data = await response.json() as { cities: import('./types').ResearchCityEvidence[] };
  if (!Array.isArray(data?.cities) || data.cities.some(row => !row || typeof row.city !== 'string' || typeof row.available !== 'boolean'
    || row.validation != null && typeof row.validation !== 'string' || row.n_samples != null && !countValue(row.n_samples)
    || !Array.isArray(row.methods) || !row.methods.every(method => method && typeof method.key === 'string'
      && [method.mae, method.rmse, method.mape, method.r2].every(nullableMetric)))) throw new Error('Invalid report format');
  return data.cities;
}

export async function fetchSavedOfferObservations(city: string, offers: string[], signal: AbortSignal) {
  const query = new URLSearchParams({ city });
  for (const offer of offers) query.append('offers', offer);
  const response = await fetch(`${API_BASE}/offer-radar/observations?${query}`, { signal });
  if (!response.ok) throw new Error('Saved price observations unavailable');
  const data = await response.json() as { city: string; items: import('./types').SavedOfferObservation[] };
  if (data?.city !== city || !Array.isArray(data?.items) || data.items.some(row => !row || typeof row.source !== 'string' || typeof row.offer_id !== 'string' || !nullableMetric(row.latest_price))) throw new Error('Invalid observed prices');
  return data.items;
}
