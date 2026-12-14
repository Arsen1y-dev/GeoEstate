import type { MarketAnalyticsResult } from '../types';

export const MARKET_PERIODS = [7, 14, 30, 60, 90] as const;
export type MarketPeriod = typeof MARKET_PERIODS[number];
export type EngelsArchive = Readonly<Record<MarketPeriod, MarketAnalyticsResult>>;

const DAY_MS = 86_400_000;
export const ENGELS_PUBLIC_MIN_SAMPLE = 10;
const MAX_ARCHIVE_BYTES = 256 * 1024;
const WINDOW_KEYS = ['period', 'start', 'end', 'cities', 'selected', 'observation_scope', 'availability_evaluated'];
const LIVE_KEYS = ['latest_offer_count', 'appeared', 'withdrawn', 'paired_count', 'decreased_count', 'decrease_pct', 'median_decrease_pct'];
const SUMMARY_KEYS = ['observation_scope', 'availability_evaluated', 'city', 'available', 'first_day', 'last_day', 'observed_days', 'unique_offers', 'price_observations', 'median_ppm2', 'series', ...LIVE_KEYS];
const DAY_KEYS = ['day', 'covered', 'count', 'median_ppm2', 'appeared', 'withdrawn'];
const DISTRIBUTION_KEYS = ['observation_scope', 'availability_evaluated', 'city', 'distribution_count', 'distribution', 'zones'];

function only(value: unknown, keys: readonly string[]): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value) &&
    Object.keys(value).every(key => keys.includes(key));
}
const count = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
const price = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value > 0;
const publicMedian = (value: unknown, n: number) => value === null || (n >= ENGELS_PUBLIC_MIN_SAMPLE && price(value));
function date(value: unknown): number {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return NaN;
  const stamp = Date.parse(`${value}T00:00:00Z`);
  return Number.isFinite(stamp) && new Date(stamp).toISOString().slice(0, 10) === value ? stamp : NaN;
}
const isArchive = (value: Record<string, unknown>) => value.observation_scope === 'historical_only' && value.availability_evaluated === false;
const consistentScope = (value: Record<string, unknown>) => !('observation_scope' in value || 'availability_evaluated' in value) || isArchive(value);

function isDistribution(value: unknown, unique: number) {
  if (value === null) return true;
  if (!only(value, DISTRIBUTION_KEYS) || !consistentScope(value) || value.city !== 'engels' || !count(value.distribution_count) ||
      value.distribution_count > unique || !Array.isArray(value.zones) || value.zones.length ||
      !Array.isArray(value.distribution) || value.distribution.length > 32) return false;
  let subtotal = 0;
  let upper: number | null = 0;
  for (const bin of value.distribution) {
    if (!only(bin, ['from', 'to', 'count']) || upper === null || !count(bin.from) || bin.from < upper ||
        !(bin.to === null || (count(bin.to) && bin.to > bin.from)) ||
        !count(bin.count) || (bin.count > 0 && bin.count < ENGELS_PUBLIC_MIN_SAMPLE)) return false;
    upper = bin.to;
    subtotal += bin.count;
  }
  return value.distribution_count === subtotal;
}

function isPeriod(value: unknown, period: MarketPeriod): value is MarketAnalyticsResult {
  if (!only(value, WINDOW_KEYS) || value.period !== period || !isArchive(value) || !Array.isArray(value.cities) || value.cities.length !== 1) return false;
  const start = date(value.start), end = date(value.end);
  if (!Number.isFinite(start) || end - start !== (period - 1) * DAY_MS) return false;
  const city = value.cities[0];
  if (!only(city, SUMMARY_KEYS) || city.city !== 'engels' || typeof city.available !== 'boolean' ||
      !consistentScope(city) ||
      (city.first_day !== null && !Number.isFinite(date(city.first_day))) || (city.last_day !== null && !Number.isFinite(date(city.last_day))) ||
      (city.first_day !== null && city.last_day !== null && date(city.first_day) > date(city.last_day)) ||
      (city.last_day !== null && date(city.last_day) > end) || !count(city.unique_offers) || !count(city.price_observations) ||
      city.unique_offers > city.price_observations || !count(city.observed_days) || city.observed_days > period ||
      !publicMedian(city.median_ppm2, city.unique_offers) || !LIVE_KEYS.every(key => city[key] == null) ||
      !Array.isArray(city.series) || city.series.length !== period) return false;
  let observations = 0;
  let observedDays = 0;
  for (const [index, day] of city.series.entries()) {
    if (!only(day, DAY_KEYS) || date(day.day) !== start + index * DAY_MS || !count(day.count) ||
        typeof day.covered !== 'boolean' || day.covered !== (day.count > 0) || day.count > city.unique_offers ||
        !publicMedian(day.median_ppm2, day.count) || day.appeared != null || day.withdrawn != null) return false;
    observations += day.count;
    if (day.covered) observedDays++;
  }
  return observations === city.price_observations && observedDays === city.observed_days &&
    (observations === 0 || city.available) && isDistribution(value.selected, city.unique_offers);
}

