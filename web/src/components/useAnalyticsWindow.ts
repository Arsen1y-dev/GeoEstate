import { useEffect, useState } from 'react';
import { fetchMarketAnalytics } from '../api';
import { CITY_IDS } from '../utils/cities.mjs';
import type { MarketAnalyticsResult } from '../types';

export type AnalyticsScope = 'live' | 'historical_only';
type Options = { city: string; period: number; enabled: boolean; scope?: AnalyticsScope };

// Standard cities share one dated payload. Engels must never inherit any
// neighbouring series, even if a stale server response includes one.
export function useAnalyticsWindow({ city, period, enabled, scope }: Options) {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ key: string; data?: MarketAnalyticsResult }>();
  const key = `${city}:${period}:${scope ?? 'market'}:${attempt}`;
  const current = result?.key === key ? result : undefined;
  useEffect(() => {
    if (!enabled || current) return;
    const controller = new AbortController();
    const timeout = window.setTimeout(() => {
      controller.abort();
      setResult({key});
    }, 45000);
    void fetchMarketAnalytics(city, period, controller.signal, scope).then(data => {
      if (controller.signal.aborted) return;
      if (data.period !== period || (city !== 'engels' && data.observation_scope === 'historical_only')) {
        setResult({key}); return;
      }
      const cities = [...new Map(data.cities
        .filter(row => CITY_IDS.has(row.city) && (city === 'engels' ? row.city === city : row.city !== 'engels'))
        .map(row => [row.city, row])).values()];
      if (city === 'engels' && data.cities.length > 0 && cities.length !== 1) {
        setResult({key}); return;
      }
      setResult({key, data:{...data, cities, selected:data.selected?.city === city ? data.selected : null}});
    }).catch(() => {
      if (!controller.signal.aborted) setResult({key});
    }).finally(() => window.clearTimeout(timeout));
    return () => { controller.abort(); window.clearTimeout(timeout); };
  },[enabled, current, key, city, period, scope]);
  return { data: current?.data, failed: !!current && !current.data, retry: () => setAttempt(n => n+1) };
}
