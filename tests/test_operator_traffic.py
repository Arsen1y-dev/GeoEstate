import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from operator_panel.state import Inputs, _traffic, get_snapshot

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


def row(city='moscow', new=0, found=40, dups=40, stat='ok', at=None):
    return dict(city=city, source='yandex', status='completed', success=2,
                link_discovery=dict(attempted_at=(at or NOW-timedelta(minutes=40)).isoformat(),
                                    status=stat, new=new, found=found, duplicates=dups, deferred=0))


def event(hours, run, collection=(), actuality=()):
    at = NOW - timedelta(hours=hours)
    return at, dict(run=run, started_at=at.isoformat(), finished_at=at.isoformat(),
                    collection=list(collection), actuality=list(actuality))


class TrafficTests(unittest.TestCase):
    def test_windows_and_repeated_events(self):
        a = event(25, 'old')
        b = event(8, 'earlier', [row(new=5, found=6, dups=1, at=NOW-timedelta(hours=8))])
        c = event(.5, 'present', [row(), row('spb', new=4, found=4, dups=0)],
                  [dict(city='moscow', source='yandex', status='completed', checked=5,
                        confirmed_active=3, confirmed_removed=1, unknown=1)])
        d = event(.4, 'present', [row()], c[1]['actuality'])
        result = _traffic([a, b, c, d], NOW)
        m = result['moscow']
        self.assertEqual(m['reason'], 'all_known')
        self.assertEqual(m['windows']['6']['new_links'], 0)
        self.assertEqual(m['windows']['24']['new_links'], 5)
        self.assertEqual(m['windows']['6']['accepted_cards'], 2)
        self.assertEqual(m['windows']['6']['confirmed_rechecks'], 4)
        self.assertEqual(result['spb']['windows']['6']['new_links'], 4)
        self.assertIsNone(result['engels']['windows']['6']['new_links'])
        self.assertTrue(m['windows']['24']['journal_reaches_start'])

    def test_missing_and_failed_poll(self):
        a = event(.5, 'a', [row(new=7, found=7, dups=0)])
        b = event(.25, 'b', [row(stat='blocked', at=NOW-timedelta(minutes=20))])
        result = _traffic([a, b], NOW)['moscow']
        self.assertEqual(result['reason'], 'no_success')
        self.assertEqual(result['windows']['6']['new_links'], 7)
        self.assertEqual(result['windows']['6']['missing_links'], 1)
        self.assertFalse(result['windows']['6']['journal_reaches_start'])
        self.assertIsNotNone(result['last_success_at'])

    def test_no_candidates(self):
        result = _traffic([event(.5, 'r', [row(found=0, dups=0)])], NOW)
        self.assertEqual(result['moscow']['reason'], 'no_candidates')

    def test_snapshot_keeps_approved_file_separate(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            journal = root / 'runs.jsonl'
            _, cycle = event(.5, 'r', [row('engels', new=2, found=2, dups=0)])
            cycle['engels'] = dict(city='engels', source='approved_file', status='ok', success=99)
            journal.write_text(json.dumps(cycle)+'\n')
            result = get_snapshot(Inputs(journal, root/'access', root, root, root/'proc'), NOW)
            engels = result['cities'][-1]
            self.assertEqual(engels['approved_feed']['success'], 99)
            self.assertEqual(engels['traffic']['windows']['6']['accepted_cards'], 2)
            self.assertEqual(engels['traffic']['windows']['6']['new_links'], 2)
            self.assertIsNone(result['cities'][0]['traffic']['windows']['6']['new_links'])


if __name__ == '__main__':
    unittest.main()
