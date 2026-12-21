from pathlib import Path
import json
import shutil
import tempfile
import unittest

from verify_locations import Districts, Ring, verify
from publish_frontend import prepare, publish, sha

REPO = Path(__file__).resolve().parents[2]
BOUNDARIES = REPO / 'ml_service/api/district_boundaries'
LOCATIONS = REPO / 'web/public/locations'
PRESETS = REPO / 'web/src/data/city-presets.json'


def polygon(x0, y0, x1, y1):
    return [[x0,y0],[x1,y0],[x1,y1],[x0,y1],[x0,y0]]


def district(id_, ring, holes=()):
    return {'id': id_, 'geometry': {'type': 'Polygon','coordinates':[ring, *holes]}}


class LocationVerification(unittest.TestCase):
    def test_strict_boundary_hole_overlap_and_neighbor(self):
        checker = Districts({'type':'FeatureCollection','city':'fixture','features':[
            district('one', polygon(0,0,2,2), [polygon(.5,.5,1,1)]),
            district('two', polygon(1.5,0,3,2)),
        ]},'fixture',2)
        for x,y,reason in (
            (.25,.25,None), (2.5,1,None), (-.01,1,'outside'),
            (.75,.75,'outside'), (.5,.75,'boundary'), (0,0,'boundary'),
            (1,0,'boundary'), (1.75,1,'overlap'),
            (1e-8,1,None), (-1e-8,1,'outside'),
        ):
            with self.subTest(x=x,y=y):
                self.assertEqual(checker.reason(x,y),reason)

    def test_real_source_has_all_cities_and_verified_presets(self):
        records = verify(BOUNDARIES, LOCATIONS, PRESETS)
        self.assertEqual(set(records), {'moscow','spb','saratov'})
        # The location snapshot is allowed to grow, not regress to tiny/missing data.
        self.assertGreaterEqual(records['moscow']['count'], 9070)
        self.assertGreaterEqual(records['spb']['count'], 5746)
        self.assertGreaterEqual(records['saratov']['count'], 1672)

    def test_tampered_bundle_and_release_are_refused(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d); dist=base/'dist'; release=base/'release';root=base/'web'
            dist.mkdir();release.mkdir();root.mkdir()
            shutil.copytree(LOCATIONS, dist/'locations')
            shutil.copytree(BOUNDARIES, release/'district_boundaries')
            (dist/'index.html').write_text('new')
            (root/'index.html').write_text('old')
            target=dist/'locations/moscow.json'
            # The Dubna Tverskaya address must not be accepted by city scope,
            # even if a forged release manifest has matching new hashes.
            rows=json.loads(target.read_text())
            rows.append(['Дубна, Тверская улица, 1',56.736,37.167,'address'])
            target.write_text(json.dumps(rows,ensure_ascii=False))
            (release/'SHA256SUMS.json').write_text(json.dumps(prepare(dist)))
            with self.assertRaisesRegex(ValueError,'moscow'):
                publish(root,dist,release,sha(root/'index.html'))
            self.assertEqual((root/'index.html').read_text(),'old')
            # A different valid in-city file must still fail source-byte identity.
            rows.pop()
            rows.append(['Москва, условный тест',55.7642,37.6056,'area'])
            target.write_text(json.dumps(rows,ensure_ascii=False))
            with self.assertRaisesRegex(ValueError,'differs'):
                verify(BOUNDARIES,dist/'locations',identical_to=LOCATIONS)
            target.unlink()
            with self.assertRaisesRegex(ValueError,'missing'):
                verify(BOUNDARIES,dist/'locations')

    def test_edge_of_actual_district_is_not_silently_admitted(self):
        raw=json.loads((BOUNDARIES/'moscow.geojson').read_text())
        checker=Districts(raw,'moscow',132)
        geometry=raw['features'][0]['geometry']
        ring=geometry['coordinates'][0] if geometry['type']=='Polygon' else geometry['coordinates'][0][0]
        self.assertEqual(checker.reason(*ring[0]),'boundary')
        self.assertEqual(checker.reason(37.167,56.736),'outside')


if __name__ == '__main__':
    unittest.main()
