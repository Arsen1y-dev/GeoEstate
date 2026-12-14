"""Reproduce the local district GeoJSON from downloaded OSM sources; Shapely is offline tooling only."""
import argparse
import json
from pathlib import Path
from shapely.geometry import LineString, shape, mapping
from shapely.ops import polygonize_full, unary_union
from shapely.validation import explain_validity

parser = argparse.ArgumentParser()
parser.add_argument('inputs', type=Path)
parser.add_argument('output', type=Path)
parser.add_argument('--retrieved', required=True, help='UTC acquisition date, YYYY-MM-DD')
args = parser.parse_args()
root, out = args.inputs, args.output
out.mkdir(parents=True, exist_ok=True)
metadata = {
    'moscow': ('Районы Москвы', '132 района в 12 административных округах.', 'https://mfc-mos.ru/data/moscow-districts.geojson', 132, 102269),
    'spb': ('Административные районы Санкт-Петербурга', '18 административных районов (не муниципальные округа). Акватории за пределами районных контуров не закрашены.', 'https://api.openstreetmap.org/api/0.6/', 18, 337422),
    'saratov': ('Внутригородские районы Саратова', 'Шесть районов самого города; Гагаринский административный район входит в более широкий городской округ, не в границы города Саратова.', 'https://api.openstreetmap.org/api/0.6/', 6, 3955288),
}
official_saratov = {'Волжский район', 'Заводской район', 'Кировский район', 'Ленинский район', 'Октябрьский район', 'Фрунзенский район'}
new_moscow = ('Бекасово', 'Внуково', 'Вороново', 'Коммунарка', 'Краснопахорский', 'Филимонковский', 'Щербинка', 'Троицк')

def load(path):
    return json.loads(path.read_text(encoding='utf-8'))

def relation(osm_id):
    entries = load(root / 'relations' / f'{osm_id}.json')['elements']
    root_rel = next(r for r in entries if r['type'] == 'relation' and r['id'] == osm_id)
    nodes = {e['id']: (e['lon'], e['lat']) for e in entries if e['type'] == 'node'}
    ways = {e['id']: e['nodes'] for e in entries if e['type'] == 'way'}
    def collect(role):
        segments = []
        for member in root_rel['members']:
            if member['role'] != role:
                continue
            assert member['type'] == 'way', (osm_id, member)
            segments.append(LineString([nodes[node] for node in ways[member['ref']]]))
        if not segments:
            return []
        rings, dangles, cuts, invalid = polygonize_full(segments)
        if not all(g.is_empty for g in (dangles, cuts, invalid)):
            raise ValueError(f'{osm_id} open/cut/invalid {tuple(len(a.geoms) for a in (dangles, cuts, invalid))}')
        return list(rings.geoms)
    outer, inner = collect('outer'), collect('inner')
    assert outer
    poly = unary_union(outer)
    if inner:
        poly = poly.difference(unary_union(inner))
    assert poly.is_valid and poly.geom_type in {'MultiPolygon', 'Polygon'}, (osm_id, explain_validity(poly))
    return root_rel, poly

def rounded(value):
    return [rounded(child) for child in value] if isinstance(value, (tuple, list)) else round(value, 7)

def feature(osm_id, name, geometry, item_meta):
    part = geometry.representative_point()
    geom = mapping(geometry)
    geom['coordinates'] = rounded(geom['coordinates'])
    assert shape(geom).is_valid
    return {'type':'Feature', 'id':f'osm-{osm_id}', 'properties': {
        'name':name, 'point':[round(part.y, 7), round(part.x, 7)], 'osm_id':osm_id, **item_meta}, 'geometry':geom}

moscow = load(root / 'mfc-moscow.json')
refs = load(root / 'relation-index.json')
for city, (label, scope, source, count, parent) in metadata.items():
    raw = []
    provenance = {}
    if city == 'moscow':
        provenance = {'source_generated_at': moscow['generated_at'], 'source_declared_osm_base_timestamp': moscow['osm_base_timestamp']}
        for row in moscow['features']:
            p = row['properties']
            raw.append((p['osm_id'], p['name'], shape(row['geometry']), {'okrug':p.get('okrug')}))
        assert all(any(name.lower() in record[1].lower() for record in raw) for name in new_moscow)
        overlaps = {}
        for osm_id, name, mapped, _ in raw:
            if not (root/'relations'/f'{osm_id}.json').exists():
                continue
            tags, remote = relation(osm_id)
            overlaps[name] = round(remote.intersection(mapped).area/remote.union(mapped).area, 6)
        print('Moscow direct OSM IoU cross-check', overlaps)
        assert len(overlaps) >= 8 and min(overlaps.values()) > .92, overlaps
        provenance['direct_osm_geometry_checks'] = overlaps
    else:
        expected_level = '5' if city == 'spb' else '9'
        for ref, name in refs[city].items():
            osm_id = int(ref); row, geom = relation(osm_id)
            assert row['tags']['admin_level'] == expected_level and row['tags']['boundary'] == 'administrative', row['tags']
            assert row['tags'].get('name:ru', row['tags']['name']) == name, row['tags']
            raw.append((osm_id, name, geom, {'osm_admin_level':expected_level, 'relation_version':row['version'],
                'relation_edited_at':row['timestamp']}))
        if city == 'saratov':
            assert {name for _, name, _, _ in raw} == official_saratov
    assert len(raw) == count and len({i[0] for i in raw}) == count and len({i[1].casefold() for i in raw}) == count
    for osm_id, name, geom, _ in raw:
        assert geom.geom_type in {'Polygon','MultiPolygon'} and geom.is_valid and not geom.is_empty, (name, explain_validity(geom))
    merged = unary_union([r[2] for r in raw])
    parent_row, outline = relation(parent)
    valid = sum(r[2].area for r in raw)
    coverage = {'parent_osm_relation':parent,'parent_geometry_version':parent_row['version'],
                'overlap_pct':round(100*(valid-merged.area)/valid, 5),
                'uncovered_pct_of_parent':round(100*outline.difference(merged).area/outline.area, 5),
                'outside_pct_of_parent':round(100*merged.difference(outline).area/outline.area, 5)}
    gaps=outline.difference(merged)
    gap_parts=sorted((g for g in getattr(gaps,'geoms',[gaps]) if g.area>0),key=lambda g:-g.area)[:4]
    print(city, count, coverage, 'bbox', merged.bounds, 'gap samples', [(([round(g.representative_point().x,4),round(g.representative_point().y,4)]),round(g.area,5)) for g in gap_parts])
    assert coverage['overlap_pct'] < 1 and coverage['uncovered_pct_of_parent'] < (40 if city == 'spb' else 4) and coverage['outside_pct_of_parent'] < 4, coverage
    result = {'type':'FeatureCollection','city':city,'title':label,'scope':scope,'source':source,
              'retrieved_on':args.retrieved,'attribution':'© OpenStreetMap contributors',
              'license':'ODbL 1.0','license_url':'https://www.openstreetmap.org/copyright',
              'provenance':{**provenance,'coverage_qa':coverage},
              'features':[feature(*record) for record in raw]}
    (out / f'{city}.geojson').write_text(json.dumps(result,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8')