export function parseEngelsArchive(value: unknown): EngelsArchive | undefined {
  if (!only(value, ['schema_version', 'city', 'observation_scope', 'availability_evaluated', 'periods']) ||
      value.schema_version !== 1 || value.city !== 'engels' || !isArchive(value)) return;
  const windows = value.periods;
  if (!only(windows, MARKET_PERIODS.map(String))) return;
  const results: Partial<Record<MarketPeriod, MarketAnalyticsResult>> = {};
  for (const period of MARKET_PERIODS) {
    const data = windows[period];
    if (!isPeriod(data, period) || results[7] && results[7].end !== data.end) return;
    results[period] = data;
  }
  return results[90]?.cities[0].price_observations ? results as EngelsArchive : undefined;
}

const roomTypes = ['0', '1', '2', '3', '4+'] as const;
type RoomGroup = { rooms: typeof roomTypes[number]; count: number; median_ppm2: number };

// This bundled breakdown belongs to one exact historical release. Hide it on
// mixed deployments rather than combining prices, periods or sample sizes.
export function engelsRoomGroups(value: unknown, archive?: EngelsArchive): RoomGroup[] | undefined {
  const summary = archive?.[90].cities[0];
  if (!summary?.available || !summary.first_day || !summary.last_day || summary.unique_offers !== summary.price_observations ||
      !only(value, ['schema_version', 'city', 'observation_scope', 'availability_evaluated', 'period', 'price_observations', 'groups']) ||
      value.schema_version !== 1 || value.city !== 'engels' || !isArchive(value) || value.price_observations !== summary.price_observations ||
      !only(value.period, ['first_day', 'last_day', 'observed_days']) || value.period.first_day !== summary.first_day ||
      value.period.last_day !== summary.last_day || value.period.observed_days !== summary.observed_days ||
      !Array.isArray(value.groups) || value.groups.length !== roomTypes.length) return;
  const groups: RoomGroup[] = [];
  let total = 0;
  for (const [index, rooms] of roomTypes.entries()) {
    const row = value.groups[index];
    if (!only(row, ['rooms', 'count', 'median_ppm2']) || row.rooms !== rooms ||
        !count(row.count) || row.count < ENGELS_PUBLIC_MIN_SAMPLE || !price(row.median_ppm2)) return;
    total += row.count;
    groups.push({ rooms, count: row.count, median_ppm2: row.median_ppm2 });
  }
  return total === summary.price_observations ? groups : undefined;
}

export async function fetchEngelsArchive(signal: AbortSignal): Promise<EngelsArchive | undefined> {
  const url = new URL(`${import.meta.env.BASE_URL}engels-market-archive.json`, window.location.href);
  if (url.origin !== window.location.origin) return;
  const response = await fetch(url, { signal, mode: 'same-origin', credentials: 'omit', cache: 'no-store', redirect: 'error', referrerPolicy: 'no-referrer' });
  if (!response.ok || !/^application\/json(?:$|\s*;)/i.test(response.headers.get('content-type') ?? '') || !response.body ||
      Number(response.headers.get('content-length')) > MAX_ARCHIVE_BYTES) return;
  // Limit the decoded stream too (content-length can be missing or compressed).
  const decoder = new TextDecoder(), reader = response.body.getReader();
  let json = '', bytes = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > MAX_ARCHIVE_BYTES) { await reader.cancel(); return; }
      json += decoder.decode(value, { stream: true });
    }
  } finally { reader.releaseLock(); }
  return parseEngelsArchive(JSON.parse(json + decoder.decode()));
}
