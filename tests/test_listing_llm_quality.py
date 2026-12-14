import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

p=Path(__file__).resolve().parents[1]/'tooling'/'listing_llm_quality.py'
spec=importlib.util.spec_from_file_location('listing_llm_quality',p)
qa=importlib.util.module_from_spec(spec); spec.loader.exec_module(qa)

class Contract(unittest.TestCase):
    def test_mask_and_fractions(self):
        t=qa.redact("Продам 1/2 доли квартиры, агент Иванов. +7-903-111-00-00, mail@secret.test https://secret.test/999 . Адрес ул. Секретная 88.")
        self.assertIn('доля_числом доли квартиры',t)
        for word in ('иванов','903','mail','secret','999','секретная','88','@'):
            self.assertNotIn(word,t)

    def test_time_and_source_crosspost_holdout(self):
        def row(id_, ds, street):
            return dict(source='yandex',offer_id=id_,parsed_at=f'{ds}T18:00:00Z',
                address=street,area_total=43,rooms=2,floor=2,title='Квартира',description='Продаётся вся квартира')
        with tempfile.TemporaryDirectory() as b:
            r=Path(b)/'input'
            qa.private_lines(r,[row('1','2026-11-17','тест дом 1'),row('2','2026-11-25','тест дом 1'),
                row('3','2026-11-27','тест дом 2'),row('4','2026-12-14','тест дом 3'),
                row('5','2026-11-25','тест дом 4')])
            out=Path(b)/'out'
            counts=qa.prepare([('saratov',r)],out,6)
            self.assertEqual(counts['cross_time_groups_excluded'],1)
            self.assertEqual(len(qa.load(out/'test-input.jsonl')),1)
            self.assertEqual(len(qa.load(out/'dev-input.jsonl')),0)
            for x in out.iterdir(): self.assertEqual(x.stat().st_mode & 0o777,0o600)

    def test_score_nulls_and_false_admissions(self):
        g=[{'sample_id':'0'*20},{'sample_id':'1'*20},{'sample_id':'2'*20},{'sample_id':'3'*20}]
        def labeled(x,n,re=None,**extra):return dict(x,label=n,**({'reason':re} if re else {}),**extra)
        with tempfile.TemporaryDirectory() as b:
            files=[Path(b)/str(i) for i in range(5)]
            qa.private_lines(files[0],g)
            qa.private_lines(files[1],[labeled(x,'whole_flat',stratum='routine_flat') for x in g])
            for i in (2,3):
                qa.private_lines(files[i],[labeled(g[0],'room','explicit_room'),
                   labeled(g[1],'unknown','insufficient'),labeled(g[2],'whole_flat','explicit_whole'),
                   labeled(g[3],None)])
            qa.private_lines(files[4],[labeled(g[0],'room'),labeled(g[1],'whole_flat'),labeled(g[2],'whole_flat'),labeled(g[3],'unknown')])
            report=qa.evaluate(*files)
            self.assertEqual(report['review']['paired_gold_n'],3)
            self.assertEqual(report['review']['annotation_missing'],1)
            self.assertEqual(report['llm']['false_whole_admissions'],1)
            self.assertEqual(report['rules_baseline']['false_whole_admissions'],2)
            self.assertEqual(report['paired_false_whole_disagreements']['llm_repaired'],1)
            self.assertEqual(report['llm']['share_recall'],None)

if __name__=='__main__': unittest.main()
