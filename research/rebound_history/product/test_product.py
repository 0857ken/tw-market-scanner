"""Boundary tests and optional end-to-end comparison of the accepted originals."""
from hashlib import sha256
import os
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
import unittest

from render import build_history, csv_rows, dataset, episodes, render, verify_table
from study import HORIZONS, describe, evaluate


class ProductTests(unittest.TestCase):
    def test_gap_ends_drawdown_without_lookahead(self):
        rows = [{'drawdown20': value, 'segment': segment} for value, segment in [
            (-.04, 1), (-.07, 1), (-.12, 1), (None, 2), (-.08, 2), (-.02, 2), (-.08, 2)]]
        self.assertEqual(episodes(rows), [{'start': 1, 'end': 2, 'status': '資料中斷'},
                         {'start': 4, 'end': 4, 'status': '已結束'},
                         {'start': 6, 'end': 6, 'status': '未結束'}])
        self.assertEqual(episodes(rows[:2])[0]['start'], episodes(rows)[0]['start'])

    def test_archived_stats_mismatch_and_null_are_distinct_from_zero(self):
        verify_table(csv_rows(b'signal,horizon,score\na,1,\n'), [{'signal': 'a', 'horizon': 1, 'score': None}])
        with self.assertRaisesRegex(ValueError, 'comparison mismatch'):
            verify_table(csv_rows(b'signal,horizon,score\na,1,0\n'), [{'signal': 'a', 'horizon': 1, 'score': None}])
        with self.assertRaisesRegex(ValueError, 'comparison mismatch'):
            verify_table(csv_rows(b'signal,horizon,score\na,1,0.25\n'), [{'signal': 'a', 'horizon': 1, 'score': .2}])

    def test_rejects_changed_source(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'changed.zip'
            path.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'SHA256 mismatch'):
                dataset(path, '0'*64)

    def test_data_embedding_cannot_close_script_element(self):
        html = render({'danger': '</script><img src="https://invalid.example">', 'date': None})
        self.assertNotIn('</script><img', html)
        self.assertIn('\\u003c/script>', html)

    def test_baseline_controls_use_same_known_sessions_and_exit_horizon(self):
        labels = dict.fromkeys(('example', 'seasonal_touch', 'drawdown7', 'drawdown10', 'kd_k20',
                                'day_drop3', 'down4', 'high_turnover_fall', 'lower_wick'), 'synthetic')
        def signals(ind, i):
            return dict.fromkeys(labels) | {'example': [True, None, False, True][i]}
        rules = {'LABELS': labels, 'indicators': lambda records: records, 'signals': signals}
        dates = ('2022-01-03', '2022-01-04', '2022-01-05', '2022-01-06')
        inputs = [dict.fromkeys(('turnover', 'ma20', 'ma60', 'ma120', 'drawdown20', 'day_return',
                                 'margin_100m', 'foreign_futures_net_short')) |
                  dict(segment=1, date=day, close=price, open=price, high=price, low=price)
                  for day, price in zip(dates, (100, 110, 200, 180), strict=True)]
        result = evaluate(inputs, rules, dates[-1])['comparison']
        archived = [{k: '' if v is None else str(v) for k,v in row.items()} for row in result]
        summary = {'freeze': {'basis_as_of': dates[-1]}, 'study_from': dates[0], 'through': dates[-1],
                   'audit_study': {'SESSION_TWO_OFFICIAL_REPORTS': 4}, 'official_market_rows_including_warmup': 4,
                   'pit_qualified_days': 0}
        out = build_history(inputs, rules, summary, archived)
        row = out['comparison'][0]
        self.assertAlmostEqual(row['eligible_baseline']['mean_pct'], 0)
        self.assertEqual(row['eligible_baseline']['n'], 2)
        self.assertEqual(row['market_baseline_n'], 3)
        self.assertAlmostEqual(row['eligible_delta_pp'], 10)
        self.assertEqual(row['dates'], [0, 3])
        self.assertEqual(out['rows'][3]['ends'][0], {'state': 'PENDING'})
        self.assertIsNone(out['rows'][1]['states'][0])


@unittest.skipUnless(os.getenv('PRODUCT_ORIGINAL') and os.getenv('PRODUCT_ORIGINAL_SHA256'), 'needs private archive')
class OriginalArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = Path(os.environ['PRODUCT_ORIGINAL'])
        cls.pin = os.environ['PRODUCT_ORIGINAL_SHA256']
        cls.data = dataset(cls.path, cls.pin)

    def test_sessions_indicators_and_exit_dates(self):
        data = self.data
        self.assertEqual(len(data['labels']), 15)
        self.assertEqual(len(data['comparison']), 105)
        rows = data['rows']
        self.assertEqual(len(rows), data['summary']['audit_study']['SESSION_TWO_OFFICIAL_REPORTS'])
        for i, row in enumerate(rows):
            for h in (20, 60, 120):
                if i >= h-1 and rows[i-h+1]['segment'] == row['segment']:
                    window = rows[i-h+1:i+1]
                    self.assertAlmostEqual(row[f'ma{h}'], mean(r['close'] for r in window))
                    if h == 20:
                        self.assertAlmostEqual(row['drawdown20'], row['close']/max(r['high'] for r in window)-1)
            for k, h in enumerate(HORIZONS):
                outcome = row['ends'][k]
                if outcome['state'] == 'MATURED':
                    future = rows[i+1:i+h+1]
                    self.assertEqual(future[-1]['date'], outcome['date'])
                    self.assertAlmostEqual(outcome['values'][0], 100*(future[-1]['close']/row['close']-1))
                    self.assertAlmostEqual(outcome['values'][1], min(0, 100*(min(r['low'] for r in future)/row['close']-1)))
                    self.assertAlmostEqual(outcome['values'][2], max(0, 100*(max(r['high'] for r in future)/row['close']-1)))

    def test_all_performance_cells_and_observation_qualification(self):
        rows, keys = self.data['rows'], list(self.data['labels'])
        for cell in self.data['comparison']:
            hi, si = HORIZONS.index(cell['horizon']), keys.index(cell['signal'])
            dates = [n for n,r in enumerate(rows) if r['states'][si] is True]
            self.assertEqual(cell['dates'], dates)
            returns = [r['ends'][hi]['values'] for r in rows if r['states'][si] is not None and
                       r['ends'][hi]['state'] == 'MATURED']
            self.assertEqual(cell['eligible_baseline'], describe(returns))
        self.assertFalse(self.data['isolated']['is_decision'])
        self.assertEqual(self.data['runtime']['formal_samples'], 0)
        self.assertEqual(self.data['runtime']['status'], 'BLOCKED')
        self.assertGreater(self.data['market']['date'], self.data['isolated']['target_date'])
        for obs in self.data['observations']:
            self.assertEqual(obs['date'], self.data['runtime']['research_date'])
        self.assertEqual(sha256(self.path.read_bytes()).hexdigest(), self.pin)
