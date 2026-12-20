"""Private GAR-attested, historical-only Engels data merge. Never a deploy step."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
if __package__:
    from .verify import parse_address, url_identity
else:
    from verify import parse_address, url_identity
from parser.schema import describes_fractional_sale, describes_room_sale

FIELDS = ('city','locality','locality_evidence','source','offer_id','url','address',
          'area_total','rooms','floor','parsed_at','price','is_closed','observation_scope')
BULK = re.compile(
    r'(?:л[оё]том|пакетом|единым\s+лотом|цена)\s+(?:за\s+)?(?:все\s+|обе\s+)?'
    r'(?:несколько\s+квартир|[2-9]\s+квартир|две\s+квартиры|три\s+квартиры|объекты)|'
    r'(?:прода[её]тся|продаются|продам|продадим)\s+(?:сразу\s+)?(?:две|три|четыре|[2-9])\s+квартир|'
    r'(?:цена|стоимость)\s+(?:указана\s+)?(?:за\s+(?:кв\.?\s*м|м²|метр)|'
    r'является\s+первоначальным\s+взносом|за\s+первоначальный\s+взнос)|'
    r'(?:прода[её]тся|продаются|продам)\s+(?:лишь\s+|только\s+)?(?:дол[яию]|часть\s+квартиры)|'
    r'(?:на\s+торгах|с\s+аукциона|пут[её]м\s+аукциона)', re.I)
FLAT = re.compile(r'\b(?:квартир\w*|студи\w*)\b', re.I)
OTHER_TITLE = re.compile(r'\b(?:дол\w*|комнат[ау]|апартамент\w*|дом|гараж|участок|нежил\w+)\b',re.I)


def orig_key(row):
    return str(row.get('source')), str(row.get('offer_id')), str(row.get('parsed_at'))


def dt(s):
    try:
        x = datetime.fromisoformat(s.replace('Z','+00:00'))
        return x.astimezone(timezone.utc) if x.tzinfo else None
    except (ValueError,TypeError,AttributeError):
        return None


def number(s):
    try:
        x = Decimal(s)
        return x if x.is_finite() else None
    except (ArithmeticError,ValueError,TypeError):
        return None


def historical_status(row):
    when, last, closed = (dt(row.get(k)) for k in ('parsed_at','last_checked_at','closed_at'))
    if when is None or last is None or abs(when-last) > timedelta(seconds=60): return ''
    flag = row.get('is_closed','').lower()
    if flag == 'true' and closed == last: return 'true'
    if flag == 'false' and not row.get('closed_at'): return 'false'
    return ''


def selected(row, prior, link):
    if (orig_key(row) != orig_key(link) or orig_key(prior) != orig_key(row)
        or url_identity(row) != url_identity(prior)
        or url_identity(row) != orig_key(row)[:2]
        or not row.get('address') or row['address'] != prior.get('address')
        or not parse_address(row['address'])):
        return None,'identity_or_attested_address_conflict'
    title = row.get('title','')
    desc = row.get('description','')
    if (row.get('is_share','').lower() != 'false' or row.get('is_apartments','').lower() != 'false'
        or row.get('room_type') or not FLAT.search(title) or OTHER_TITLE.search(title)
        or any(describes_fractional_sale(t) or describes_room_sale(t) or BULK.search(t) for t in (title,desc))):
        return None,'non_whole_flat_or_ambiguous_sale'
    if row.get('deal_type','').lower() not in ('','альтернатива','переуступка'):
        return None,'unknown_sale_type'
    area, price, rooms, floor = [number(row.get(k)) for k in ('area_total','price','rooms','floor')]
    if (area is None or not 10<=area<=350 or price is None or not 500_000<=price<=150_000_000
        or not 15_000<=price/area<=650_000 or price != price.to_integral()
        or price != number(prior.get('price'))):
        return None,'invalid_or_conflicting_capture_price_area'
    if (rooms is None or not 0<=rooms<=15 or rooms != rooms.to_integral()
        or (rooms == 0 and row.get('is_studio','').lower() != 'true')):
        return None,'unknown_flat_scope'
    if floor is not None and (floor!=floor.to_integral() or floor<1 or floor>100): floor=None
    u=urlsplit(row['url'])
    # Identity was checked against original source; strip parameters/fragments.
    status=''
    if prior.get('is_closed') is True and row.get('is_closed','').lower() == 'true':
        # The source records an affirmative removal flag; no removal date is inferred.
        status='true'
    elif prior.get('is_closed') is False and historical_status(row) == 'false':
        # The extractor defaults False even for legacy captures with no check time.
        original = {k: str(prior.get(k) or '') for k in ('parsed_at','last_checked_at','closed_at')}
        original['is_closed']='false'
        if historical_status(original) == 'false':
            status='false'
    return dict(city='engels',locality='Энгельс',locality_evidence='gar_settlement',
                source=link['source'],offer_id=link['offer_id'],url=f'https://{u.netloc}{u.path}',
                address=row['address'],area_total=str(area),rooms=str(int(rooms)),
                floor='' if floor is None else str(int(floor)),parsed_at=row['parsed_at'],
                price=str(int(price)),is_closed=status,observation_scope='historical_only'),None


def build(attestations, reviewed_jsonl, source_csv, output):
    destination = output.resolve()
    for input_file in (reviewed_jsonl, source_csv):
        source_home = input_file.resolve().parent
        if destination.is_relative_to(source_home):
            raise ValueError('Keep the archive output outside the original source directory')
    allow={}
    for line in attestations.read_text().splitlines():
        a=json.loads(line)
        key=orig_key(a)
        if (key in allow or (a['city'],a['locality'],a['locality_evidence'],a['observed_status'])
            != ('engels','Энгельс','gar_settlement','historical_only') or not dt(key[2])):
            raise ValueError('Attestation invariant violated')
        allow[key]=a
    prior=defaultdict(list)
    with reviewed_jsonl.open() as f:
        for line in f:
            try: r=json.loads(line)
            except ValueError: continue
            key=orig_key(r)
            if key in allow:
                prior[key].append({k:r.get(k) for k in
                    ('source','offer_id','parsed_at','address','url','price','last_checked_at','closed_at','is_closed')})
    source=defaultdict(list)
    with source_csv.open(newline='') as f:
        for r in csv.DictReader(f):
            key=orig_key(r)
            if key in allow: source[key].append(r)
    counts=Counter(exact_attestations=len(allow))
    days=Counter()
    approved=[]
    for key, link in allow.items():
        if len(prior[key]) != 1 or len(source[key]) != 1:
            counts['not_exactly_one_original_pair']+=1
            continue
        r, reason=selected(source[key][0], prior[key][0], link)
        if r is None:
            counts[reason]+=1
            continue
        counts['accepted_capture_price']+=1
        counts[{'true':'explicitly_closed_at_capture','false':'not_marked_closed_at_capture',
                '':'undetermined_historical_status'}[r['is_closed']]]+=1
        days[(dt(r['parsed_at'])+timedelta(hours=4)).date().isoformat()]+=1
        approved.append(r)

    output.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd=os.open(output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(approved)
    return dict(counts=dict(counts),city_capture_days=dict(sorted(days.items())),
                input_attestation_sha=hashlib.sha256(attestations.read_bytes()).hexdigest(),
                output_sha=hashlib.sha256(output.read_bytes()).hexdigest())


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for x in ('attestations','reviewed-jsonl','source-csv','output'):
        p.add_argument('--'+x,type=Path,required=True)
    a=p.parse_args()
    print(json.dumps(build(a.attestations,a.reviewed_jsonl,a.source_csv,a.output),sort_keys=True))
