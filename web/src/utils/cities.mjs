export const CITY_NAMES = Object.freeze({ moscow: 'Москва', spb: 'Санкт-Петербург', saratov: 'Саратов', engels: 'Энгельс' });
export const CITY_IDS = new Set(Object.keys(CITY_NAMES));
export const ENGELS_CENTER = [51.495, 46.13];

export function cityId(value) {
  return typeof value === 'string' && CITY_IDS.has(value) ? value : undefined;
}

export function cityMarketAvailable(city, info) {
  return city !== 'engels' || info?.cities?.engels?.market_supported === true;
}

export function cityArchiveOnly(city, info) {
  return city === 'engels' && info?.cities?.engels?.market_observation_scope === 'historical_only';
}

export function cityMapAvailable(city, info) {
  return city !== 'engels' || cityMarketAvailable(city, info) && !cityArchiveOnly(city, info) && info.cities.engels.map_supported === true;
}

export function cityForecastAvailable(city, info) {
  if (city !== 'engels') return true;
  const entry = info?.cities?.engels;
  return !cityArchiveOnly(city, info) && entry?.market_supported === true && entry.forecast_supported === true && entry.trained_city === 'engels';
}

export function hasMetro(city) {
  return city === 'moscow' || city === 'spb';
}

export function isEngelsAddress(label) {
  return label.split(',').some(part => /^(?:город\s+|г\.?\s*)?энгельс(?:$|\s+(?:ул(?:ица)?\.?|проспект|переулок))/iu.test(part.trim()));
}

export function addressMatchesMarket(city, label) {
  if (city === 'saratov') return !isEngelsAddress(label);
  if (city === 'engels') return !label.split(',').some(part => /^(?:город\s+|г\.?\s*)?саратов$/iu.test(part.trim()));
  return true;
}
