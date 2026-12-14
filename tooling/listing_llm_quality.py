"""Private, network-free archived listing QA. Prepare and score ONLY on VPS."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets

LABELS=('whole_flat','room','share','unknown')
REASONS={'explicit_whole','explicit_room','explicit_share','contradiction','insufficient','other_asset'}
DEV=('2026-11-17','2026-11-21')
TEST=('2026-11-25','2026-11-27')
SEED='geoestate-llm-qa-v1-2026-12-14'
PRODUCTION_FRACTION=re.compile(
 r'(?:^|[.!?\n])\s*(?:прода[её]тся|продаются|продам|продаю)\s+'
 r'(\d{1,4})\s*/\s*(\d{1,4})\s+дол(?:я|и|ю|ей)\b',re.I)
PRODUCTION_ROOM=re.compile(
 r'(?:^|[.!?\n])\s*(?:прода[её]тся|продаются|продам|прода[её]м|продаю)'
 r'(?:\s+в\s+центре\s+(?:города|района))?\s+'
 r'(?:комнат[ау]\b|(?:две|три|[23])\s+комнаты\s+в\s+(?:общежити\w*|коммунальн\w*\s+квартир\w*))',re.I)
CUE_SHARE=re.compile(r'\b(?:дол(?:я|и|ей|ю|ям|евая)|сособственник(?:и|ов)?|долев(?:ой|ая|ую))\b')
CUE_ROOM=re.compile(r'\b(?:комнат[ауеы]|коммунальн\w+|общежити\w+)\b')
ALLOW=frozenset('''
продаю продаем продаёт продается продаётся продаются продам продажа продаже продаваемая
квартира квартиру квартиры квартире квартир квартирой квартирный квартирная комнатная комнатной
однокомнатная двухкомнатная трехкомнатная трёхкомнатная четырехкомнатная
однушка двушка трешка трёшка студия студиям студию студии комнату комнате комната комнаты комнат
изолированная отдельная изолированные отдельные смежная смежные доля долю долей доли долям долевая
долевой долевую собственность собственности собственник собственника собственников
сособственник сособственники сособственников лицевой счет счета право права владение
вся всю целая целую целиком полностью один одна двух две три треть половина половину четверть часть
части каждому каждым продаваемого общая общего общей жилая жилой площадь площади квадратный квадратных
всего а и в на из для без не нет только тоже также есть или но по от до вместо вместе отдельно
отдельный отдельное свой своего своей каждому другой другая другое квартира жилой жилое общежитие
общежитии коммунальная коммунальную коммунальной коммуналка коммуналке коммунальный апартаменты
участок дом дома гараж гаража парковка кладовка помещение коммерческое нежилое
аренда аренду сдаю сдаётся сдаётся обмен обмена требуется куплю временно
предлагается предлагаю предложение лот лотом пакетом два несколько торги аукцион аукционе
ипотека прописка прописки регистрация проживание проживает выделена выделено выделенная
лицевая комната сосед соседей общие кухня кухней кухни санузел коридор
доля_числом число_комнат
'''.split())
PRIVATE_PATTERNS=re.compile(r'https?://\S+|www\.\S+|[^\s]+@[^\s]+|(?:\+?\d[ \-().]*){7,18}|'
                            r'\b(?:тел(?:ефон)?|звоните|пишите|контакты|адрес|улица|ул)\b[^.!?\n]*',re.I)
FRACTION=re.compile(r'(?<!\d)([1-9]\d?)/([1-9]\d?)(?=\s+дол)',re.I)
ROOM_NUM=re.compile(r'(?<!\d)[0-9][ -]?(?=комнат)',re.I)
TOKEN=re.compile(r'[а-яё_]+|[.!?;,:]|\S+',re.I)


def day(raw):
    try:
        dt=datetime.fromisoformat(raw.replace('Z','+00:00'))
        return dt.astimezone(timezone.utc).date().isoformat() if dt.tzinfo else ''
    except (AttributeError,ValueError):
        return ''


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def redact(s):
    if not isinstance(s,str): return ''
    s=PRIVATE_PATTERNS.sub(' … ',s.lower())
    s=FRACTION.sub(lambda m: ' доля_числом ' if int(m[1])<int(m[2]) else ' … ',s)
    s=ROOM_NUM.sub(' число_комнат ',s)
    tokens=[]
    for token in TOKEN.findall(s):
        val=token if token in ALLOW or token in '.!?;,: ' else '…'
        if val!='…' or not tokens or tokens[-1]!='…': tokens.append(val)
    # Select evidence-context windows without retaining any non-allowlisted text.
    anchors=[i for i,t in enumerate(tokens) if t in {'доля_числом','квартира','квартиру','квартиры','комната',
        'комнату','коммунальная','общежитие','общежитии','доля','долю','доли','долей','студия','студию','целиком'}]
    if len(tokens)>100:
        selected=set(range(18))
        for i in anchors[:12]: selected.update(range(max(0,i-5),min(len(tokens),i+6)))
        idx=sorted(selected)[:100]
        rendered=[]; prev=-1
        for i in idx:
            if i>prev+1 and rendered and rendered[-1]!='…': rendered.append('…')
            rendered.append(tokens[i]); prev=i
        tokens=rendered
    return ' '.join(tokens).strip('… .')


def baseline(row):
    title=str(row.get('title') or '')
    desc=str(row.get('description') or '')
    if row.get('is_share') is True or str(row.get('is_share')).lower() in {'1','true'}:
        return 'share'
    if any(0<int(a)<int(b) for a,b in PRODUCTION_FRACTION.findall(desc)):
        return 'share'
    if PRODUCTION_ROOM.search(desc) or PRODUCTION_ROOM.search(title):
        return 'room'
    if re.search(r'\b(?:квартир\w*|студи\w*)\b',title,re.I):
        return 'whole_flat'
    return 'unknown'


def normalize_group(s):
    return ' '.join(re.findall(r'\w+',str(s or '').lower().replace('ё','е')))


def group_key(row,city,source,offer):
    addr=normalize_group(row.get('address'))
    try:
        area=float(row.get('area_total')); rooms=int(row.get('rooms')); floor=int(row.get('floor'))
        if not (10<=area<=350 and 0<=rooms<=15 and 1<=floor<=100): raise ValueError()
    except (ValueError,TypeError,OverflowError):
        area=None
    # Group likely cross-portal repeats by building + floor + layout without
    # including target price. Incomplete geometry can only dedup listing IDs.
    if addr and area is not None:
        return 'flat:'+digest(f'{city}|{addr}|{area:.0f}|{rooms}|{floor}')
    return 'source:'+digest(f'{source}|{offer}')


def stratum(row,pred):
    if pred=='share': return 'weak_share'
    if pred=='room': return 'weak_room'
    t=str(row.get('title') or '').lower()
    d=str(row.get('description') or '').lower()
    if CUE_SHARE.search(t+' '+d): return 'share_cue_without_rule'
    if CUE_ROOM.search(t+' '+d) and re.search(r'\b(?:коммунальн|общежити)\w+',t+' '+d):
        return 'room_cue_without_rule'
    if pred=='whole_flat': return 'routine_flat'
    return 'non_admitted_or_empty'


def private_lines(path, rows):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:
        for x in rows: f.write(json.dumps(x,ensure_ascii=False,sort_keys=True)+'\n')


def prepare(archives,out,cap=40):
    if not 6 <= cap <= 90: raise ValueError('Sample cap per temporal split must be 6–90')
    groups=defaultdict(list)
    identities={}
    population=Counter()
    for city,path in archives:
        with path.open() as f:
            for line in f:
                try: r=json.loads(line)
                except ValueError: continue
                ds=day(r.get('parsed_at'))
                split='dev' if DEV[0]<=ds<DEV[1] else 'test' if TEST[0]<=ds<TEST[1] else None
                if not split: continue
                source=r.get('source')
                offer=str(r.get('offer_id',''))
                if source not in {'yandex','avito','cian'} or not offer.isascii() or not offer.isdecimal(): continue
                id_t=(source,offer)
                gp=group_key(r,city,source,offer)
                if id_t in identities: gp=identities[id_t]
                else: identities[id_t]=gp
                pred=baseline(r)
                bucket=stratum(r,pred)
                sample_text=(redact(r.get('title'))+' . '+redact(r.get('description'))).strip(' .')[:840]
                # No raw identities, names, prices, URLs or extracted attributes leave prep.
                groups[gp].append((split,city,source,bucket,ds,digest(source+':'+offer),sample_text,pred))
    eligible=defaultdict(list)
    for gp, members in groups.items():
        splits={m[0] for m in members}
        if len(splits)!=1:
            population['cross_time_groups_excluded']+=1
            continue
        # Earliest capture per potential unit group, stable tie break.
        chosen=min(members,key=lambda m:(m[4],m[5],digest(m[6])))
        split,city,source,bucket,ds,_,txt,pred=chosen
        eligible[(split,bucket)].append((gp,city,source,txt,pred))
    out.mkdir(mode=0o700,parents=False,exist_ok=False)
    secret=secrets.token_bytes(32)
    buckets=sorted({b for _,b in eligible})
    for split in ('dev','test'):
        chosen=[]
        cursors=defaultdict(int)
        strata={b:sorted(eligible[(split,b)],key=lambda p:digest(f'{SEED}|{split}|{b}|{p[0]}'))
                for b in buckets}
        # Round-robin across strata; deterministic balanced challenge, no population estimate.
        for _ in range(cap):
            progressed=False
            for b in buckets:
                if len(chosen)>=cap: break
                j=cursors[b]
                if j>=len(strata[b]): continue
                gp,city,source,txt,pred=strata[b][j]
                cursors[b]+=1; progressed=True
                sid=hmac.new(secret,f'{split}|{gp}'.encode(),'sha256').hexdigest()[:20]
                chosen.append((sid,txt,pred,b,city,source))
            if not progressed or len(chosen)>=cap: break
        chosen.sort(key=lambda t:digest(f'{SEED}|{split}|order|{t[0]}'))
        private_lines(out/f'{split}-input.jsonl',({'sample_id':k,'text':t} for k,t,*_ in chosen))
        private_lines(out/f'{split}-blind-labels.jsonl',({'sample_id':k,'label':None,'reason':None} for k,*_ in chosen))
        private_lines(out/f'{split}-withheld-baseline.jsonl',({'sample_id':k,'label':p,'stratum':b,'city':c,'source':s}
                                      for k,_,p,b,c,s in chosen))
        for b in buckets:
            population[f'{split}:eligible:{b}']=len(strata[b])
            population[f'{split}:sampled:{b}']=cursors[b]
    return dict(population)


def load(path, *, labels=False, annotation=False):
    all_rows={}
    with path.open() as f:
        for line in f:
            a=json.loads(line)
            sid=a.get('sample_id')
            if not isinstance(sid,str) or not re.fullmatch(r'[0-9a-f]{20}',sid) or sid in all_rows:
                raise ValueError('bad or duplicate anonymous sample id')
            if labels and a.get('label') not in LABELS:
                if not annotation or a.get('label') is not None: raise ValueError('invalid label')
            if annotation:
                reason=a.get('reason')
                if a.get('label') is not None:
                    compatible={'whole_flat':{'explicit_whole'},'room':{'explicit_room'},
                        'share':{'explicit_share'},'unknown':{'contradiction','insufficient','other_asset'}}
                    if reason not in compatible[a['label']]:
                        raise ValueError('annotation requires compatible evidence reason code')
            all_rows[sid]=a
    return all_rows


def tally(gold, pred):
    confusion={g:{x:0 for x in LABELS} for g in LABELS}
    for actual,labeled in zip(gold,pred,strict=True): confusion[actual][labeled]+=1
    n=len(gold)
    def ratio(a,b): return None if not b else round(a/b,6)
    proper=[x for x in LABELS if x!='unknown']
    assert len(pred)==n
    covered=sum(x!='unknown' for x in pred)
    correct=sum(confusion[x][x] for x in LABELS)
    risks=sum(confusion[x]['whole_flat'] for x in ('room','share','unknown'))
    risky_population=sum(sum(confusion[x].values()) for x in ('room','share','unknown'))
    return {'n':n,'confusion':confusion,'accuracy':ratio(correct,n),'coverage':ratio(covered,n),
        'selective_accuracy':ratio(sum(confusion[x][x] for x in proper),covered),
        'false_whole_admissions':risks,'non_whole_or_unresolved_n':risky_population,
        'false_whole_rate':ratio(risks,risky_population),
        'whole_flat_recall':ratio(confusion['whole_flat']['whole_flat'],sum(confusion['whole_flat'].values())),
        **{f'{x}_recall':ratio(confusion[x][x],sum(confusion[x].values())) for x in ('room','share')},
        'abstention_n':n-covered}


def evaluate(path, baseline_path, annot_a, annot_b, pred, adjudicated=None):
    rows=load(path)
    base=load(baseline_path,labels=True)
    a=load(annot_a,labels=True,annotation=True)
    b=load(annot_b,labels=True,annotation=True)
    p=load(pred,labels=True)
    # Strict exact ID set; missing predictions are runner failures, not silently dropped.
    if any(set(x)!=set(rows) for x in (base,a,b,p)): raise ValueError('incomplete or unexpected sample IDs')
    if any(set(x)!={'sample_id','label'} for x in p.values()):
        raise ValueError('prediction output must be canonical labels only')
    override=load(adjudicated,labels=True,annotation=True) if adjudicated else {}
    if set(override)-set(rows): raise ValueError('out-of-sample adjudication')
    gold,weak,llm,strata=[],[],[],[]
    status=Counter()
    for sid in sorted(rows):
        one,two=a[sid]['label'],b[sid]['label']
        if one is None or two is None:
            status['annotation_missing']+=1
            if sid in override: raise ValueError('adjudication cannot replace missing independent labels')
            continue
        if one!=two:
            status['review_disagreement']+=1
            if sid not in override or override[sid]['label'] is None:
                status['unresolved_excluded_from_comparison']+=1
                continue
            actual=override[sid]['label']
            status['disagreement_adjudicated']+=1
        else:
            if sid in override: raise ValueError('adjudication only accepts disagreement')
            actual=one
            status['independent_agreement']+=1
        gold.append(actual)
        weak.append(base[sid]['label'])
        llm.append(p[sid]['label'])
        strata.append(base[sid]['stratum'])
    status['sample_n']=len(rows)
    status['paired_gold_n']=len(gold)
    repaired=sum(g not in {'whole_flat'} and w=='whole_flat' and l!='whole_flat'
                 for g,w,l in zip(gold,weak,llm,strict=True))
    introduced=sum(g not in {'whole_flat'} and l=='whole_flat' and w!='whole_flat'
                 for g,w,l in zip(gold,weak,llm,strict=True))
    return {'review':dict(status),'gold_distribution':dict(Counter(gold)),
        'stratum_counts_in_gold':dict(Counter(strata)),'rules_baseline':tally(gold,weak),
        'llm':tally(gold,llm),'paired_false_whole_disagreements':{'llm_repaired':repaired,'llm_introduced':introduced},
        'inference_limit':'Challenge sample, not a population-wide estimate; null views excluded and counted.'}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='task',required=True)
    s=sub.add_parser('prepare')
    s.add_argument('--archive',action='append',required=True,help='city=private local historical details.jsonl')
    s.add_argument('--out',type=Path,required=True)
    s.add_argument('--cap',type=int,default=40,help='maximum rows per split (range 6–90)')
    m=sub.add_parser('score')
    for name in ('input','baseline','annot-a','annot-b','pred','adjudicated'):
        m.add_argument('--'+name,type=Path,required=name!='adjudicated')
    a=p.parse_args()
    if a.task=='prepare':
        args=[x.split('=',1) for x in a.archive]
        if any(len(x)!=2 or x[0] not in {'moscow','spb','saratov'} for x in args):
            raise ValueError('allowed fixed archive sources: moscow/spb/saratov')
        result=prepare([(c,Path(s)) for c,s in args],a.out,a.cap)
    else:
        result=evaluate(a.input,a.baseline,a.annot_a,a.annot_b,a.pred,a.adjudicated)
    print(json.dumps(result,sort_keys=True,ensure_ascii=False))


if __name__=='__main__': main()
