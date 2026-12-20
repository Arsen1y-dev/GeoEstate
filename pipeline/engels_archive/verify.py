"""Private offline address review, no listing/prediction or coordinate inference."""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET


def norm(s):
    return ' '.join(s.strip().lower().replace('ё', 'е').split())


def records(path, tag):
    count = 0
    with Path(path).open('rb') as source:
        e = iter(ET.iterparse(source, events=('start', 'end')))
        _, root = next(e)
        for event, elem in e:
            if event != 'end' or elem.tag.rsplit('}', 1)[-1] != tag:
                continue
            count += 1
            yield elem.attrib
            root.clear()
    if not count:
        raise ValueError(f'No {tag} in the supplied XML')


def active(row, day, *, actual=True):
    try:
        return (row.get('ISACTIVE') == '1' and (not actual or row.get('ISACTUAL') == '1')
                and date.fromisoformat(row['STARTDATE']) <= day < date.fromisoformat(row['ENDDATE']))
    except (ValueError, KeyError):
        return False


STREET = {
    'ул': 'ул', 'улица': 'ул', 'пер': 'пер', 'переулок': 'пер',
    'пр-кт': 'пр-кт', 'проспект': 'пр-кт', 'проезд': 'проезд', 'пр-д': 'проезд',
    'наб': 'наб', 'набережная': 'наб', 'б-р': 'б-р', 'бульвар': 'б-р',
    'пл': 'пл', 'площадь': 'пл', 'туп': 'туп', 'тупик': 'туп', 'ш': 'ш', 'шоссе': 'ш',
}
SUB = {'мкр', 'микрорайон', 'кв-л', 'квартал'}
REGION = {'саратовская область', 'саратовская обл', 'обл саратовская'}
CITY = {'энгельс', 'г энгельс', 'город энгельс', 'энгельс г'}
NUM = r'[0-9]+(?:[/\-][0-9]+)?[а-яa-z]?'
HOUSE = re.compile(rf'(?:(?:дом|д) )?({NUM})(?:(?:[ ,]*)(корпус|корп|к|строение|стр|с) ?({NUM}))?')
REG_ADD = {'корпус': 'корпус', 'корп': 'корпус', 'к': 'корпус',
           'строение': 'строение', 'стр': 'строение', 'с': 'строение'}


def parse_address(value):
    parts = [norm(p.replace('.', ' ')) for p in value.split(',')]
    if parts and parts[0] in REGION: parts.pop(0)
    if not parts or parts[0] not in CITY: return None
    if len(parts) not in (3, 4): return ()
    street = parts[1].split()
    if len(street) < 2: return ()
    interpretations = []
    for side in ('prefix', 'suffix'):
        kind = STREET.get(street[0 if side == 'prefix' else -1])
        if kind:
            label = ' '.join(street[1:] if side == 'prefix' else street[:-1])
            interpretations.append((kind, label))
    if len(set(interpretations)) != 1: return ()
    house = HOUSE.fullmatch(','.join(parts[2:]))
    if house is None: return ()
    number, extension, add_number = house.groups()
    return (*interpretations[0], number, REG_ADD.get(extension), add_number)


def url_identity(r):
    source, oid, url = r.get('source'), str(r.get('offer_id', '')), r.get('url')
    if not oid.isascii() or not oid.isdecimal() or not isinstance(url, str): return None
    try:
        u = urlsplit(url)
        if u.scheme != 'https' or u.netloc.lower() != (u.hostname or ''): return None
    except ValueError:
        return None
    host = u.hostname or ''
    if (source == 'yandex' and host == 'realty.yandex.ru' and
        re.fullmatch(rf'/offer/{oid}/?', u.path) or
        source == 'avito' and host in {'avito.ru', 'www.avito.ru'} and
        re.fullmatch(rf'/(?:[^/]+/)*[^/]+_{oid}/?', u.path) or
        source == 'cian' and (host == 'cian.ru' or host.endswith('.cian.ru')) and
        re.fullmatch(rf'/sale/flat/{oid}/?', u.path)):
        return source, oid
    return None


