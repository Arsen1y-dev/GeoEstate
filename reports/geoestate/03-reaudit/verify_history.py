"""Independent aggregation of the normalized, digest-validated historical price events.
Runs off VPS without importing GeoEstate API or aggregation code."""
import datetime as dt, json, statistics, hashlib, collections, math, argparse
from pathlib import Path
from zoneinfo import ZoneInfo
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('snapshot_dir',type=Path,help='Private directory with city .index files and api-moscow-30.json')
parser.add_argument('--as-of',required=True,help='Timezone-aware timestamp of the API observation')
args=parser.parse_args()
P=args.snapshot_dir
as_of=dt.datetime.fromisoformat(args.as_of)
assert as_of.tzinfo is not None
api=json.loads((P/'api-moscow-30.json').read_text())
start,end=(dt.date.fromisoformat(api[x]) for x in ('start','end'))
for city in api['cities']:
 key=city['city']
 tz=ZoneInfo('Europe/Saratov' if key=='saratov' else 'Europe/Moscow')
 today=as_of.astimezone(tz).date()
 b=(P/(key+'.index')).read_bytes(); assert hashlib.sha256(b[32:]).digest()==b[:32]
 frames=b[32:].splitlines(); metadata=json.loads(frames[0])
 # A separate event-table/group-by algorithm: normalize to local day and choose latest admitted non-null price per listing/day.
 points={}; by_id=collections.defaultdict(list); by_day=collections.defaultdict(list)
 n=0
 for frame in frames[1:]:
  for source,id_,area,cell,captured,first,events,conflict in json.loads(frame):
   n+=1
   for stamp,(value,state) in events.items():
    if state!='observed' or value is None:continue
    stamp=dt.datetime.fromisoformat(stamp)
    day=stamp.astimezone(tz).date()
    if start<=day<=end and day<today:
     identity=source,id_,day
     candidate=(stamp,value,area)
     if identity not in points or points[identity][0]<stamp:points[identity]=candidate
 for (source,id_,day),(stamp,value,area) in sorted(points.items(),key=lambda x:x[0][2]):
  by_id[(source,id_)].append((day,value))
  by_day[day].append(value/area)
 changes=[100*(r[-1][1]-r[0][1])/r[0][1] for r in by_id.values() if len(r)>=2]
 day_pairs=collections.defaultdict(list)
 for rows in by_id.values():
  for (pday,price),(day,value) in zip(rows,rows[1:]):
   if day-pday==dt.timedelta(days=1):day_pairs[day].append(100*(value-price)/price)
 medians={k:statistics.median(v) for k,v in by_day.items() if len(v)>=3}
 def same(a,b):
  if a==b:return True
  return isinstance(a,(int,float)) and isinstance(b,(int,float)) and math.isclose(a,b,abs_tol=1e-10,rel_tol=1e-12)
 bad=[];checked=0; gaps=0
 for row in city['series']:
  day=dt.date.fromisoformat(row['day'])
  if row['partial_day']:
   assert day>=today
   continue
  if day>=today:raise AssertionError('missing partial_day')
  x={'count':len(by_day[day]),'median_ppm2':medians.get(day),
      'paired_previous_day_count':None if day==start else len(day_pairs[day]),
      'paired_previous_day_median_pct':statistics.median(day_pairs[day]) if day!=start and len(day_pairs[day])>=3 else None}
  if not x['count']:gaps+=1
  for k,v in x.items():
   checked+=1
   if not same(row.get(k),v):bad.append((str(day),k,row.get(k),v))
 headline=statistics.median(changes) if len(changes)>=3 else None
 if not same(headline,city['complete_paired_median_pct']):bad.append(('headline','median',city['complete_paired_median_pct'],headline))
 if len(changes)!=city['complete_paired_count']:bad.append(('headline','count',city['complete_paired_count'],len(changes)))
 d=min(medians);e=max(medians);composition=100*(medians[e]-medians[d])/medians[d]
 result=dict(city=key,rows=n,snapshot_sha256=hashlib.sha256(b).hexdigest(),window=[str(start),str(end)],full_day_points=len(points),paired_count=len(changes),paired_median_pct=headline,first_price_day=str(d),last_price_day=str(e),first_median=medians[d],last_median=medians[e],composition_pct=composition,full_gap_days=gaps,checks=checked+2,differences=bad)
 print(json.dumps(result,ensure_ascii=False))
 assert not bad, f"{key}: {len(bad)} differing aggregates; check source epoch before interpretation"
