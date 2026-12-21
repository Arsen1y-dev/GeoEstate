export const CITY_NAMES = Object.freeze({ moscow: 'Москва', spb: 'Санкт-Петербург', saratov: 'Саратов', engels: 'Энгельс' });
export const CITY_IDS = new Set(Object.keys(CITY_NAMES));
export const ENGELS_CENTER = [51.495, 46.13];

export function cityId(value) {
  return typeof value === 'string' && CITY_IDS.has(value) ? value : undefined;
}

export function cityMarketAvailable(city, info) {
  return city !== 'engels' || info?.cities?.engels?.market_supported === true;
}

// A published archive is not permission to request individual market cards.
export function cityLiveMarketAvailable(city, info) {
  return city !== 'engels' || cityMarketAvailable(city, info) && info.cities.engels.live_market_supported === true;
}

export function cityArchiveAvailable(city, info) {
  const entry = info?.cities?.engels;
  return city === 'engels' && entry?.market_supported === true &&
    (entry.archival_market_supported === true || entry.market_observation_scope === 'historical_only');
}

export function cityMapAvailable(city, info) {
  return city !== 'engels' || cityLiveMarketAvailable(city, info) && info.cities.engels.map_supported === true;
}

export function cityForecastAvailable(city, info) {
  if (city !== 'engels') return true;
  const entry = info?.cities?.engels;
  return cityLiveMarketAvailable(city, info) && entry.forecast_supported === true && entry.trained_city === 'engels';
}

export function hasMetro(city) {
  return city === 'moscow' || city === 'spb';
}

const localityToken = value => value.normalize('NFKC').toLocaleLowerCase('ru-RU').replace(/ё/g, 'е')
  .replace(/[‐‑‒–—−]/g, '-').replace(/\s+/g, ' ').trim();

const marketNames = new Map(Object.entries(CITY_NAMES).map(([city, name]) => [localityToken(name), city]));
marketNames.set('санкт петербург', 'spb');
const regionalCityNames = new Set(['балаково', 'балашов', 'вольск', 'маркс']);
const regionalSettlements = new Set(['степное', 'пробуждение']);
const marketLabels = [...marketNames.keys()];
const regionalLabels = [...marketLabels, ...regionalCityNames];
const streetStart = /^(?:улица(?: |$)|ул(?:\.| |$)|проспект(?: |$)|пр-кт(?: |$)|переулок(?: |$)|проезд(?: |$)|шоссе(?: |$)|набережная(?: |$))/u;
const cityPrefix = /^(?:город +|г(?:\. *| +))/u;
const settlementPrefix = /^(?:(?:рабочий +)?поселок +|пос(?:\. *| +)|пгт(?:\. *| +))/u;

function localityMentions(label, regional) {
  const known = regional ? regionalLabels : marketLabels;
  const localities = new Set();
  // A newline or semicolon may separate localities; a slash is a house part.
  for (const component of label.split(/[,;\r\n]+/u)) {
    const normalized = localityToken(component);
    if (regional && settlementPrefix.test(normalized)) {
      const locality = normalized.replace(settlementPrefix, '');
      if (regionalSettlements.has(locality)) localities.add(locality);
      continue;
    }
    const named = normalized.replace(cityPrefix, '');
    for (const name of known) {
      if (named === name || named.startsWith(name + ' ') && streetStart.test(named.slice(name.length + 1))) {
        localities.add(marketNames.get(name) ?? name);
        break;
      }
    }
  }
  return localities;
}

// Address labels can prove a contradiction, not a missing city or a boundary.
export function cityAddressVerdict(city, label) {
  if (!cityId(city) || typeof label !== 'string') return 'unknown';
  const present = localityMentions(label, city === 'saratov' || city === 'engels');
  if (present.size > 1) return 'conflict';
  if (!present.size) return 'unknown';
  return present.has(city) ? 'match' : 'foreign';
}

export function isEngelsAddress(label) {
  return cityAddressVerdict('engels', label) === 'match';
}

export function addressMatchesMarket(city, label) {
  const verdict = cityAddressVerdict(city, label);
  return verdict === 'match' || verdict === 'unknown';
}