def day_of(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).date()
    except (AttributeError, ValueError):
        return None


def read_candidates(path, first, last):
    out, invalid, counts = defaultdict(list), set(), Counter()
    with Path(path).open() as f:
        for line in f:
            try: r = json.loads(line)
            except ValueError: continue
            if not isinstance(r, dict): continue
            address = r.get('address')
            key = parse_address(address) if isinstance(address, str) else None
            dt = r.get('parsed_at')
            obs_day = day_of(dt)
            if obs_day is None or not first <= obs_day <= last: continue
            id_ = url_identity(r)
            if key is None:
                if isinstance(address, str) and address.strip() and id_:
                    invalid.add(id_)
                continue
            counts['explicit_city_rows'] += 1
            if not id_:
                counts['identity_rejected_rows'] += 1
                continue
            if not key:
                invalid.add(id_)
            out[id_].append((key, obs_day, dt))
    return out, invalid, counts


def registry_index(objects, hierarchy, houses, now, keys, add_types, house_types):
    addr = defaultdict(list)
    for r in records(objects, 'OBJECT'):
        if active(r, now):
            addr[r['OBJECTID']].append((norm(r['TYPENAME']).rstrip('.'), norm(r['NAME']),
                                        date.fromisoformat(r['STARTDATE'])))
    cities = [oid for oid, versions in addr.items() for typ, name, _ in versions
              if typ in {'г','город'} and name == 'энгельс']
    if len(cities) != 1 or len(addr[cities[0]]) != 1:
        raise ValueError('Expected exactly one active Engels city object')
    city = cities[0]
    parents = defaultdict(list)
    for r in records(hierarchy, 'ITEM'):
        if r.get('REGIONCODE') != '64' or r.get('ISACTIVE') != '1': continue
        path = r.get('PATH', '').split('.')
        oid, parent = r.get('OBJECTID'), r.get('PARENTOBJID')
        if city not in path or len(path) < 2 or path[-2:] != [parent, oid]: continue
        if active(r, now, actual=False):
            parents[oid].append((parent, date.fromisoformat(r['STARTDATE'])))
    if len(parents[city]) != 1:
        raise ValueError('Expected exactly one current administrative link for target city')

    def street_chain(oid):
        seen, starts = set(), []
        for _ in range(12):
            if oid in seen or len(addr[oid]) != 1 or len(parents[oid]) != 1: return None
            seen.add(oid)
            typ, _, start = addr[oid][0]
            parent, link_start = parents[oid][0]
            starts.extend((start, link_start))
            if oid == city: return max(starts)
            # Other settlements and unknown layers cannot be traversed to reach the city.
            if len(seen) > 1 and typ not in SUB: return None
            oid = parent
        return None

    wanted_street = {k[:2] for k in keys}
    streets = {}
    for oid, versions in list(addr.items()):
        if len(versions) != 1: continue
        typ, name, _ = versions[0]
        if (key := (STREET.get(typ), name)) not in wanted_street: continue
        chain = street_chain(oid)
        if chain is not None: streets[oid] = (*key, chain)
    hits = defaultdict(set)
    ambiguous_ids = set()
    seen_houses = set()
    for r in records(houses, 'HOUSE'):
        if not active(r, now): continue
        oid = r['OBJECTID']
        if oid in seen_houses: ambiguous_ids.add(oid)
        seen_houses.add(oid)
        if r.get('HOUSETYPE') not in house_types: continue
        links = parents.get(oid, ())
        if len(links) != 1: continue
        parent, link_start = links[0]
        if parent not in streets: continue
        typ, name, chain_start = streets[parent]
        main = norm(r.get('HOUSENUM', ''))
        add1 = norm(r.get('ADDNUM1', ''))
        add2 = norm(r.get('ADDNUM2', ''))
        addtype = add_types.get(r.get('ADDTYPE1'))
        if not main or add2 or bool(add1) != bool(addtype): continue
        if not add1 and r.get('ADDTYPE1') not in (None, '', '0'): continue
        if r.get('ADDTYPE2') not in (None, '', '0'): continue
        key = typ, name, main, addtype, add1 or None
        if key in keys:
            hits[key].add((oid, max(chain_start, link_start, date.fromisoformat(r['STARTDATE']))))
    return hits, ambiguous_ids


