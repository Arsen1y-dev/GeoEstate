"""Read-only prospective native-batch extraction: remote stdout is redacted.

No network/marketplace calls, writes, status changes or inference. In feature
mode only named feature/identity fields are decoded. Label fields are skipped
lexically (bytes are hashed for immutable custody, never decoded or inspected).
Separate label mode accepts a locally qualified, explicit plan after window end.
Run with Python -B and low CPU priority inside the existing API container.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import stat
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

# Engels requires separate independently reviewed house/coordinate evidence;
# do not enable it through a generic district-polygon configuration.
CITY_SCOPES={
    'moscow': (132,7,{'москва'},{'московская область','дубна','химки','балашиха','реутов','мытищи','одинцово','красногорск','люберцы','долгопрудный','королев'}),
    'spb': (18,7,{'санкт-петербург','санкт петербург','спб'},{'мурино','кудрово','выборг','гатчина','пушкинский район ленинградской области'}),
    'saratov': (6,9,{'саратов'},{'энгельс','балаково','балашов','вольск','маркс','тепличный','приволжский','гатчина'}),
}
OTHER_CITIES=set().union(*(scope[2] for scope in CITY_SCOPES.values()),{'энгельс'})


def city_scope(city):
    if city not in CITY_SCOPES:raise ValueError('unsupported prospective district city')
    return CITY_SCOPES[city]


def batch_ref(run,city):
    city_scope(city)
    if not isinstance(run,str) or not RUN.fullmatch(run):raise ValueError('invalid run')
    return f'raw/batches/yandex_{run}/{city}/details.jsonl'


def verify_batch_ref(relative,city):
    city_scope(city)
    if not isinstance(relative,str) or not re.fullmatch(r'raw/batches/yandex_\d{8}T\d{6}Z/'+city+r'/details\.jsonl',relative):
        raise ValueError('invalid immutable city batch path')
    return relative


FEATURES=('area_total','area_living','area_kitchen','rooms','floor','floors_total','ceiling_height',
          'building_year','latitude','longitude','distance_to_center_km','metro_time_min','is_newbuilding',
          'is_studio','is_free_layout','is_apartments','is_penthouse','has_elevator','has_mortgage',
          'has_furniture','has_appliances','has_concierge','has_garbage_chute','building_type','renovation',
          'housing_class','bathroom_type','balcony_type','parking_type')
CATEGORIES={
 'building_type':{'кирпичный','панельный','монолитный','блочный','кирпично-монолитный','деревянный','сталинский','иной','другой'},
 'renovation':{'предчистовая','чистовая','евроремонт','требуется ремонт','косметический ремонт','дизайнерский ремонт','без ремонта','дизайнерский','косметический','черновая','white box'},
 'housing_class':{'эконом','комфорт','комфорт+','бизнес','премиум','элитный'},
 'bathroom_type':{'совмещенный','совмещённый','раздельный','несколько'},
 'balcony_type':{'балкон','лоджия','две лоджии','два балкона','2 балкона','2 лоджии','нет','балкон и лоджия'},
 'parking_type':{'открытая во дворе','закрытая во дворе','подземная','многоуровневая','наземная','нет'},
}
IDENTITY={'source','offer_id','city','parsed_at','first_seen_at','last_checked_at','observation_scope','is_closed'}
QUALITY={'address','is_share','room_type','title','description','sale_method','deal_type'}
FEATURE_KEYS=set(FEATURES)|IDENTITY|QUALITY
FORBIDDEN={'price','actual_price','price_old','price_per_m2','price_change_pct','days_on_market','views_count','seller_name','url','raw_parameters','unmapped_parameters'}
assert not FEATURE_KEYS & FORBIDDEN
SHA=re.compile(r'^[0-9a-f]{64}$')
RUN=re.compile(r'^\d{8}T\d{6}Z$')
NUMBER=re.compile(r'-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?')
HEX=set('0123456789abcdefABCDEF')
FRACTION=re.compile(r'(?:^|[.!?\n])\s*(?:прода[её]тся|продаются|продам|продаю)\s+(\d{1,4})\s*/\s*(\d{1,4})\s+дол(?:я|и|ю|ей)\b',re.I)
ROOM=re.compile(r'(?:^|[.!?\n])\s*(?:прода[её]тся|продаются|продам|прода[её]м|продаю)(?:\s+в\s+центре\s+(?:города|района))?\s+(?:комнат[ау]\b|(?:две|три|[23])\s+комнаты\s+в\s+(?:общежити\w*|коммунальн\w*\s+квартир\w*))',re.I)
TITLE_BAD=re.compile(r'(?:^|[,–—]\s*)(?:комнат[ау]\b|дол[яию]\b|машиноместо\b|паркинг\b|гараж\b)|\bпродажа\s+доли\b',re.I)
RENT=re.compile(r'\b(?:сда[её]тся|сдам|аренда|посуточно)\b',re.I)
AUCTION=re.compile(r'\b(?:через торги|с торгов|на торгах|на аукционе?|аукцион|торги по банкротству)\b',re.I)
SHARE=re.compile(r'(?:^|\b(?:продам|прода[её]тся|в продаже|продаю)\s+)(?:\d+\s*/\s*\d+\s+)?дол[яюи]\b',re.I)


def instant(s):
    try:t=datetime.fromisoformat(str(s).replace('Z','+00:00'))
    except (ValueError,TypeError):return None
    return t.astimezone(timezone.utc) if t.tzinfo else None


def digest(data):return hashlib.sha256(data).hexdigest()


def ws(s,i):
    while i<len(s) and s[i] in ' \t\r\n':i+=1
    return i


def skip_string(s,i):
    if i>=len(s) or s[i]!='"':raise ValueError('JSON string required')
    i+=1
    while i<len(s):
        c=s[i];i+=1
        if c=='"':return i
        if ord(c)<32:raise ValueError('invalid JSON string')
        if c=='\\':
            if i>=len(s):break
            c=s[i];i+=1
            if c=='u':
                if i+4>len(s) or any(x not in HEX for x in s[i:i+4]):raise ValueError('invalid unicode escape')
                i+=4
            elif c not in '"\\/bfnrt':raise ValueError('invalid escape')
    raise ValueError('unterminated JSON string')


def skip_value(s,i,depth=0):
    if depth>80:raise ValueError('JSON nesting too deep')
    i=ws(s,i)
    if i>=len(s):raise ValueError('missing JSON value')
    c=s[i]
    if c=='"':return skip_string(s,i)
    if c in '[{':
        end=']' if c=='[' else '}'
        i=ws(s,i+1)
        if i<len(s) and s[i]==end:return i+1
        while True:
            if c=='{':
                i=ws(s,skip_string(s,i))
                if i>=len(s) or s[i]!=':':raise ValueError('missing colon')
                i+=1
            i=ws(s,skip_value(s,i,depth+1))
            if i>=len(s):raise ValueError('unterminated container')
            if s[i]==end:return i+1
            if s[i]!=',':raise ValueError('missing comma')
            i=ws(s,i+1)
    for literal in ('true','false','null'):
        if s.startswith(literal,i):return i+len(literal)
    m=NUMBER.match(s,i)
    if m:return m.end()
    raise ValueError('invalid JSON scalar')


def selected_json(raw,keys):
    """Strictly scan the JSON object and decode only explicitly selected values."""
    s=raw.decode('utf-8');i=ws(s,0)
    if i>=len(s) or s[i]!='{':raise ValueError('expected object')
    i=ws(s,i+1);out={};seen=set()
    if i<len(s) and s[i]=='}':i+=1
    else:
        while True:
            j=skip_string(s,i);key=json.loads(s[i:j]);i=ws(s,j)
            if key in seen:raise ValueError('duplicate JSON key')
            seen.add(key)
            if i>=len(s) or s[i]!=':':raise ValueError('missing colon')
            start=ws(s,i+1);end=skip_value(s,start)
            if key in keys:out[key]=json.loads(s[start:end])
            i=ws(s,end)
            if i>=len(s):raise ValueError('unterminated object')
            if s[i]=='}':i+=1;break
            if s[i]!=',':raise ValueError('missing comma')
            i=ws(s,i+1)
    if ws(s,i)!=len(s):raise ValueError('trailing JSON data')
    return out


def norm_addr(value):return re.sub(r'[^а-яa-z0-9]+','',str(value or '').casefold().replace('ё','е'))


def numbers(v):
    if v is None or not isinstance(v,(bool,int,float)):return None
    f=float(v)
    return f if math.isfinite(f) else None


def feature_projection(row):
    entry={};unknown=0
    for k in FEATURES:
        v=row.get(k)
        if k in CATEGORIES:
            if isinstance(v,str) and v.casefold() in CATEGORIES[k]:entry[k]=v
            else:
                unknown+=int(v is not None);entry[k]='unknown'
        else:entry[k]=numbers(v)
    if entry['area_total'] is None or entry['area_total']<=0:raise ValueError('invalid area')
    raw=json.dumps(entry,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    return entry,digest(raw),unknown


def property_fps(entry,address):
    a=round(entry['area_total'],1);rooms=int(entry['rooms'])
    return [digest(f'g:{entry["latitude"]:.4f}:{entry["longitude"]:.4f}:{a}:{rooms}'.encode()),
            digest(f'a:{norm_addr(address)}:{a}:{rooms}'.encode())]


def locality_parts(address):
    return {re.sub(r'^(?:город\s+|г\.\s*)','',x.strip()).replace('ё','е') for x in re.split('[,;]',str(address or '').casefold())}


def property_kind(row):
    if row.get('is_share') is not False:return 'non_whole_flat'
    if row.get('room_type') not in (None,''):return 'non_whole_flat'
    text='\n'.join(str(row.get(k) or '') for k in ('title','description','sale_method','deal_type'))
    if TITLE_BAD.search(str(row.get('title') or '')) or RENT.search(str(row.get('title') or '')) or AUCTION.search(text) or SHARE.search(text) or ROOM.search(text) or any(0<int(a)<int(b) for a,b in FRACTION.findall(text)):
        return 'non_whole_flat'
    # Explicitly require a sale listing title that denotes an apartment; do not
    # turn an ambiguous/non-apartment title into a whole-flat sample.
    if not re.search(r'квартир|студи',str(row.get('title') or ''),re.I):return 'unverified_provenance'
    return None


def ring_bands(ring):
    bands=defaultdict(list)
    for (x,y),(X,Y) in zip(ring,ring[1:]):
        lo,hi=sorted((math.floor(y*500),math.floor(Y*500)))
        for b in range(lo,hi+1):bands[b].append((x,y,X,Y))
    return bands


def ring_relation(bands,x,y):
    inside=False
    for px,py,nx,ny in bands.get(math.floor(y*500),()):
        if min(px,nx)<=x<=max(px,nx) and min(py,ny)<=y<=max(py,ny):
            dx,dy=nx-px,ny-py
            if abs((x-px)*dy-(y-py)*dx)<=1e-12*(abs(dx)+abs(dy)):
                return -1
        if (ny>y)!=(py>y) and x<(px-nx)*(y-ny)/(py-ny)+nx:inside=not inside
    return int(inside)


class Geometry:
    def __init__(self,path,sha,expected_districts=None,*,city='spb'):
        self.city=city;count,_,_,_=city_scope(city)
        if expected_districts is not None and expected_districts!=count:raise ValueError('city district count mismatch')
        raw=Path(path).read_bytes()
        if digest(raw)!=sha:raise ValueError('geometry SHA-256 differs from frozen coverage')
        obj=json.loads(raw);features=obj.get('features',[])
        if obj.get('city')!=city or obj.get('type')!='FeatureCollection' or len(features)!=count:
            raise ValueError('incomplete verified city district geometry')
        self.sha=sha;self.polygons=[];ids=set()
        for f in features:
            key=f.get('id');shape=f['geometry'];coords=shape['coordinates']
            if not key or key in ids:raise ValueError('duplicate district')
            ids.add(key)
            polys=coords if shape['type']=='MultiPolygon' else [coords] if shape['type']=='Polygon' else []
            if not polys:raise ValueError('invalid geometry type')
            for poly in polys:
                if not poly or any(len(r)<4 or r[0]!=r[-1] for r in poly):raise ValueError('invalid polygon')
                xs=[p[0] for p in poly[0]];ys=[p[1] for p in poly[0]]
                self.polygons.append((key,(min(xs),min(ys),max(xs),max(ys)),[ring_bands(r) for r in poly]))
    def locate(self,x,y):
        found=set()
        for key,(a,b,c,d),p in self.polygons:
            if not (a<=x<=c and b<=y<=d):continue
            shell=ring_relation(p[0],x,y)
            if shell<0:return None
            if not shell:continue
            holes=[ring_relation(r,x,y) for r in p[1:]]
            if -1 in holes:return None
            if 1 not in holes:found.add(key)
        return next(iter(found)) if len(found)==1 else None


def safe_file(root,relative,city='spb'):
    # No symlink, traversal, mutable named alias, or alternate city path.
    verify_batch_ref(relative,city)
    p=Path(root)/relative
    for parent in (p,p.parent,p.parent.parent,p.parent.parent.parent):
        if parent.is_symlink():raise ValueError('symlink prohibited')
    if not p.is_file() or not p.resolve().is_relative_to(Path(root).resolve()):raise ValueError('missing or unsafe batch file')
    return p


def read_stable(path):
    a=path.stat();raw=path.read_bytes();b=path.stat()
    if not stat.S_ISREG(a.st_mode) or (a.st_dev,a.st_ino,a.st_size,a.st_mtime_ns)!=(b.st_dev,b.st_ino,b.st_size,b.st_mtime_ns) or len(raw)!=a.st_size:
        raise ValueError('batch changed during snapshot')
    return raw


def completed_runs(root,start,end,as_of,city='spb'):
    city_scope(city)
    log=Path(root)/'monitoring/runs.jsonl';seen=set(); result=[]
    with log.open('rb') as f:
        for raw in f:
            try:r=selected_json(raw,{'run','started_at','finished_at','batch','collection'})
            except (ValueError,UnicodeDecodeError):continue  # actual journal may have a trailing in-progress fragment
            run=r.get('run');a=instant(r.get('started_at'));b=instant(r.get('finished_at'))
            if not a or not b or not a<=b<=as_of or a>=end or b<start:continue
            if not isinstance(run,str) or not RUN.fullmatch(run):raise ValueError('invalid completed run id')
            stamp=datetime.strptime(run,'%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
            if abs((a-stamp).total_seconds())>=1:raise ValueError('run id/time mismatch')
            if r.get('batch')!=f'data/raw/batches/yandex_{run}':raise ValueError('run/batch path mismatch')
            entries=r.get('collection')
            if not isinstance(entries,list):raise ValueError('invalid city collection stage')
            stages=[x for x in entries if isinstance(x,dict) and x.get('city')==city]
            if len(stages)!=1:raise ValueError('missing or duplicated selected-city stage in completed run')
            stage=stages[0]; n=stage.get('success',0)
            if not isinstance(n,int) or isinstance(n,bool) or n<0:raise ValueError('invalid accepted card count')
            if n==0:continue
            if run in seen:raise ValueError('duplicate completed run id')
            seen.add(run)
            qualified=stage.get('status')=='completed' and not stage.get('captcha_stopped') and stage.get('source')=='yandex'
            result.append((run,a,b,n,digest(raw),qualified))
    return sorted(result,key=lambda r:r[1])


def extract_row(row,geo,start,end,as_of,a,b,source,cell_fn):
    # Native first-seen card, not a migrated archive, overwrite or a later repricing.
    captured=instant(row.get('parsed_at'));first=instant(row.get('first_seen_at'));checked=instant(row.get('last_checked_at'))
    if not captured or not (start<=captured<end and captured<=as_of):return None,'outside_capture_window'
    if not (a<=captured<=b and first==captured and checked and a<=checked<=captured):return None,'unverified_provenance'
    if row.get('city')!=geo.city or row.get('source')!=source:return None,'not_in_city'
    oid=row.get('offer_id')
    if not isinstance(oid,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',oid):return None,'invalid_identity'
    if row.get('observation_scope') is not None or row.get('is_closed') is not False:return None,'unverified_provenance'
    lat,lon= numbers(row.get('latitude')),numbers(row.get('longitude'))
    if lat is None or lon is None or not (-90<=lat<=90 and -180<=lon<=180):return None,'invalid_coordinates'
    district=geo.locate(lon,lat)
    if not district:return None,'not_in_city'
    addr=row.get('address'); parts=locality_parts(addr)
    _,resolution,aliases,conflicts=city_scope(geo.city)
    if not isinstance(addr,str) or not re.search(r'\d',addr) or not parts&aliases or parts&(conflicts|(OTHER_CITIES-aliases)):
        return None,'unverified_locality'
    area,rooms=numbers(row.get('area_total')),numbers(row.get('rooms'))
    if area is None or area<=0 or rooms is None or rooms<0 or int(rooms)!=rooms:return None,'invalid_features'
    entry,feature_sha,unknown=feature_projection(row)
    fps=property_fps(entry,addr)
    cell=cell_fn(lat,lon,resolution)
    reason=property_kind(row)
    # No target, price-based score or current status is read to choose examples.
    return {'city':geo.city,'source':source,'offer_id':oid,'captured_at':captured.isoformat(),
            'property_fingerprint':fps[0],'property_fingerprints':[fps[1]],'feature_sha256':feature_sha,
            'scope_geometry_sha256':geo.sha,'h3_block':cell,'district_id':district,
            'native_provenance':True,'pre_exclusion':reason,'unknown_category_fields':unknown,
            'features':entry},None


def snapshot(root,geom,geometry_sha,start,end,as_of,cell_fn,emit,*,city='spb'):
    _,resolution,_,_=city_scope(city)
    geo=Geometry(geom,geometry_sha,city=city)
    if not start<end or not start<=as_of:raise ValueError('invalid snapshot time')
    emit({'kind':'header','status':'label_free_snapshot','city':city,'start':start.isoformat(),'end_exclusive':end.isoformat(),
          'as_of':as_of.isoformat(),'scope_geometry_sha256':geometry_sha,'h3_resolution':resolution})
    counts=Counter()
    for run,a,b,n,journal_sha,qualified in completed_runs(root,start,end,as_of,city):
        if not qualified:
            counts['unqualified_positive_run_records']+=n;continue
        relative=batch_ref(run,city);path=safe_file(root,relative,city);raw=read_stable(path)
        file_sha=digest(raw);lines=raw.splitlines();counted=0;rows=[]
        for index,line in enumerate(lines,1):
            if not line.strip():continue
            counted+=1
            try:r=selected_json(line,FEATURE_KEYS)
            except (ValueError,UnicodeDecodeError):counts['malformed_record']+=1;continue
            projected,reason=extract_row(r,geo,start,end,as_of,a,b,'yandex',cell_fn)
            if projected is None:counts[reason]+=1;continue
            rows.append({'kind':'candidate','batch_path':relative,'batch_sha256':file_sha,'line':index,'row_sha256':digest(line),**projected})
        if counted!=n:raise ValueError('completed accepted count differs from immutable batch length')
        emit({'kind':'batch_receipt','batch_path':relative,'batch_sha256':file_sha,'run':run,'run_started_at':a.isoformat(),
              'run_finished_at':b.isoformat(),'accepted_records':n,'journal_line_sha256':journal_sha})
        counts['native_accepted_records']+=n;counts['candidate_records']+=len(rows)
        for row in rows:emit(row)
    emit({'kind':'footer','counts':dict(counts)})


def extract_labels(root,plan,now,emit):
    # The local coordinator must first verify fixed manifest, both predictions,
    # sufficient independent coverage, exact selected receipt identities and
    # freeze artifacts. This mode is never called for daily checks.
    city=plan.get('city');city_scope(city)
    end=instant(plan.get('end_exclusive'));start=instant(plan.get('start'))
    if not start or not end or not start<end<=now or plan.get('qualified') is not True or plan.get('purpose')!='private_research' or plan.get('release_qualified') is not False:
        raise ValueError('qualified closed prospective window required')
    if not all(SHA.fullmatch(str(plan.get(k) or '')) for k in ('manifest_sha256','cohort_sha256','predictions_sha256','receipt_sha256')):
        raise ValueError('local preflight receipt hashes missing')
    records=plan.get('records',[])
    if len(records)<2500 or len({(r.get('source'),r.get('offer_id')) for r in records})!=len(records):raise ValueError('minimum unique label-plan identities not met')
    grouped=defaultdict(list)
    for r in records:
        if r.get('city',city)!=city or r.get('source')!='yandex' or not SHA.fullmatch(str(r.get('batch_sha256') or '')) or not SHA.fullmatch(str(r.get('row_sha256') or '')) or not isinstance(r.get('line'),int) or r['line']<1:
            raise ValueError('invalid provenance in qualified label plan')
        grouped[r['batch_path']].append(r)
    # Verify all batch bytes, identity and capture stamps before decoding any price.
    prepared=[]
    for rel,items in grouped.items():
        raw=read_stable(safe_file(root,rel,city)); lines=raw.splitlines();file_sha=digest(raw)
        for r in items:
            if r['batch_sha256']!=file_sha or r['line']>len(lines):raise ValueError('batch changed after cohort receipt')
            line=lines[r['line']-1]
            if digest(line)!=r['row_sha256']:raise ValueError('record changed after cohort receipt')
            identity=selected_json(line,IDENTITY);ts=instant(identity.get('parsed_at'))
            if identity.get('city')!=city or identity.get('source')!=r['source'] or identity.get('offer_id')!=r['offer_id'] or not ts or ts!=instant(r['captured_at']) or not start<=ts<end:
                raise ValueError('label identity/time mismatch')
            prepared.append((r,line))
    values=[]
    for r,line in prepared:
        val=selected_json(line,{'price'}).get('price');price=numbers(val)
        if price is None or isinstance(val,bool) or price<=0:raise ValueError('nonpositive or malformed original captured asking price')
        values.append({'city':city,'source':r['source'],'offer_id':r['offer_id'],'actual_price':price})
    for value in values:emit(value)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--mode',choices=('snapshot','labels'),required=True)
    p.add_argument('--city',choices=tuple(CITY_SCOPES));p.add_argument('--data-root',type=Path,required=True);p.add_argument('--geometry',type=Path);p.add_argument('--geometry-sha256');p.add_argument('--start');p.add_argument('--end-exclusive');p.add_argument('--as-of')
    a=p.parse_args();now=datetime.now(timezone.utc)
    def emit(obj):print(json.dumps(obj,ensure_ascii=False,separators=(',',':'),allow_nan=False))
    if a.mode=='labels':
        plan=json.load(sys.stdin)
        if a.city and a.city!=plan.get('city'):p.error('label plan city mismatch')
        extract_labels(a.data_root,plan,now,emit)
    else:
        import h3
        begin,end,as_of=map(instant,(a.start,a.end_exclusive,a.as_of))
        if not all((begin,end,as_of)) or as_of>now or not a.geometry or not SHA.fullmatch(str(a.geometry_sha256 or '')):p.error('explicit nonfuture snapshot cutoff and geometry SHA required')
        snapshot(a.data_root,a.geometry,a.geometry_sha256,begin,end,as_of,h3.latlng_to_cell,emit,city=a.city or 'spb')

if __name__=='__main__':main()
