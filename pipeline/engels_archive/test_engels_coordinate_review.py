import json,tempfile,unittest,hashlib
from pathlib import Path
import engels_coordinate_review as c
from engels_gar_crosswalk import resolve,sha_file

K=('ул','мира','10',None,None);P=(46.12,51.48);R=((46.1199,51.4799),(46.1201,51.4799),(46.1201,51.4801),(46.1199,51.4801),(46.1199,51.4799))

def way(**v):return {'way_id':1,'key':K,'version':2,'timestamp':'2026-12-01T00:00:00Z','building':'apartments','explicit_city':True,'ring':R,'point':P,'source_sha256':'a'*64,**v}

def house(coords=None):return {'gar_object_id':'123','rows':2,'coords':coords if coords is not None else [[51.48,46.12,2]]}

def classify(w=None,h=None,**kwargs):return c.classify(h or house(),{'g':K},{'123':'g'},{K:[w or way()]},kwargs.get('nodes',{}),kwargs.get('related',{}),kwargs.get('unvalidated',{}))

class ReviewTests(unittest.TestCase):
    def test_exact_address_kind_suffix(self):
        self.assertEqual(c.address_key('улица Мира','10'),K)
        self.assertEqual(c.address_key('Мира ул.','10'),K)
        self.assertEqual(c.address_key('улица Мира','10к2'),('ул','мира','10','корпус','2'))
        self.assertNotEqual(c.address_key('улица Мира','10/2'),c.address_key('улица Мира','10к2'))
        self.assertNotEqual(c.address_key('улица Мира','10А'),c.address_key('улица Мира','10A'))
        self.assertIsNone(c.address_key('Мира','10'));self.assertIsNone(c.address_key('улица Мира','10;12'))

    def test_polygon_inside_representative_and_distance(self):
        self.assertTrue(c.valid_ring(R));self.assertTrue(c.inside(c.representative(R),R));self.assertEqual(c.distance(P,R),0)
        self.assertGreater(c.distance((46.122,51.48),R),25)
        bow=(R[0],R[2],R[1],R[3],R[0]);self.assertFalse(c.valid_ring(bow))
        self.assertFalse(c.valid_ring(R[:-1]))

    def test_concave_interior_not_centroid(self):
        r=((46.12,51.48),(46.1203,51.48),(46.1203,51.4801),(46.1201,51.4801),(46.1201,51.4803),(46.12,51.4803),(46.12,51.48))
        self.assertTrue(c.valid_ring(r));self.assertTrue(c.inside(c.representative(r),r))

    def test_explicit_and_missing_city_research_only(self):
        label,r=classify();self.assertEqual(label,'explicit_city_residential_corroborated');self.assertFalse(r['inside_city_legal_verified']);self.assertFalse(r['release_eligible'])
        label,r=classify(way(explicit_city=False));self.assertEqual(label,'missing_city_tag_residential_corroborated');self.assertFalse(r['release_eligible'])
        self.assertEqual(classify(way(building='yes'))[0],'generic_building_corroborated')
        self.assertEqual(classify(way(building='retail'))[0],'nonresidential_osm_building')

    def test_conflict_never_auto_corrected(self):
        label,r=classify(h=house([[51.48,46.12,1],[51.48,46.13,1]]));self.assertEqual(label,'mixed_archive_coordinate_conflict');self.assertEqual(r['far_rows'],1);self.assertFalse(r['release_eligible'])
        self.assertEqual(classify(h=house([[51.48,46.13,2]]))[0],'archive_coordinate_disagrees')
        self.assertEqual(classify(nodes={K:[(100,(46.13,51.48),True)]})[0],'conflicting_osm_address_nodes')
        self.assertEqual(classify(related={K:{5}})[0],'ambiguous_osm_address');self.assertEqual(classify(unvalidated={K:{9}})[0],'ambiguous_osm_address')

    def test_ambiguous_distinct_ways_and_unknown_gar(self):
        label,r=c.classify(house(),{'g':K},{'123':'g'},{K:[way(),way(way_id=2)]},{},{})
        self.assertEqual(label,'ambiguous_osm_address');self.assertIsNone(r)
        self.assertEqual(c.classify(house(),{}, {},{}, {},{})[0],'no_unique_gar_guid')

    def test_xml_unique_active_guid_and_checksum(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'houses.xml';p.write_text('<HOUSES><HOUSE OBJECTID="1" OBJECTGUID="old" ISACTIVE="0" ISACTUAL="0"/><HOUSE OBJECTID="1" OBJECTGUID="g" ISACTIVE="1" ISACTUAL="1"/><HOUSE OBJECTID="2" OBJECTGUID="x" ISACTIVE="1" ISACTUAL="1"/><HOUSE OBJECTID="2" OBJECTGUID="y" ISACTIVE="1" ISACTUAL="1"/></HOUSES>')
            self.assertEqual(resolve(p,sha_file(p),{'1','2'},{'old','g','x','y'}),{'1':'g'})
            with self.assertRaises(ValueError):resolve(p,'bad',{'1'},{'g'})

    def test_gar_registry_digest_and_duplicate(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'gar';p.write_text(json.dumps({'city':'engels','region':'64','schema':1,'houses':[list(K)+['g','2020','2070']]}))
            _,keys,guids=c.load_gar(p,c.digest(p.read_bytes()));self.assertEqual(keys[K],['g']);self.assertEqual(guids['g'],K)
            with self.assertRaises(ValueError):c.load_gar(p,'bad')

    def test_osm_genuine_schema_city_conflict_and_version(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'map.json';nodes=[{'type':'node','id':i,'lon':x,'lat':y} for i,(x,y) in enumerate(R[:-1],1)]
            w={'type':'way','id':20,'version':1,'timestamp':'2026-12-01T00:00:00Z','nodes':[1,2,3,4,1],'tags':{'building':'apartments','addr:street':'улица Мира','addr:housenumber':'10','addr:city':'Энгельс'}}
            wrong={**w,'id':21,'tags':{**w['tags'],'addr:city':'Саратов'}}
            p.write_text(json.dumps({'copyright':'OpenStreetMap and contributors','generator':'openstreetmap-cgimap','license':'https://opendatacommons.org/licenses/odbl/1-0/','elements':[*nodes,w,wrong]}))
            ways,_,_,_,counts,_=c.load_osm([p]);self.assertEqual(len(ways[K]),1);self.assertEqual(counts['contradictory_osm_locality'],1)
            q=Path(d)/'map2.json';q.write_text(p.read_text().replace('"version": 1','"version": 2'))
            ways,_,_,unvalidated,counts,_=c.load_osm([p,q]);self.assertEqual(counts['osm_way_version_conflicts'],1);self.assertEqual(unvalidated[K],{20})

if __name__=='__main__':unittest.main()
