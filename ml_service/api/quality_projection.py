"""Build compact, private catalogues offline. Always fall back to source on mismatch."""
import csv
import hashlib
import json
import os
import tempfile
from functools import lru_cache
from pathlib import Path
from . import offer_quality as quality

VALUATION_FIELDS = set(("area_living area_kitchen ceiling_height building_year building_type renovation "
                        "bathroom_type windows_view housing_class is_newbuilding is_apartments has_furniture "
                        "has_appliances elevator_passenger_count elevator_cargo_count parking_type deal_type").split())
COLUMNS = 'offer_id source city address url latitude longitude price rooms area_total floor floors_total building_year building_type is_share is_closed last_checked_at checked_at parsed_at first_seen_at closed_at publication_date'.split()


COLUMNS.extend(sorted(VALUATION_FIELDS.difference(COLUMNS)))
REPOST_FIELDS = {'is_newbuilding','area_living','area_kitchen','room_areas','renovation','balcony_type'}


def repost_token(row):
    # A comparison sample can count a likely repost once. Never replace either source record.
    if str(row.get('is_newbuilding')).lower() not in ('0','0.0','false'):
        return ''
    text = ' '.join((row.get('description') or '').casefold().split())
    if len(text) < 150 or len(set(text.split())) < 20:
        return ''
    try:
        living, kitchen, total = (float(row[f]) for f in ('area_living','area_kitchen','area_total'))
    except (KeyError, ValueError, TypeError):
        return ''
    if not (0 < living < total and 0 < kitchen < total and living+kitchen <= total+0.1):
        return ''
    features = [text,living,kitchen,row.get('room_areas'),row.get('renovation'),row.get('balcony_type')]
    return hashlib.sha256(json.dumps(features).encode()).hexdigest()


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def signature(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def assets(city, path):
    return (path, Path(__file__), Path(quality.__file__),
            Path(__file__).with_name('district_boundaries') / (city+'.geojson'),
            Path(__file__).with_name('market_districts.py'),
            Path(__file__).resolve().parents[2]/'parser/schema.py')


def build(city, source, directory):
    if city not in quality.CITY_OUTLIER_BOUNDS:
        raise ValueError(city)
    inputs = assets(city, source)
    before = tuple(map(signature, inputs))
    directory.mkdir(exist_ok=True, parents=True)
    file = directory / (city+'.csv')
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        target = Path(tmp)/file.name
        with source.open(encoding='utf-8-sig',newline='') as src, target.open('w',newline='') as out:
            writer = csv.DictWriter(out,fieldnames=COLUMNS+['_scope_result','_repost'])
            writer.writeheader()
            for row in csv.DictReader(src):
                reason = quality.static_reason(city,row)
                writer.writerow(dict({k:row.get(k) for k in COLUMNS},_scope_result=reason or 'ok', _repost=repost_token(row)))
        meta = [digest(p) for p in (*inputs,target)]
        if before != tuple(map(signature, inputs)):
            raise RuntimeError('Input changed during projection')
        target.with_suffix('.json').write_text(json.dumps(meta))
        target.replace(file)
        target.with_suffix('.json').replace(file.with_suffix('.json'))


@lru_cache(maxsize=6)
def verified(paths, signatures):
    return json.loads(paths[-1].read_text()) == [digest(p) for p in paths[:-1]]


def select(city, source):
    directory = os.getenv('GEOESTATE_QUALITY_DIR')
    if not directory or city not in quality.CITY_OUTLIER_BOUNDS:
        return source
    file = Path(directory)/(city+'.csv')
    paths = (*assets(city,source),file,file.with_suffix('.json'))
    try:
        if verified(paths,tuple(map(signature, paths))):
            return file
    except (OSError,ValueError):
        pass
    return source


if __name__ == '__main__':
    base = Path(__file__).resolve().parents[2]/'data/processed'
    for name in quality.CITY_OUTLIER_BOUNDS:
        build(name,base/name/'enriched_listings.csv',Path(os.environ['GEOESTATE_QUALITY_DIR']))
        print(name, 'ready',flush=True)
