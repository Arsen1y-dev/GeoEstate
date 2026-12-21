"""Private GAR ↔ public OSM address-footprint review. Never an official boundary.

Input: checksum-pinned GAR index, exact OBJECTID→GUID crosswalk from pinned
FNS XML, minimal archive house counts/points, and raw public OSM map tiles.
Output: conservative research candidates with attribution and conflicts. The
output intentionally cannot satisfy the production official-boundary manifest.
"""
from __future__ import annotations
import argparse,collections,hashlib,json,math,re,unicodedata
from datetime import datetime,timezone
from pathlib import Path

GAR_SHA='896194b57fd46a5017952df7ce7760b352f0215bbc32ad50dc43b02f9710ecea'
KINDS={'ул':'ул','улица':'ул','пер':'пер','переулок':'пер','пр-кт':'пр-кт','проспект':'пр-кт',
       'проезд':'проезд','пр-д':'проезд','наб':'наб','набережная':'наб','б-р':'б-р','бульвар':'б-р',
       'пл':'пл','площадь':'пл','туп':'туп','тупик':'туп','ш':'ш','шоссе':'ш'}
EXTRA={'корпус':'корпус','корп':'корпус','к':'корпус','строение':'строение','стр':'строение','с':'строение'}
NUMBER=r'[0-9]+(?:[/\-][0-9]+)?[а-яa-z]?'
HOUSE=re.compile(rf'(?:(?:дом|д) )?({NUMBER})(?:[ ,]*(корпус|корп|к|строение|стр|с) ?({NUMBER}))?')
RESIDENTIAL={'apartments','residential','house','detached','semidetached_house','terrace','dormitory'}
EXPLICIT_CITY={'энгельс','г энгельс','город энгельс','энгельс г'}


def digest(raw):return hashlib.sha256(raw).hexdigest()
def normalize(s):return ' '.join(unicodedata.normalize('NFC',str(s)).casefold().replace('ё','е').replace('.',' ').split())

def address_key(street,number):
    if not isinstance(street,str) or not isinstance(number,str):return None
    words=normalize(street).split();nk=normalize(number)
    if len(words)<2:return None
    possible=set()
    if words[0] in KINDS:possible.add((KINDS[words[0]],' '.join(words[1:])))
    if words[-1] in KINDS:possible.add((KINDS[words[-1]],' '.join(words[:-1])))
    m=HOUSE.fullmatch(nk)
    if len(possible)!=1 or not m:return None
    main,suffix,extra=m.groups();return (*next(iter(possible)),main,EXTRA.get(suffix),extra)


def inside(point,ring):
    x,y=point;state=False
    for (a,b),(c,d) in zip(ring,ring[1:]):
        if (b>y)!=(d>y) and x<(c-a)*(y-b)/(d-b)+a:state=not state
    return state


def distance(point,ring):
    # shortest WGS84 local tangent distance to footprint (not centroid)
    if inside(point,ring):return 0.
    x,y=point;local=[((a-x)*111320*math.cos(math.radians(y)),(b-y)*111320) for a,b in ring]
    result=math.inf
    for (a,b),(c,d) in zip(local,local[1:]):
        dx,dy=c-a,d-b;t=max(0,min(1,-(a*dx+b*dy)/(dx*dx+dy*dy or 1)))
        result=min(result,math.hypot(a+t*dx,b+t*dy))
    return result


def orient(a,b,c):return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])

def segments_intersect(a,b,c,d):
    # True if nonadjacent segments cross or touch, including collinear overlap.
    eps=1e-14
    u,v,w,z=orient(a,b,c),orient(a,b,d),orient(c,d,a),orient(c,d,b)
    if (((u>eps and v<-eps) or (u<-eps and v>eps)) and ((w>eps and z<-eps) or (w<-eps and z>eps))):return True
    def touches(a,b,c,o):return abs(o)<=eps and min(a[0],b[0])-eps<=c[0]<=max(a[0],b[0])+eps and min(a[1],b[1])-eps<=c[1]<=max(a[1],b[1])+eps
    return touches(a,b,c,u) or touches(a,b,d,v) or touches(c,d,a,w) or touches(c,d,b,z)


def valid_ring(ring):
    if len(ring)<4 or len(ring)>500 or ring[0]!=ring[-1] or len(set(ring[:-1]))!=len(ring)-1:return False
    if any(not (math.isfinite(x) and math.isfinite(y) and 45.9<x<46.4 and 51.2<y<51.8) for x,y in ring):return False
    seg=list(zip(ring,ring[1:]))
    for i,(a,b) in enumerate(seg):
        for j in range(i+2,len(seg)):
            if i==0 and j==len(seg)-1:continue
            c,d=seg[j]
            if segments_intersect(a,b,c,d):return False
    # area in local projection; only normal-sized mapped buildings.
    mean_y=sum(p[1] for p in ring[:-1])/(len(ring)-1);x0,y0=ring[0]
    pts=[((x-x0)*111320*math.cos(math.radians(mean_y)),(y-y0)*111320) for x,y in ring]
    area=abs(sum(a*d-b*c for (a,b),(c,d) in zip(pts,pts[1:])))/2
    return 8<=area<=100000


