export type PlaceKind = 'address' | 'area' | 'metro';
export type Place = [label: string, latitude: number, longitude: number, kind: PlaceKind];

const streetWords = new Set(['улица', 'ул', 'проспект', 'просп', 'пр', 'переулок', 'пер', 'шоссе', 'ш', 'бульвар', 'бул', 'б', 'набережная', 'наб', 'проезд', 'площадь', 'пл', 'тупик', 'тракт', 'аллея', 'линия']);
const cityPrefixes = /^(?:город\s+|г\.?\s+)?(?:москва|санкт[\s-]+петербург|спб|саратов)(?=[\s,]|$)[\s,]*/;
const houseEnd = /(?:^|[\s,])(?:дом\s+|д\.?\s+)?(\d+[а-яa-z]?(?:\s*\/\s*\d+[а-яa-z]?)?(?:(?:\s*)(?:корпус|корп\.?|строение|стр\.?|к\.?|с\.?)\s*\d+[а-яa-z]?)*?)\s*$/;

function normalize(text: string) {
  return text.toLowerCase().replace(/ё/g, 'е').replace(/[^а-яa-z0-9]+/g, ' ').trim();
}

function streetName(text: string) {
  return normalize(text).split(' ').filter(token => !streetWords.has(token)).join(' ');
}

function houseNumber(text: string) {
  return text.replace(/(?:корпус|корп\.?)/g, 'к').replace(/(?:строение|стр\.?)/g, 'с')
    .replace(/[\s.]+/g, '').replace(/k/g, 'к').replace(/c/g, 'с');
}

function splitAddress(text: string, indexed: boolean) {
  const lower = text.toLowerCase().replace(/ё/g, 'е').trim();
  const number = houseEnd.exec(lower);
  const rawStreet = number ? lower.slice(0, number.index).trim() : lower;
  // In the local index the last named segment is the street, after any city/district.
  const street = indexed ? rawStreet.split(',').filter(part => part.trim()).at(-1) ?? '' : rawStreet.replace(cityPrefixes, '');
  return { street: streetName(street), house: number && houseNumber(number[1]) };
}

const roadAliases: Record<string, string> = { ул: 'улица', просп: 'проспект', пер: 'переулок', наб: 'набережная' };

export function sameListingAddress(left: string, right: string) {
  const clean = (value: string) => {
    const text = value.toLowerCase().replace(cityPrefixes, '').trim();
    const number = houseEnd.exec(text);
    if (!number) return null;
    const street = normalize(text.slice(0, number.index)).split(' ').map(word => roadAliases[word] ?? word).join(' ');
    return street ? `${street}|${houseNumber(number[1])}` : null;
  };
  const expected = clean(left);
  return expected != null && expected === clean(right);
}

export function indexPlaces(places: Place[]) {
  const keys = new Set<string>();
  return places.flatMap(place => {
    const name = normalize(place[0]);
    const key = `${place[3]}:${name}`;
    if (keys.has(key)) return [];
    keys.add(key);
    const search = normalize(`${place[0]} ${place[3] === 'metro' ? 'метро' : place[3] === 'area' ? 'район' : ''}`);
    return [{ place, name, search, ...splitAddress(place[0], true) }];
  });
}

export function findPlaces(index: ReturnType<typeof indexPlaces>, query: string) {
  const term = normalize(query);
  const wanted = splitAddress(query, false);
  const streetQuery = wanted.house && wanted.street;
  if (streetQuery) {
    const house = wanted.house!;
    const matches = index.flatMap(item => {
      if (item.place[3] !== 'address' || !item.house) return [];
      const sameStreet = item.street === wanted.street;
      const matchingStreetPrefix = item.street.split(' ').length === wanted.street.split(' ').length &&
        wanted.street.split(' ').every((word, i) => item.street.split(' ')[i].startsWith(word));
      if (!sameStreet && !matchingStreetPrefix) return [];
      const exactHouse = item.house === house;
      const relatedHouse = /^\d+$/.test(house) && (new RegExp(`^${house}(?:[кс]\\d|[а-яa-z]$)`)).test(item.house);
      if (!exactHouse && !relatedHouse) return [];
      return [{ ...item, rank: (sameStreet ? 4 : 0) + (exactHouse ? 2 : 0) }];
    }).sort((a, b) => b.rank - a.rank || a.place[0].length - b.place[0].length);
    return { options: matches.slice(0, 8).map(item => item.place), missingExact: !matches.some(item => item.rank === 6) };
  }
  const words = term.split(' ');
  const matches = index.filter(({ search }) => words.every(word => search.includes(word)))
    .sort((a, b) => Number(b.name === term) - Number(a.name === term) ||
      Number(b.street.startsWith(term)) - Number(a.street.startsWith(term)) ||
      Number(b.place[3] === 'address') - Number(a.place[3] === 'address'));
  return { options: matches.slice(0, 8).map(({ place }) => place), missingExact: false };
}
