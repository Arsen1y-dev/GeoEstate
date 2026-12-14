export type TabId = 'calculator' | 'map' | 'anomalies' | 'analytics' | 'favorites' | 'about';
export type FilterQuery = Record<string, string>;
export type OfferIdentity = { city: string; source: string; offerId: string };
export type OfferTrail = { offer: OfferIdentity; origin: 'anomalies' | 'favorites'; page?: number; scroll?: number; filters?: FilterQuery; radarBudgetIntent?: string };
export type NavigationDetails = { radar?: OfferTrail; favorites?: OfferTrail; map?: OfferTrail; assessment?: OfferTrail; mapIntent?: string; radarBudgetIntent?: string };
export type DashboardRoute = { tab: TabId; city: string; filters: FilterQuery; details: NavigationDetails };

const sections: Record<TabId, string> = { calculator: 'assessment', map: 'map', anomalies: 'radar', analytics: 'analytics', favorites: 'favorites', about: 'about' };
const tabs = Object.keys(sections) as TabId[];
const cities = new Set(['moscow', 'spb', 'saratov']);
const sources = new Set(['yandex', 'avito', 'cian']);
const allowed: Partial<Record<TabId, Record<string, readonly string[]>>> = {
  anomalies: { discount: ['10','15','20','25','30','40','50'], rooms: ['all','0','1','2','3','4'], sort: ['discount','profit','price','drop'], archive: ['1'], drop: ['1'] },
  map: { geography: ['districts'], layer: ['price','density','change','urban_quality','liquidity'], period: ['7','14','30','60'],
    scale: ['8','9'], status: ['all','active','closed'], min: ['1','3','5','10'], rooms: ['0','1','2','3','4','5','6','7','8','9','10'] },
  analytics: { period: ['7','14','30','60','90'] },
};

export function cityId(value: unknown): string | undefined {
  return typeof value === 'string' && cities.has(value) ? value : undefined;
}

export function validFilters(tab: TabId, params: URLSearchParams | FilterQuery): FilterQuery {
  const values: FilterQuery = {};
  for (const [key, choices] of Object.entries(allowed[tab] ?? {})) {
    const value = params instanceof URLSearchParams ? params.get(key) : params[key];
    if (typeof value === 'string' && choices.includes(value)) values[key] = value;
  }
  return values;
}

function radarBudgetToken(value: unknown): string | undefined {
  return typeof value === 'string' && /^\d{1,20}-\d{1,9}$/.test(value) ? value : undefined;
}

function readTrail(value: unknown, city?: string): OfferTrail | undefined {
  if (!value || typeof value !== 'object') return;
  const row = value as OfferTrail;
  if ((row.origin !== 'anomalies' && row.origin !== 'favorites') || !cityId(row.offer?.city) || (city && row.offer.city !== city) ||
      typeof row.offer.offerId !== 'string' || !/^[\w-]{1,64}$/.test(row.offer.offerId) || !sources.has(row.offer.source)) return;
  const radarBudgetIntent = row.origin === 'anomalies' ? radarBudgetToken(row.radarBudgetIntent) : undefined;
  return { offer: { city: row.offer.city, source: row.offer.source, offerId: row.offer.offerId }, origin: row.origin,
    ...(row.origin === 'anomalies' ? { filters: validFilters('anomalies', row.filters && typeof row.filters === 'object' ? row.filters : {}) } : {}),
    ...(radarBudgetIntent ? { radarBudgetIntent } : {}),
    ...(Number.isInteger(row.page) && row.page! >= 1 ? { page: row.page } : {}),
    ...(typeof row.scroll === 'number' && Number.isFinite(row.scroll) && row.scroll >= 0 ? { scroll: row.scroll } : {}) };
}

export function readDashboardRoute(search: string, value: unknown): DashboardRoute {
  const params = new URLSearchParams(search);
  const section = params.get('section') ?? params.get('tab');
  const tab = tabs.find(key => sections[key] === section || key === section) ?? 'calculator';
  const city = cityId(params.get('city')) ?? 'moscow';
  const history = (value as { geoestate?: NavigationDetails } | null)?.geoestate;
  const details = tab === 'anomalies' ? { radar: readTrail(history?.radar, city), radarBudgetIntent: radarBudgetToken(history?.radarBudgetIntent) }
    : tab === 'favorites' ? { favorites: readTrail(history?.favorites) }
    : tab === 'map' ? { map: readTrail(history?.map, city),
      mapIntent: typeof history?.mapIntent === 'string' && /^\d{1,20}$/.test(history.mapIntent) ? history.mapIntent : undefined }
    : tab === 'calculator' && history?.assessment ? { assessment: readTrail(history.assessment, city) } : {};
  return { tab, city, filters: validFilters(tab, params), details };
}

export function routeSearch(route: DashboardRoute) {
  return '?' + new URLSearchParams({ section: sections[route.tab], city: route.city, ...validFilters(route.tab, route.filters) });
}

export function offerIdentity(item: { city?: string; source?: string; offer_id: string }, fallback: string): OfferIdentity | undefined {
  const city = cityId(item.city || fallback);
  if (!city || !item.source || !sources.has(item.source) || !/^[\w-]{1,64}$/.test(item.offer_id)) return;
  return { city, source: item.source, offerId: item.offer_id };
}

export function isSameOffer(item: { city?: string; source?: string; offer_id: string }, target: OfferIdentity, city: string) {
  return target.city === city && (item.city || city) === city && target.source === item.source && target.offerId === item.offer_id;
}