def representative(ring):
    # Midpoint of widest interior interval across scanlines away from vertices.
    # This is not an entrance or unit point, and never an arbitrary centroid.
    ys=sorted(set(p[1] for p in ring));best=None
    for y in ((a+b)/2 for a,b in zip(ys,ys[1:])):
        xs=sorted(a+(c-a)*(y-b)/(d-b) for (a,b),(c,d) in zip(ring,ring[1:]) if (b>y)!=(d>y))
        for left,right in zip(xs[::2],xs[1::2]):
            width=right-left;point=((left+right)/2,y)
            if width>0 and (best is None or width>best[0]):best=(width,point)
    if best is None:return None
    p=(round(best[1][0],7),round(best[1][1],7))
    return p if inside(p,ring) else None


def load_gar(path,expected_sha=GAR_SHA):
    raw=Path(path).read_bytes()
    if digest(raw)!=expected_sha:raise ValueError('GAR registry checksum mismatch')
    obj=json.loads(raw);by_key=collections.defaultdict(list);by_guid={}
    if obj.get('city')!='engels' or obj.get('region')!='64' or obj.get('schema')!=1:raise ValueError('unexpected GAR registry')
    for r in obj['houses']:
        if len(r)!=8 or r[5] in by_guid:raise ValueError('duplicate/invalid house GUID')
        key=tuple(r[:5]);by_key[key].append(r[5]);by_guid[r[5]]=key
    return obj,by_key,by_guid


def load_osm(paths):
    ways={};nodes_by_addr=collections.defaultdict(list);related=collections.defaultdict(set);unvalidated=collections.defaultdict(set);conflict=set();sources=[];counts=collections.Counter()
    for path in paths:
        raw=Path(path).read_bytes();sha=digest(raw);d=json.loads(raw)
        if d.get('copyright')!='OpenStreetMap and contributors' or 'openstreetmap' not in str(d.get('generator','')).lower() or not d.get('license'):
            raise ValueError('unrecognized public OSM API source')
        sources.append({'file':Path(path).name,'sha256':sha,'bounds':d.get('bounds'),'license':d['license'],'generator':d['generator'],'element_count':len(d['elements'])})
        nodes={r['id']:(float(r['lon']),float(r['lat'])) for r in d['elements'] if r['type']=='node' and 'lon'in r and 'lat'in r}
        for r in d['elements']:
            t=r.get('tags',{});key=address_key(t.get('addr:street'),t.get('addr:housenumber'))
            if not key:continue
            city=t.get('addr:city');explicit=normalize(city) in EXPLICIT_CITY if city else False
            if city and not explicit:counts['contradictory_osm_locality']+=1;continue
            if t.get('addr:country') and normalize(t['addr:country']) not in {'ru','rus','рф','россия'}:counts['contradictory_osm_country']+=1;continue
            if r['type']=='node':
                if r['id'] in nodes:nodes_by_addr[key].append((r['id'],nodes[r['id']],explicit))
                continue
            if r['type']=='relation':related[key].add(r['id']);continue
            if r['type']!='way' or not t.get('building'):continue
            if r.get('version') is None or not r.get('timestamp'):counts['missing_osm_version']+=1;unvalidated[key].add(r['id']);continue
            try:ring=tuple(nodes[n] for n in r['nodes'])
            except (KeyError,TypeError):counts['missing_osm_nodes']+=1;unvalidated[key].add(r['id']);continue
            if not valid_ring(ring):counts['invalid_or_complex_footprint']+=1;unvalidated[key].add(r['id']);continue
            point=representative(ring)
            if point is None:counts['no_interior_point']+=1;unvalidated[key].add(r['id']);continue
            record={'way_id':r['id'],'key':key,'version':r['version'],'timestamp':r['timestamp'],'building':t['building'],
              'explicit_city':explicit,'ring':ring,'point':point,'source_sha256':sha}
            old=ways.get(r['id'])
            if old:
                if any(old[k]!=record[k] for k in ('key','version','timestamp','building','explicit_city','ring')):conflict.add(r['id'])
            else:ways[r['id']]=record
    by_key=collections.defaultdict(list)
    for wid,r in ways.items():
        if wid not in conflict:by_key[r['key']].append(r)
        else:unvalidated[r['key']].add(wid)
    counts['osm_way_version_conflicts']=len(conflict);counts['osm_valid_unique_address_ways']=sum(map(len,by_key.values()))
    # Same ID may lack geometry in one tile but be fully present in another;
    # only unresolved or conflicting distinct IDs remain a blocker.
    unresolved={k:{i for i in ids if i not in ways or i in conflict} for k,ids in unvalidated.items()}
    return by_key,nodes_by_addr,related,unresolved,counts,sources


