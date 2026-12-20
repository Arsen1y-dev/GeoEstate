"""Private GAR/OSM join. Only k-anonymous historical price cells and public addresses leave staging."""
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

import h3
import numpy as np
import pandas as pd
from sklearn.neighbors import BallTree


def norm(s):
    return ' '.join(s.casefold().replace('ё','е').split())


def key(street, number):
    return tuple(sorted(norm(street).split())), norm(number)


def coords(e):
    p = e.get('center', e)
    return p['lat'], p['lon']


def spatial(data, points, osm, geo, out):
    out.mkdir(exist_ok=True, parents=True)
    houses = defaultdict(list)
    for e in json.loads((osm/'houses.json').read_text())['elements']:
        t = e['tags']
        if norm(t.get('addr:city','Энгельс')) == 'энгельс':
            houses[key(t['addr:street'],t['addr:housenumber'])].append(e)
    archive = pd.read_csv(data/'processed/engels/enriched_listings.csv',dtype={'offer_id':str})
    assert archive.observation_scope.eq('historical_only').all()
    blocked = {str(json.loads(line)['gar_house_id']) for line in (data/'raw/engels/coordinate_conflicts.jsonl').open()}
    rows, index = [], {}
    for r in csv.DictReader(points.open()):
        parts = r['address'].split(', ')
        if len(parts)!=3 or parts[0]!='Энгельс' or r['gar_house_id'] in blocked or float(r['spread_m'])>100:
            continue
        choices = houses[key(*parts[1:])]
        if len(choices)!=1:
            continue
        y,x = coords(choices[0])
        delta = h3.great_circle_distance((y,x),(float(r['latitude']),float(r['longitude'])),unit='m')
        if delta>75:
            continue
        index[r['gar_house_id']] = [parts[1]+', '+parts[2],y,x]
        rows.append(dict(source=r['source'],offer_id=r['offer_id'],house=r['gar_house_id'],lat=y,lon=x,
                         osm_id=choices[0]['type']+'/'+str(choices[0]['id']),offset_m=round(delta)))
    df = archive.merge(pd.DataFrame(rows),on=['source','offer_id'],validate='one_to_one')
    poi = {k:pd.read_csv(geo/f'engels_{k}.csv')[['lat','lon']].values for k in ('schools','parks','healthcare','malls')}
    extra = json.loads((osm/'poi.json').read_text())['elements']
    for k,tag,value in [('bus','highway','bus_stop'),('kindergarten','amenity','kindergarten')]:
        poi[k] = [coords(e) for e in extra if e['tags'].get(tag)==value]
    for k,xy in poi.items():
        tree = BallTree(np.radians(xy),metric='haversine')
        df[k] = np.round(tree.query(np.radians(df[['lat','lon']]))[0][:,0]*6371000)
    df['access'] = np.round(100*np.exp(-df[list(poi)]/1000).mean(axis=1),1)
    df['ppm'] = df.price/df.area_total
    layers = {}
    for res in (7,8,9):
        col = f'h3_{res}'
        df[col] = [h3.latlng_to_cell(y,x,res) for y,x in zip(df.lat,df.lon)]
        layers[res] = [dict(id=c,polygon=h3.cell_to_boundary(c),count=len(g),ppm=round(median(g.ppm),-2),
                            access=round(median(g.access)),dist={k:round(median(g[k])) for k in poi})
                       for c,g in df.groupby(col) if len(g)>=10 and g.house.nunique()>=3]
    assert len(df)>0 and not set(df.house)&blocked
    df.to_csv(out/'spatial.csv',index=False)
    payload = dict(city='engels',scope='historical_only',addresses=sorted(index.values()),layers=layers,
                   start=df.parsed_at.str[:10].min(),end=df.parsed_at.str[:10].max(),count=len(df))
    (out/'atlas.json').write_text(json.dumps(payload,ensure_ascii=False,allow_nan=False))
    print(len(df),len(index),{k:len(v) for k,v in layers.items()},{k:len(v) for k,v in poi.items()})


if __name__ == '__main__':
    spatial(*map(Path,sys.argv[1:]))