def report(rows, invalid, counts, hits, ambiguous_ids, catalog):
    counts['explicit_identities'] = len(rows)
    sources = Counter()
    entries = []
    for identity, observations in rows.items():
        keys = {x[0] for x in observations}
        if identity in invalid or len(keys) != 1:
            counts['unparsed_or_conflicting_address'] += 1
            continue
        key = next(iter(keys))
        matched = hits.get(key, set())
        if not matched:
            counts['no_exact_registry_house'] += 1
            continue
        if len(matched) != 1 or next(iter(matched))[0] in ambiguous_ids:
            counts['ambiguous_registry_house'] += 1
            continue
        _, valid_since = next(iter(matched))
        if min(x[1] for x in observations) < valid_since:
            counts['registry_version_postdates_observation'] += 1
            continue
        counts['verified_registry_identities'] += 1
        sources[identity[0]] += 1
        if catalog:
            _, _, ts = min(observations, key=lambda x:x[2])
            # Attestation only: intentionally excludes offer URL, prices, exact raw
            # address, directions, description, seller, and any coordinate evidence.
            entries.append(dict(source=identity[0], offer_id=identity[1], city='engels',
                                locality='Энгельс', locality_evidence='gar_settlement',
                                parsed_at=ts, observed_status='historical_only'))
    if catalog:
        fd = os.open(catalog, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as f:
            for row in entries: f.write(json.dumps(row, ensure_ascii=False) + '\n')
    return {'counts': dict(counts), 'verified_by_source': dict(sources)}


def load_types(additional_types, house_types, snapshot):
    def type_dictionary(path):
        versions = defaultdict(list)
        for row in records(path, 'HOUSETYPE'):
            normalized = {**row, 'ISACTIVE': {'true':'1', 'false':'0'}.get(row.get('ISACTIVE'), row.get('ISACTIVE'))}
            if active(normalized,snapshot,actual=False):
                versions[row['ID']].append(norm(row['NAME']))
        return {key:vals[0] for key,vals in versions.items() if len(vals)==1}

    add_types = {k:v for k,v in type_dictionary(additional_types).items()
                 if v in {'корпус','строение'}}
    house_types = {k for k,v in type_dictionary(house_types).items() if v == 'дом'}
    if not house_types or set(add_types.values()) != {'корпус','строение'}:
        raise ValueError('Unexpected official house type dictionaries')
    return add_types, house_types


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('objects','hierarchy','houses','candidates','catalog','additional-types','house-types'):
        p.add_argument('--'+name, type=Path, required=name != 'catalog')
    p.add_argument('--snapshot', type=date.fromisoformat, required=True)
    p.add_argument('--first', type=date.fromisoformat, default=date(2026,11,17))
    p.add_argument('--last', type=date.fromisoformat, default=date(2026,11,26))
    a = p.parse_args()
    rows, invalid, counts = read_candidates(a.candidates,a.first,a.last)
    keys = {observations[0][0] for id_, observations in rows.items() if id_ not in invalid}
    add_types, house_types = load_types(a.additional_types, a.house_types, a.snapshot)
    hits, ambiguous = registry_index(a.objects,a.hierarchy,a.houses,a.snapshot,keys,add_types,house_types)
    print(json.dumps(report(rows,invalid,counts,hits,ambiguous,a.catalog),
                     ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
