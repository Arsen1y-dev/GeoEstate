from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from pipeline.airflow_ops.orchestration import data_quality as quality


NOW = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
CITIES = ('moscow', 'spb', 'saratov', 'engels')


def event(name='cycle', *, age=1, saved=2, checked=3, active=1, removed=1, unknown=1):
    ended = NOW - timedelta(hours=age)
    return {
        'run': name, 'started_at': (ended - timedelta(minutes=5)).isoformat(), 'finished_at': ended.isoformat(),
        'batch': 'must-not-leak/raw-archive-123',
        'collection': [{'city': city, 'source': 'yandex', 'status': 'completed', 'pending_before': 3,
                        'success': saved, 'errors': 0, 'closed_skipped': 0, 'out_of_region': 0} for city in CITIES],
        'actuality': [{'city': city, 'source': 'yandex', 'status': 'completed', 'selected': 3,
                       'checked': checked, 'confirmed_active': active, 'confirmed_removed': removed,
                       'unknown': unknown} for city in CITIES],
    }


class MonitoringQualityTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = Path(self.temp.name)
        (folder / 'input').mkdir()
        (folder / 'output').mkdir()
        self.journal = folder / 'input' / 'runs.jsonl'
        self.output = folder / 'output' / 'data-quality.json'

    def write(self, *rows, tail=b''):
        self.journal.write_bytes(b''.join(json.dumps(row).encode() + b'\n' for row in rows) + tail)

    def audit(self, **kwargs):
        return quality.audit(self.journal, now=NOW, **kwargs)

    def run_cli(self, output=None):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return quality.main(['--journal', str(self.journal), '--output', str(output or self.output), '--now', NOW.isoformat()])

    def test_completed_cycles_are_counted_and_unknown_is_not_confirmation(self):
        self.write(event())
        report = self.audit()
        self.assertEqual(report['status'], 'ok')
        self.assertEqual(report['journal']['monitoring_runs'], 1)
        self.assertEqual(report['freshness_hours'], 3)
        for city in CITIES:
            row = report['cities'][city]
            self.assertEqual(row['status'], 'ok')
            self.assertEqual(row['collection']['saved'], 2)
            self.assertEqual(row['actuality']['checked'], 3)
            self.assertEqual(row['actuality']['confirmed'], 2)
            self.assertEqual(row['actuality']['unknown_fraction'], .333333)
        self.assertNotIn('must-not-leak', json.dumps(report))
        self.assertNotIn('"run"', json.dumps(report))

    def test_three_city_history_does_not_fake_fourth_city_coverage(self):
        value = event()
        for stage in ('collection', 'actuality'):
            value[stage] = [row for row in value[stage] if row['city'] != 'engels']
        self.write(value)
        report = self.audit()
        self.assertEqual(report['status'], 'unhealthy')
        self.assertEqual(report['journal']['malformed_records'], 0)
        self.assertEqual(report['cities']['engels']['status'], 'unhealthy')
        self.assertIsNone(report['cities']['engels']['actuality']['checked'])
        self.assertEqual({issue['stage'] for issue in report['issues'] if issue.get('city') == 'engels'}, {'collection', 'actuality'})

    def test_empty_queue_is_explicitly_a_valid_zero_only_when_observed(self):
        value = event()
        value['collection'][0] = {'city': 'moscow', 'source': 'yandex', 'status': 'empty_queue', 'pending_before': 0}
        self.write(value)
        self.assertEqual(self.audit()['status'], 'ok')
        row = self.audit()['cities']['moscow']['collection']
        self.assertEqual(row['saved'], 0)
        self.assertEqual(row['latest_status'], 'empty_queue')
        self.assertIsNone(row['error_count'])
        self.assertIsNone(row['last_completed_save_at'])

    def test_stale_but_still_counted_in_report_window(self):
        self.write(event(age=4))
        report = self.audit()
        self.assertEqual(report['status'], 'unhealthy')
        self.assertEqual(report['journal']['monitoring_runs'], 1)
        self.assertEqual(report['cities']['spb']['actuality']['checked'], 3)
        self.assertTrue(all(entry['code'] == 'stale_activity' for entry in report['issues']))
        self.assertEqual(self.audit(freshness_hours=6)['status'], 'ok')

    def test_old_event_has_last_stamp_but_never_turns_missing_into_zero(self):
        self.write(event(age=28))
        report = self.audit()
        self.assertEqual(report['status'], 'unhealthy')
        self.assertEqual(report['journal']['monitoring_runs'], 0)
        self.assertIsNone(report['cities']['saratov']['actuality']['checked'])
        self.assertIsNone(report['cities']['saratov']['collection']['saved'])
        self.assertTrue(report['cities']['saratov']['actuality']['last_observed_at'])

    def test_unrelated_discovery_is_not_collected_data(self):
        value = event()
        self.write({key: value[key] for key in ('run', 'started_at', 'finished_at')} | {
            'kind': 'link_discovery', 'discovery': [{'city': city, 'status': 'ok', 'new': 24} for city in CITIES],
        })
        report = self.audit()
        self.assertEqual(report['status'], 'unhealthy')
        self.assertEqual(report['journal']['discovery_runs'], 1)
        self.assertTrue(any(x['code'] == 'no_recent_monitoring_runs' for x in report['issues']))
        self.assertIsNone(report['cities']['moscow']['collection']['saved'])

    def test_empty_or_missing_journal_never_reports_healthy_zero(self):
        missing = self.audit()
        self.assertEqual(missing['status'], 'error')
        self.assertEqual(missing['issues'], [{'code': 'journal_unavailable'}])
        self.assertEqual(self.run_cli(), 2)
        self.assertTrue(self.output.is_file())
        self.write()
        self.assertEqual(self.run_cli(), 1)
        content = json.loads(self.output.read_text())
        self.assertEqual(content['status'], 'unhealthy')
        self.assertIsNone(content['cities']['moscow']['actuality']['checked'])
        self.assertNotIn('must-not-leak', str(content))

    def test_all_unknown_counters_do_not_count_as_activity(self):
        self.write(event(checked=3, active=0, removed=0, unknown=3))
        report = self.audit()
        self.assertEqual(report['status'], 'unhealthy')
        self.assertEqual(report['cities']['moscow']['actuality']['unknown_fraction'], 1)
        self.assertTrue(all(x['code'] == 'no_completed_confirmation' for x in report['issues']))

    def test_one_unknown_only_batch_does_not_override_recent_confirmation(self):
        self.write(event('earlier', age=2), event('latest', age=1, active=0, removed=0, unknown=3))
        self.assertEqual(self.audit()['status'], 'ok')
        self.write(event('older', age=4), event('latest', age=1, active=0, removed=0, unknown=3))
        self.assertEqual(self.audit()['status'], 'unhealthy')

    def test_explicit_block_remains_visible_and_pauses_gate(self):
        blocked = event('blocked', age=.25)
        blocked['blocked_sources'] = ['yandex']
        blocked['collection'] = {'status': 'deferred_source_blocked'}
        blocked['actuality'][0].update(status='deferred_source_blocked', checked=0, confirmed_active=0, confirmed_removed=0, unknown=0)
        self.write(event('earlier'), blocked)
        report = self.audit()
        self.assertEqual(report['status'], 'unhealthy')
        self.assertEqual(report['journal']['runs_reporting_source_block'], 1)
        self.assertIn({'code': 'latest_stage_not_completed', 'stage': 'collection', 'observed_status': 'deferred_source_blocked'}, report['issues'])
        self.assertIn({'code': 'latest_city_stage_not_completed', 'city': 'moscow', 'stage': 'actuality',
                       'observed_status': 'deferred_source_blocked'}, report['issues'])
        self.write(event('earlier'), blocked, event('after', age=.1))
        self.assertEqual(self.audit()['status'], 'ok')

    def test_failed_or_skipped_exception_is_not_a_fake_healthy_outcome(self):
        partial = event('latest', age=.25)
        partial['actuality'] = [{'status': 'failed', 'error': 'do-not-include-private-path'}]
        self.write(event('previous'), partial)
        report = self.audit()
        self.assertEqual(report['status'], 'unhealthy')
        self.assertNotIn('do-not-include', json.dumps(report))
        partial['actuality'] = [{'city': 'saratov', 'status': 'skipped_locked'}]
        self.write(partial)
        report = self.audit()
        self.assertEqual(report['cities']['saratov']['actuality']['latest_status'], 'skipped_locked')
        self.assertIsNone(report['cities']['saratov']['actuality']['checked'])

    def test_tail_is_ignored_even_if_it_looks_like_valid_json(self):
        self.write(event(), tail=json.dumps(event('uncommitted', saved=17)).encode())
        report = self.audit()
        self.assertEqual(report['status'], 'ok')
        self.assertTrue(report['journal']['partial_tail_ignored'])
        self.assertEqual(report['cities']['moscow']['collection']['saved'], 2)
        self.assertEqual(report['journal']['monitoring_runs'], 1)

    def test_bad_rows_are_not_partially_counted(self):
        for bad in (None, False, '3', 3.0, -3, 5):
            row = event('malformed')
            row['actuality'][1]['checked'] = bad
            with self.subTest(bad=bad):
                self.write(event('healthy'), row)
                report = self.audit()
                self.assertEqual(report['status'], 'error')
                self.assertEqual(report['journal']['malformed_records'], 1)
                self.assertEqual(report['cities']['moscow']['collection']['saved'], 2)
        self.write(event(), tail=b'{broken JSON}\n')
        self.assertEqual(self.audit()['status'], 'error')

    def test_duplicate_rows_do_not_inflate_and_conflicting_replays_dont_win(self):
        value = event()
        self.write(value, value)
        report = self.audit()
        self.assertEqual(report['journal']['duplicate_runs_ignored'], 1)
        self.assertEqual(report['cities']['moscow']['collection']['saved'], 2)
        self.write(value, event(saved=8), value)
        report = self.audit()
        self.assertEqual(report['status'], 'error')
        self.assertEqual(report['journal']['conflicting_runs'], 1)
        self.assertIsNone(report['cities']['moscow']['collection']['saved'])

    def test_timezone_order_independent_of_append_order_and_future_rejected(self):
        newer = event('newer', age=.25)
        older = event('older', age=4)
        newer['finished_at'] = datetime.fromisoformat(newer['finished_at']).astimezone(timezone(timedelta(hours=4))).isoformat()
        self.write(newer, older)
        self.assertEqual(self.audit()['status'], 'ok')
        self.write(newer, event('future', age=-1))
        report = self.audit()
        self.assertEqual(report['status'], 'error')
        self.assertEqual(report['journal']['future_records'], 1)

    def test_cap_does_not_claim_window_was_observed(self):
        self.write(event())
        with patch.object(quality, 'MAX_JOURNAL_BYTES', 50):
            report = self.audit()
        self.assertEqual(report['status'], 'error')
        self.assertEqual(report['issues'], [{'code': 'journal_size_limit'}])
        self.assertFalse(report['journal']['file_read'])
        self.assertIsNone(report['cities']['spb']['actuality']['checked'])

    def test_report_is_atomic_and_never_alters_source_or_unknown_existing_target(self):
        self.write(event())
        source = self.journal.read_bytes()
        self.assertEqual(self.run_cli(), 0)
        self.assertEqual(self.journal.read_bytes(), source)
        self.assertEqual(self.run_cli(self.journal), 2)
        (self.output.parent / 'alias.json').symlink_to(self.journal)
        self.assertEqual(self.run_cli(self.output.parent / 'alias.json'), 2)
        alias = self.output.parent / 'hardlink.json'
        alias.hardlink_to(self.journal)
        self.assertEqual(self.run_cli(alias), 2)
        original_report = self.output.read_bytes()
        with patch.object(quality.os, 'replace', side_effect=OSError('fake disk error')):
            self.assertEqual(self.run_cli(), 2)
        self.assertEqual(self.output.read_bytes(), original_report)
        self.assertEqual({x.name for x in self.output.parent.iterdir()}, {'alias.json', 'hardlink.json', 'data-quality.json'})
        other = self.output.parent / 'unrelated.json'
        other.write_text('{"other":true}')
        self.assertEqual(self.run_cli(other), 2)
        self.assertEqual(other.read_text(), '{"other":true}')
        self.assertEqual(self.journal.read_bytes(), source)
