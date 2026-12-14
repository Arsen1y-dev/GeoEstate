import hashlib
import importlib.util
import json
from pathlib import Path
import unittest

BOUNDARIES = Path(__file__).parents[1] / 'ml_service/api/district_boundaries'
loader = importlib.util.spec_from_file_location('engels_native', BOUNDARIES / 'engels_native.py')
native = importlib.util.module_from_spec(loader)
loader.loader.exec_module(native)


class EngelsNativeTest(unittest.TestCase):
    def test_pinned_artifact_scope_and_area(self):
        blob = (BOUNDARIES / 'engels-city.msk64.json').read_bytes()
        self.assertEqual(hashlib.sha256(blob).hexdigest(),
                         '8e288ddfacf5d21ba363146be2681d0606c7ffe0e0049e77c35b9ff485156eb7')
        data = json.loads(blob)
        self.assertEqual(data['source_pages'], [3, 478])
        self.assertEqual(data['status'], 'exact_source_crs_not_wgs84')
        self.assertEqual(data['crs'], 'МСК-64 зона 2')
        rings = data['rings']
        self.assertEqual(len(rings), 63)
        self.assertEqual({row['part'] for row in rings}, set(range(1, 54)))
        self.assertEqual(sum(len(row['vertices']) for row in rings), 12_548)
        self.assertEqual(sum(row['depth'] % 2 for row in rings), 10)
        areas = []
        for i, row in enumerate(rings):
            points = row['vertices']
            self.assertEqual(points[0], points[-1])
            if row['parent'] is not None:
                self.assertLess(row['parent'], i)
                parent = rings[row['parent']]
                self.assertEqual(row['depth'], parent['depth'] + 1)
                self.assertTrue(native.contains(parent['vertices'], *points[0][1:]))
            areas.append(abs(native.signed_area(points)) * (-1 if row['depth'] % 2 else 1))
        self.assertAlmostEqual(sum(areas), 81_920_874.0562, places=3)

    def test_rejects_replaced_or_partial_source(self):
        with self.assertRaisesRegex(ValueError, 'pinned official appendix'):
            native.verify_pdf(b'%PDF-other')
        with self.assertRaisesRegex(ValueError, 'complete approved ZIP'):
            native.unpack_member(b'PK\3\4')

    def test_rejects_municipality_or_missing_pages(self):
        with self.assertRaisesRegex(ValueError, 'page boundaries'):
            native.artifact('Граница населенного пункта – город Энгельс')
        with self.assertRaisesRegex(ValueError, 'wrong settlement'):
            native.artifact('---PAGE 3---\nЭнгельсский муниципальный район\n---PAGE 479---')

    def test_reads_only_the_requested_scope(self):
        text = ('---PAGE 3---\nГраница населенного пункта – город Энгельс\nСистема координат МСК-64, зона 2\n'
                '81920874 ± 31679\n---PAGE 479---\n')
        rows = '1 - - 496175.15 2308982.14 Картометрический\n'
        fake_other_settlement = ''.join(f'Часть N {i}\n{rows}' for i in range(1, 54))
        with self.assertRaisesRegex(ValueError, 'expected 53 distinct official parts'):
            native.artifact(text + fake_other_settlement)
