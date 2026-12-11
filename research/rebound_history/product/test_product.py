"""Boundary tests and optional end-to-end comparison of the accepted originals."""
from datetime import date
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

    def test_extension_evidence_and_data_qualification(self):
        data = self.data
        ext = {r['date']: r for r in data['extensions']}
        iso = data['isolated']['target_date']
        current = data['market']['date']
        self.assertEqual(ext[iso]['observation'], 'ISOLATED')
        self.assertIsNone(ext[iso]['close'])
        self.assertIsNone(ext[iso]['margin_100m'])
        self.assertIsNotNone(ext[iso]['foreign_futures_net_short'])
        self.assertEqual(ext[current]['price_status'], 'RECOVERY_CLOSE_ONLY')
        self.assertTrue(all(ext[current][k] is None for k in ('open', 'high', 'low', 'ma20', 'ma60', 'ma120')))
        self.assertTrue(all(data['extension_audit']['blocked_price_receipts'][kind]['status'] == 307
                            for kind in ('ohlc', 'turnover')))
        self.assertEqual(data['extension_audit']['margin_isolation']['reported_minus_computed_thousands'], -1)
        self.assertTrue(all(date.fromisoformat(day).weekday() < 5 for day in ext))
        self.assertEqual(data['extension_audit']['research']['foreign_net_100m']['available'], 0)
        self.assertTrue(all(r['price_receipts'] for r in ext.values() if r['close'] is not None))

    def test_original_chip_windows_match_direct_calculation(self):
        data = self.data
        rows = data['rows'] + data['extensions']
        seq = data['chips']
        for i, row in enumerate(rows):
            value = seq[row['date']]
            for h in (1, 5):
                if i < h:
                    continue  # The renderer also has the preserved pre-study warmup.
                subjects = [seq[r['date']] for r in rows[i-h:i+1]]
                txf = [r['foreign_futures_net_short'] for r in subjects]
                mm = [r['margin_100m'] for r in subjects]
                self.assertEqual(value['txf'][str(h)], None if None in txf else txf[-1]-txf[0])
                if None in mm:
                    self.assertIsNone(value['margin'][str(h)])
                else:
                    self.assertAlmostEqual(value['margin'][str(h)][0], mm[-1]-mm[0])
                    self.assertAlmostEqual(value['margin'][str(h)][1], mm[-1]/mm[0]-1)
        isolated = rows[-3]['date']
        self.assertEqual(isolated, data['isolated']['target_date'])
        self.assertGreater(seq[isolated]['txf']['prior60'][2], 0)


class ExtensionTests(unittest.TestCase):
    def test_window_does_not_cross_a_blank_or_unconfirmed_session(self):
        from extensions import complete_window
        rows = [{'segment': 1, 'margin_100m': value} for value in (50, 60, None, 70, 80)]
        self.assertIsNone(complete_window(rows, 4, 'margin_100m', 3))
        self.assertEqual(complete_window(rows, 4, 'margin_100m', 1), [70, 80])
        rows[3]['calendar'] = 'UNCONFIRMED'
        self.assertIsNone(complete_window(rows, 4, 'margin_100m', 1))

    def test_price_window_reset_and_close_only_does_not_supply_high(self):
        from extensions import extend_indicators
        current = {'close': 150, 'high': None}
        prior = [{'close': 100, 'high': 110} for _ in range(19)]
        extend_indicators(current, prior)
        self.assertEqual(current['ma20'], 102.5)
        self.assertNotIn('drawdown20', current)
        after_gap = {'close': 175, 'high': 180}
        extend_indicators(after_gap, [])
        self.assertNotIn('ma20', after_gap)
        self.assertNotIn('day_return', after_gap)

    def test_txf_max_uses_sixty_preceding_sessions_excluding_current(self):
        from extensions import CHIPS, chip_metrics
        rows = [dict(zip(CHIPS, [i+100, i-20, None], strict=True), segment=0) for i in range(61)]
        values = chip_metrics(rows, 60)
        self.assertEqual(values['txf']['prior60'], [39, -20, 1])
        self.assertEqual(values['txf']['5'], 5)
        self.assertEqual(values['margin']['high20'], [160, 0, 0])
        self.assertAlmostEqual(values['margin']['5'][1], 160/155-1)
