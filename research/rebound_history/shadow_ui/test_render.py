"""Synthetic-only checks for the private output adapter."""
import json
from pathlib import Path
import tempfile
import unittest

from render import MODE, SIGNALS, STUDY_ID, dataset, digest, render

DAY = '2025-04-15'


def write(path, record):
    raw = (json.dumps(record, sort_keys=True) + '\n').encode()
    path.write_bytes(raw)
    return digest(raw)


def fixture(directory, previous=None):
    directory.mkdir()
    day = {'date': DAY, 'open': 98, 'high': 102, 'low': 97, 'close': 100, 'turnover': 2000,
           'margin_100m': None if previous is None else 12, 'margin_status': 'MISSING_SOURCE',
           'foreign_net_100m': None, 'foreign_futures_net_short': 8, 'sources': {}}
    scope = {'mode': MODE, 'study_id': STUDY_ID, 'formal_eligible': False, 'formal_sample_count': 0,
             'pit_count': 0}
    calendar_hash = write(directory / 'calendar.json', {DAY: {'state': 'SESSION'}})
    warm_hash = write(directory / 'warmup.json', {**scope, 'as_of_date': DAY, 'independent_time': False,
        'formal_samples': 0, 'calendar_sha256': calendar_hash, 'historical_chip_revisions': [],
        'observed_sources': {}, 'sessions': [day] * 120})
    counts = [3, 6, 6] if previous is None else [3, 8, 4]
    states = ['TRUE'] * counts[0] + ['FALSE'] * counts[1] + ['UNKNOWN'] * counts[2]
    signals = [{'key': key, 'label': key, 'threshold': '<= safe', 'observed': i,
                'state': state, 'trigger': {'TRUE': True, 'FALSE': False, 'UNKNOWN': None}[state]}
               for i, (key, state) in enumerate(zip(sorted(SIGNALS), states))]
    decisions = {**scope, 'date': DAY, 'next_session': '2025-04-16', 'close': 100,
                 'observed_sources': {}, 'margin_status': 'MISSING_SOURCE',
                 'cash_status': 'NO_APPROVED_SOURCE', 'warmup_coverage': {'prices': 120, 'futures': 120, 'cash': 0, 'margin': 0},
                 'calendar_sha256': calendar_hash, 'warmup_sha256': warm_hash,
                 'counts': dict(zip(('TRUE', 'FALSE', 'UNKNOWN'), counts)), 'signals': signals,
                 'outcomes': [{'h': h, 'status': 'PENDING', 'percent': None} for h in (1, 3, 5, 10, 20, 40, 60)],
                 'as_of_utc': '2025-04-15T08:00:00Z' if previous is None else '2025-04-15T23:00:00Z',
                 'decision_cutoff_utc': '2025-04-15T09:00:00Z', 'previous_decision_sha256': previous,
                 'late_revision': previous is not None}
    return write(directory / 'shadow.json', decisions)


class ShadowUITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.first = self.root / 'original'
        self.second = self.root / 'revision'
        self.first_pin = fixture(self.first)
        self.second_pin = fixture(self.second, self.first_pin)

    def test_same_day_is_one_observation_and_two_versions(self):
        record = dataset([self.second, self.first, self.first], [])
        self.assertEqual(record['dates'], {DAY: [self.first_pin, self.second_pin]})
        self.assertEqual(record['versions'][self.first_pin]['counts']['UNKNOWN'], 6)
        self.assertEqual(record['versions'][self.second_pin]['counts']['UNKNOWN'], 4)

    def test_missing_parent_rejected(self):
        with self.assertRaisesRegex(ValueError, 'previous decision'):
            dataset([self.second], [])

    def test_unchanged_source_bytes_after_render(self):
        before = {f: f.read_bytes() for f in self.root.rglob('*.json')}
        html = render(dataset([self.first, self.second], [], reference_at='2025-04-16T10:00:00+08:00'))
        self.assertIn('shadow-data', html)
        self.assertIn('script-src', html)
        self.assertEqual({f: f.read_bytes() for f in self.root.rglob('*.json')}, before)

    def test_embedded_text_cannot_close_script_or_expand_template_tokens(self):
        record = dataset([self.first], [])
        record['versions'][self.first_pin]['signals'][0]['label'] = '</script><script>attack</script>{{CSS}}'
        html = render(record)
        self.assertNotIn('</script><script>attack', html)
        self.assertIn(r'\u003c/script\u003e', html)
        self.assertIn('{{CSS}}', html)

    def test_altered_warmup_rejected(self):
        with (self.first / 'warmup.json').open('ab') as handle:
            handle.write(b' ')
        with self.assertRaisesRegex(ValueError, 'warmup or calendar'):
            dataset([self.first], [])

    def test_unknown_cannot_be_rendered_as_false(self):
        path = self.first / 'shadow.json'
        record = json.loads(path.read_bytes())
        unknown = next(s for s in record['signals'] if s['state'] == 'UNKNOWN')
        unknown['trigger'] = False
        write(path, record)
        with self.assertRaisesRegex(ValueError, 'three-state'):
            dataset([self.first], [])

    def test_report_notes_are_bound_to_the_decision_receipt(self):
        raw_body = json.dumps({'notes': ['第一版 scope']}, ensure_ascii=False).encode()
        path = self.root / 'receipt.json'
        path.with_suffix('.body').write_bytes(raw_body)
        receipt_hash = write(path, {
            'status': 200, 'sha256': digest(raw_body), 'bytes': len(raw_body),
            'started_at_utc': '2025-04-15T07:58:00Z', 'completed_at_utc': '2025-04-15T07:58:02Z',
        })
        shadow_path = self.first / 'shadow.json'
        first = json.loads(shadow_path.read_bytes())
        first['observed_sources']['turnover'] = {
            'receipt_sha256': receipt_hash, 'body_sha256': digest(raw_body),
            'completed_at_utc': '2025-04-15T07:58:02Z',
        }
        write(shadow_path, first)
        self.assertEqual(dataset([self.first], [], [path])['turnover_scopes'][receipt_hash],
                         ['第一版 scope'])
        path.with_suffix('.body').write_bytes(raw_body + b' ')
        with self.assertRaisesRegex(ValueError, 'raw response mismatch'):
            dataset([self.first], [], [path])

    def test_calendar_restriction_uses_preserved_307_body(self):
        path = self.root / 'calendar-restriction.json'
        raw_body = b'Synthetic upstream response'
        path.with_suffix('.body').write_bytes(raw_body)
        pin = write(path, {
            'url': 'https://www.twse.com.tw/holidaySchedule/holidaySchedule?date=20250101&response=json',
            'status': 307, 'sha256': digest(raw_body), 'bytes': len(raw_body),
            'started_at_utc': '2025-04-15T09:00:00Z', 'completed_at_utc': '2025-04-15T09:01:00Z',
        })
        data = dataset([self.first], [], blocked_receipts=[path])
        self.assertEqual(data['blocked_receipts'][0]['receipt_sha256'], pin)
        self.assertEqual(data['blocked_receipts'][0]['kind'], 'calendar')

    def test_ambiguous_or_formal_records_rejected(self):
        path = self.first / 'shadow.json'
        record = json.loads(path.read_bytes())
        record['pit_count'] = 1
        write(path, record)
        with self.assertRaisesRegex(ValueError, 'formal samples zero'):
            dataset([self.first], [])


if __name__ == '__main__':
    unittest.main()