def classify(h,gar_keys,gar_guid,ways,nodes,related,unvalidated=None):
    oid=str(h.get('gar_object_id') or '');guid=gar_guid.get(oid);key=gar_keys.get(guid)
    if key is None:return 'no_unique_gar_guid',None
    matches=ways.get(key,[])
    if not matches:return 'no_exact_osm_footprint',None
    if len(matches)!=1 or related.get(key) or (unvalidated or {}).get(key):return 'ambiguous_osm_address',None
    way=matches[0];ring=way['ring'];p=way['point']
    if any(distance(q,ring)>25 for _,q,_ in nodes.get(key,[])):return 'conflicting_osm_address_nodes',None
    if way['building'] not in RESIDENTIAL|{'yes'}:return 'nonresidential_osm_building',None
    coords=h.get('coords',[])
    if not coords:return 'missing_archive_coordinate_for_corroboration',None
    ds=[(round(distance((float(lon),float(lat)),ring),3),int(n)) for lat,lon,n in coords]
    aligned=sum(n for d,n in ds if d<=25); far=sum(n for d,n in ds if d>25)
    # OSM describes a house location; archive offers may carry a wrong map point.
    # Even if one candidate aligns, don't silently replace conflicting rows.
    if far and aligned:status='mixed_archive_coordinate_conflict'
    elif not aligned:status='archive_coordinate_disagrees'
    elif way['building']=='yes':status='generic_building_corroborated'
    elif way['explicit_city']:status='explicit_city_residential_corroborated'
    else:status='missing_city_tag_residential_corroborated'
    candidate={'gar_object_id':oid,'gar_house_guid':guid,'gar_key':list(key),'osm_way_id':way['way_id'],
               'osm_version':way['version'],'osm_timestamp':way['timestamp'],'osm_building':way['building'],
               'osm_explicit_city':way['explicit_city'],'osm_source_sha256':way['source_sha256'],
               'latitude':p[1],'longitude':p[0],'coordinate_source':'OSM building exterior interior representative point',
               'osm_reference':f'https://www.openstreetmap.org/way/{way["way_id"]}/history/{way["version"]}',
               'status':status,'archive_observations':h['rows'],'aligned_rows_within_25m':aligned,'far_rows':far,
               'distance_evidence_m':ds,'all_archive_points_within_1m':all(d<=1 for d,n in ds),
               'archive_observations_within_1m':sum(n for d,n in ds if d<=1),'inside_city_legal_verified':False,'release_eligible':False}
    return status,candidate


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--gar',required=True,type=Path);p.add_argument('--crosswalk',required=True,type=Path)
    p.add_argument('--archive',required=True,type=Path);p.add_argument('--osm',nargs='+',required=True,type=Path);p.add_argument('--out',required=True,type=Path);a=p.parse_args()
    registry,gar_by_key,gar_by_guid=load_gar(a.gar);crosswalk=json.loads(a.crosswalk.read_text());archive=json.loads(a.archive.read_text())
    # Exact street and house key must resolve to one and only one registry GUID.
    eligible_guid={g:k for g,k in gar_by_guid.items() if len(gar_by_key[k])==1}
    ways,nodes,related,unvalidated,osm_counts,sources=load_osm(a.osm);counts=collections.Counter();rowcounts=collections.Counter();review=[]
    for h in archive['houses']:
        label,c=classify(h,eligible_guid,crosswalk,ways,nodes,related,unvalidated);counts[label]+=1;rowcounts[label]+=h['rows']
        if c:review.append(c)
    result={'status':'research_only_no_official_boundary','city':'engels','verified_at':datetime.now(timezone.utc).isoformat(),
            'gar_registry_sha256':GAR_SHA,'gar_snapshot':registry['snapshot'],'gar_houses':len(gar_by_guid),
            'archive_observations':archive['archive_unique_ids'],'archive_houses':len(archive['houses']),
            'crosswalk_sha256':digest(a.crosswalk.read_bytes()),'archive_projection_sha256':digest(a.archive.read_bytes()),
            'counts_by_house':dict(counts),'counts_by_observation':dict(rowcounts),'osm_counts':dict(osm_counts),'osm_sources':sources,
            'attribution':'© OpenStreetMap contributors; ODbL https://www.openstreetmap.org/copyright',
            'legal_boundary_verified':False,'release_eligible_houses':0,'forecast_ready':False,'candidates':review}
    with a.out.open('x') as out:json.dump(result,out,ensure_ascii=False,indent=2)
    print(json.dumps({k:v for k,v in result.items() if k not in ('candidates','osm_sources')},ensure_ascii=False))
if __name__=='__main__':main()
