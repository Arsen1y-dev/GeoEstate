from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree as ET
from verify import parse_address, read_candidates, registry_index, report

NOW=date(2026,12,10)
FIRST=date(2026,11,17)
LAST=date(2026,11,26)
NORM=('ул','советская','10',None,None)
KORP=('ул','советская','10','корпус','1')
NEW=('ул','советская','11',None,None)
DUP=('ул','советская','12',None,None)
BAD=('ул','советская','13',None,None)
GARAGE=('ул','советская','14',None,None)


def write(p,tag,items):
    root=ET.Element('ROOT')
    for it in items:
        ET.SubElement(root,tag,
            dict(STARTDATE='2020-01-01',ENDDATE='2079-06-06',ISACTIVE='1',ISACTUAL='1') | it)
    ET.ElementTree(root).write(p,encoding='utf-8')


class Contract(unittest.TestCase):
    def test_exact_address(self):
        for value in ('Энгельс, Советская ул., д.10', 'Саратовская область, г. Энгельс, улица Советская, 10'):
            self.assertEqual(parse_address(value),NORM)
        for value in ('Энгельс, Советская ул., 10 к. 1','Энгельс, Советская ул., 10к1'):
            self.assertEqual(parse_address(value),KORP)
        self.assertIsNone(parse_address('Энгельсский район, Советская улица, 10'))
        self.assertIsNone(parse_address('Саратов, Энгельс, Советская улица, 10'))
        self.assertEqual(parse_address('Энгельс, улица Советская, 10, квартира 81'),())
        self.assertEqual(parse_address('Энгельс, Советская, 10'),())

    def test_active_city_hierarchy_and_exact_house(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d)
            a,b,c=(base/x for x in ('a.xml','b.xml','c.xml'))
            write(a,'OBJECT',[dict(OBJECTID='city',TYPENAME='г.',NAME='Энгельс'),
             dict(OBJECTID='street',TYPENAME='ул.',NAME='Советская'),
             dict(OBJECTID='neighbor',TYPENAME='поселок',NAME='Соседний'),
             dict(OBJECTID='otherstreet',TYPENAME='ул.',NAME='Советская'),
             dict(OBJECTID='municipal',TYPENAME='г.п.',NAME='Энгельс')])
            def rel(parent,oid,path,**kw):
                return dict(PARENTOBJID=parent,OBJECTID=oid,PATH=path,REGIONCODE='64')|kw
            write(b,'ITEM',[rel('region','city','region.city'),
              rel('city','street','region.city.street'),
              rel('city','neighbor','region.city.neighbor'),
              rel('neighbor','otherstreet','region.city.neighbor.otherstreet'),
              rel('street','a','region.city.street.a'),rel('street','b','region.city.street.b'),
              rel('street','c','region.city.street.c',STARTDATE='2026-12-01'),
              rel('street','d1','region.city.street.d1'),rel('street','d2','region.city.street.d2'),
              rel('street','x','region.city.street.x',ISACTIVE='0'),
              rel('otherstreet','y','region.city.neighbor.otherstreet.y'),
              rel('street','g','region.city.street.g')])
            def house(oid,number,**attrs):
                return dict(OBJECTID=oid,HOUSENUM=number,HOUSETYPE='2')|attrs
            write(c,'HOUSE',[house('a','10'),house('b','10',ADDTYPE1='1',ADDNUM1='1'),
              house('c','11'),house('d1','12'),house('d2','12'),house('x','13'),house('y','13'),
              house('g','14',HOUSETYPE='4')])
            hits,amb=registry_index(a,b,c,NOW,{NORM,KORP,NEW,DUP,BAD,GARAGE},{'1':'корпус'},{'2'})
            self.assertEqual(len(hits[NORM]),1)
            self.assertEqual(len(hits[KORP]),1)
            self.assertEqual(len(hits[DUP]),2)
            self.assertNotIn(BAD,hits)
            self.assertNotIn(GARAGE,hits)

            src=base/'offers'
            def offer(id_,address,**attrs):
                return dict(source='yandex',offer_id=id_,url=f'https://realty.yandex.ru/offer/{id_}/',
                            address=address,parsed_at='2026-11-20T12:00:00+00:00',
                            latitude=50,longitude=40,description='never persist this')|attrs
            raw=[offer('1','Энгельс, Советская ул., 10'),
                 offer('2','Энгельс, Советская ул., 11'),
                 offer('3','Энгельс, Советская ул., 12'),
                 offer('4','Энгельс, Советская ул., 13'),
                 offer('5','Энгельс, Советская ул., 10',url='https://invalid.test/offer/5/'),
                 offer('6','Энгельс, Советская ул., 10'),
                 offer('6','Саратов, Тестовая улица, 100')]
            src.write_text(''.join(json.dumps(x,ensure_ascii=False)+'\n' for x in raw))
            r,i,n=read_candidates(src,FIRST,LAST)
            dest=base/'review.jsonl'
            result=report(r,i,n,hits,amb,dest)['counts']
            self.assertEqual(result['verified_registry_identities'],1)
            self.assertEqual(result['registry_version_postdates_observation'],1)
            self.assertEqual(result['unparsed_or_conflicting_address'],1)
            self.assertEqual(result['ambiguous_registry_house'],1)
            self.assertEqual(result['identity_rejected_rows'],1)
            self.assertEqual(dest.stat().st_mode & 0o777,0o600)
            record=json.loads(dest.read_text())
            self.assertEqual(set(record),{'source','offer_id','city','locality','locality_evidence','parsed_at','observed_status'})
            self.assertEqual(record['city'],'engels')
            with self.assertRaises(FileExistsError): report(r,i,n,hits,amb,dest)


if __name__ == '__main__': unittest.main()
