"""Resolve archive numeric GAR OBJECTID to one active actual GUID in pinned FNS XML."""
import argparse,collections,hashlib,json,xml.etree.ElementTree as ET
from pathlib import Path
from engels_coordinate_review import load_gar,GAR_SHA


def sha_file(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()


def resolve(xml,expected_sha,target,known_guids):
    if sha_file(xml)!=expected_sha:raise ValueError('FNS houses.xml checksum mismatch')
    matches=collections.defaultdict(set)
    with Path(xml).open('rb') as stream:
        for _,el in ET.iterparse(stream,events=('end',)):
            if el.tag=='HOUSE':
                a=el.attrib
                if a.get('OBJECTID') in target and a.get('ISACTIVE')=='1' and a.get('ISACTUAL')=='1' and a.get('OBJECTGUID') in known_guids:
                    matches[a['OBJECTID']].add(a['OBJECTGUID'])
            el.clear()
    return {k:next(iter(v)) for k,v in matches.items() if len(v)==1}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--gar',required=True,type=Path);p.add_argument('--houses-xml',required=True,type=Path);p.add_argument('--archive',required=True,type=Path);p.add_argument('--out',required=True,type=Path);a=p.parse_args()
    registry,_,guids=load_gar(a.gar);target={str(r['gar_object_id']) for r in json.loads(a.archive.read_text())['houses']}
    resolved=resolve(a.houses_xml,registry['source_sha256']['houses.xml'],target,guids)
    with a.out.open('x') as out:json.dump(resolved,out,ensure_ascii=False,indent=2)
    print(json.dumps({'target_house_ids':len(target),'unique_active_crosswalk':len(resolved),'unresolved':len(target-resolved.keys()),'registry_sha256':GAR_SHA,'houses_xml_sha256':registry['source_sha256']['houses.xml']},ensure_ascii=False))
if __name__=='__main__':main()
