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
} from './types';

const BASE_PREFIX = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/$/, '');
const API_BASE = `${BASE_PREFIX}/api/v1`;

export async function checkHealth(): Promise<{ status: string; model_loaded: boolean; explainer_loaded?: boolean }> {
  const res = await fetch(`${BASE_PREFIX}/health`);
  if (!res.ok) throw new Error(`Health check failed: ${res.statusText}`);
  return res.json();
}

export async function fetchModelInfo(city?: string): Promise<ModelInfo> {
  const query = city ? `?city=${encodeURIComponent(city)}` : '';
  const res = await fetch(`${API_BASE}/model-info${query}`);
  if (!res.ok) throw new Error(`Failed to fetch model info: ${res.statusText}`);
  return res.json();
}

export async function predictPrice(input: ApartmentInput): Promise<PredictionResult> {
  const res = await fetch(`${API_BASE}/predict`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  });
  if (!res.ok) {
    const errorData = await res.json().catch(() => ({}));
    throw new Error(errorData.detail || `Prediction error: ${res.statusText}`);
  }
  return res.json();
}

export async function explainPrice(input: ApartmentInput): Promise<ExplanationResult> {
  const res = await fetch(`${API_BASE}/explain`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  });
  if (!res.ok) {
    const errorData = await res.json().catch(() => ({}));
    throw new Error(errorData.detail || `Explainability error: ${res.statusText}`);
  }
  return res.json();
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
  const res = await fetch(`${API_BASE}/anomalies?${params.toString()}`);
  if (!res.ok) throw new Error(`Failed to fetch anomalies: ${res.statusText}`);
  return res.json();
}

export async function checkListingActuality(
  offerId: string,
  city: string,
  url?: string,
  source?: string
): Promise<ActualityCheckResult> {
  const res = await fetch(`${API_BASE}/check-actuality`, {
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
  const res = await fetch(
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
  const res = await fetch(
    `${API_BASE}/h3-layers?resolution=${resolution}&min_listings=${minListings}&city=${encodeURIComponent(city)}&slice=${encodeURIComponent(slice)}`
  );
  if (!res.ok) throw new Error(`Failed to fetch H3 layers: ${res.statusText}`);
  return res.json();
}
