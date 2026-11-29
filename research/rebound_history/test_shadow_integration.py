"""Synthetic offline tests. The private archive is verified separately."""
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from forward_review import canonical
from pit_guard import as_utc
from series import PRICE
from shadow import MODE, STUDY_ID, THRESHOLDS, _extend_history, _history, _merge, _signals, market_versions, observe
from shadow_retry import retry_plan
from shadow_sources import AfterCutoff, Source, digest, pin, private_path, read_sources, source
from track import outcomes

DATE = '2025-03-07'
NEXT = '2025-03-10'
AS_OF = '2025-03-07T08:00:00Z'
DEADLINE = '2025-03-07T10:00:00Z'
PIN = 'a' * 64
HOST = 'https://www.twse.com.tw'
MARGIN = HOST + '/rwd/zh/marginTrading/MI_MARGN?date=20250307&selectType=MS&response=json'
PRICE_URL = HOST + '/rwd/zh/TAIEX/MI_5MINS_HIST?response=json&date=20250307'
FUTURES = ('https://www.taifex.com.tw/cht/3/futContractsDateDown?'
           'queryStartDate=2025/03/03&queryEndDate=2025/03/07&commodityId=TXF')
TXF_HEADER = '日期,商品名稱,身份別,多方未平倉口數,空方未平倉口數,多空未平倉口數淨額\n'


def receipt(body, url, **changes):
    values = {'url': url, 'effective_url': url, 'status': 200, 'sha256': digest(body),
              'bytes': len(body), 'started_at_utc': '2025-03-07T07:00:00Z',
              'completed_at_utc': '2025-03-07T07:00:01Z'}
    return canonical({**values, **changes})


def margin_body(today='900'):
    return canonical({
        'stat': 'OK', 'date': '20250307',
        'tables': [{'fields': ['項目','買進','賣出','現金(券)償還','前日餘額','今日餘額'],
                    'data': [['融資金額(仟元)', '10', '100', '10', '1000', today],
                             ['融券(交易單位)', '10', '100', '10', '1000', '900']]}],
    })


def price_body(day='114/03/07', payload_date='20250307'):
    return canonical({'stat': 'OK', 'date': payload_date, 'fields': PRICE,
                      'data': [[day, '90', '110', '80', '100']]})


def synthetic_source(kind, rows=None, *, scope=None, status='AVAILABLE',
                     finish='2025-03-07T07:30:00Z'):
    identity = canonical([kind, scope, status, finish])
    return Source(kind, scope, {'sha256': digest(identity), 'bytes': len(identity),
                                'url': HOST, 'effective_url': HOST,
                                'started_at_utc': finish, 'completed_at_utc': finish, 'status': 200},
                  digest(identity), as_utc(finish), status, rows or {})


def annual():
    return synthetic_source('calendar', scope='2025')


def decision(**changes):
    return canonical({'mode': MODE, 'study_id': STUDY_ID, 'date': DATE,
                      'as_of_utc': AS_OF, 'decision_cutoff_utc': DEADLINE,
                      'close': 100, 'formal_eligible': False, 'pit_count': 0,
                      'formal_sample_count': 0, **changes})


class SourceTests(unittest.TestCase):
    def test_market_date_and_receipt_bound_to_url(self):
        body = price_body()
        record = source('ohlc', DATE, body, receipt(body, PRICE_URL), as_utc(AS_OF))
        self.assertEqual(record.rows[date.fromisoformat(DATE)]['close'], Decimal(100))
        self.assertEqual(record.provenance()['effective_url'], PRICE_URL)

    def test_reject_wrong_source_urls_on_both_receipt_fields(self):
        body = price_body()
        for url in (PRICE_URL.replace('https:', 'http:'),
                    PRICE_URL.replace('www.twse.com.tw', 'twse.com.tw.example'),
                    PRICE_URL.replace('www.twse.com.tw', 'www.twse.com.tw:443'),
                    PRICE_URL.replace('MI_5MINS_HIST', 'FMTQIK'),
                    PRICE_URL.replace('20250307', '20250306'),
                    PRICE_URL + '&extra=1', PRICE_URL + '&date=20250307', PRICE_URL + '#'):
            for field in ('url', 'effective_url'):
                with self.subTest(field=field, url=url), self.assertRaises(ValueError):
                    source('ohlc', DATE, body, receipt(body, PRICE_URL, **{field: url})
                           if field != 'url' else receipt(body, url, effective_url=PRICE_URL), as_utc(AS_OF))

    def test_reject_future_or_inverted_receipt(self):
        body = price_body()
        for started, ended, error in (
                ('2025-03-07T07:00:00Z', '2025-03-07T08:00:01Z', AfterCutoff),
                ('2025-03-07T07:00:02Z', '2025-03-07T07:00:01Z', ValueError)):
            with self.subTest(ended=ended), self.assertRaises(error):
                source('ohlc', DATE, body, receipt(body, PRICE_URL, started_at_utc=started,
                                                  completed_at_utc=ended), as_utc(AS_OF))

    def test_payload_cannot_lead_receipt_or_claim_another_date(self):
        for body in (price_body(day='114/03/10'), price_body(payload_date='20250306')):
            with self.subTest(body=body), self.assertRaises(ValueError):
                source('ohlc', DATE, body, receipt(body, PRICE_URL), as_utc(AS_OF))

    def test_sha256_and_declared_size_must_match(self):
        body = price_body()
        for value in ('b' * 63, 'g' * 64, 'b' * 64, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                source('ohlc', DATE, body, receipt(body, PRICE_URL, sha256=value), as_utc(AS_OF))
        with self.assertRaisesRegex(ValueError, 'size'):
            source('ohlc', DATE, body, receipt(body, PRICE_URL, bytes=len(body) + 1), as_utc(AS_OF))
        self.assertEqual(pin('A' * 64), PIN)

    def test_invalid_or_ambiguous_payload_rejected(self):
        body = price_body()
        for bad in (body.replace(b'"stat":"OK"', b'"stat":"BAD","stat":"OK"'), b'[]'):
            with self.subTest(bad=bad), self.assertRaises((ValueError, AttributeError)):
                source('ohlc', DATE, bad, receipt(bad, PRICE_URL), as_utc(AS_OF))

    def test_futures_exact_product_investor_net_direction_and_date(self):
        body = (TXF_HEADER + '2025/03/07,臺股期貨,外資及陸資,200,220,-20\n').encode()
        row = source('futures', ['2025-03-03', DATE], body, receipt(body, FUTURES), as_utc(AS_OF))
        self.assertEqual(row.rows[date.fromisoformat(DATE)], 20)
        for bad in (body.replace('臺股期貨'.encode(), '小型臺指期貨'.encode()),
                    body.replace('外資及陸資'.encode(), '外資自營商'.encode()),
                    body.replace(b',-20', b',20'), body.replace(b'03/07', b'03/10')):
            with self.subTest(body=bad), self.assertRaises(ValueError):
                source('futures', ['2025-03-03', DATE], bad, receipt(bad, FUTURES), as_utc(AS_OF))
        wrong_url = FUTURES.replace('commodityId=TXF', 'commodityId=MXF')
        with self.assertRaises(ValueError):
            source('futures', ['2025-03-03', DATE], body, receipt(body, wrong_url), as_utc(AS_OF))

    def test_margin_statuses_distinguish_no_data_redirect_and_bad_accounting(self):
        cases = [(margin_body(), 200, 'AVAILABLE'),
                 (margin_body('901'), 200, 'ACCOUNTING_MISMATCH'),
                 (canonical({'stat': '很抱歉，沒有符合條件的資料'}), 200, 'NOT_PUBLISHED_OR_NO_DATA'),
                 (b'HTTP restriction body', 307, 'HTTP_307')]
        for body, status, expected in cases:
            with self.subTest(status=expected):
                result = source('margin', DATE, body, receipt(body, MARGIN, status=status), as_utc(AS_OF))
                self.assertEqual(result.status, expected)
                self.assertEqual(bool(result.rows), expected == 'AVAILABLE')

    def test_margin_timeout_has_no_http_body_and_cannot_claim_one(self):
        raw = receipt(b'', MARGIN, status=None, sha256=None, effective_url=None, error='TIMEOUT')
        entry = source('margin', DATE, None, raw, as_utc(AS_OF))
        self.assertEqual(entry.status, 'TIMEOUT')
        with self.assertRaisesRegex(ValueError, 'must not claim'):
            source('margin', DATE, b'fake', raw, as_utc(AS_OF))

    def test_wrong_margin_day_and_wrong_selecttype_rejected(self):
        body = margin_body()
        bad = body.replace(b'20250307', b'20250306')
        with self.assertRaises(ValueError):
            source('margin', DATE, bad, receipt(bad, MARGIN), as_utc(AS_OF))
        with self.assertRaises(ValueError):
            source('margin', DATE, body, receipt(body, MARGIN.replace('=MS', '=ALL')), as_utc(AS_OF))

    def test_late_version_excluded_at_cutoff_and_admitted_afterward(self):
        body = margin_body()
        raw = receipt(body, MARGIN, completed_at_utc='2025-03-07T08:01:00Z')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'raw').mkdir()
            (root / 'raw/margin.body').write_bytes(body)
            (root / 'raw/margin.json').write_bytes(raw)
            entry = {'member': 'raw/margin', 'kind': 'margin', 'scope': DATE, 'receipt_sha256': digest(raw)}
            self.assertEqual(read_sources(root, [entry], as_utc(AS_OF)), ([], ['raw/margin']))
            checked, late = read_sources(root, [entry], as_utc('2025-03-07T08:02:00Z'))
            self.assertEqual(checked[0].status, 'AVAILABLE')
            self.assertFalse(late)
            with self.assertRaises(ValueError):
                read_sources(root, [{**entry, 'receipt_sha256': PIN}], as_utc(AS_OF))

    def test_missing_attempt_never_erases_an_available_version(self):
        day = date.fromisoformat(DATE)
        accepted = synthetic_source('margin', {day: 30}, scope=DATE)
        timeout = synthetic_source('margin', scope=DATE, status='TIMEOUT', finish=AS_OF)
        self.assertIs(market_versions([timeout, accepted])[('margin', day)], accepted)

    def test_corrected_margin_version_has_distinct_provenance(self):
        day = date.fromisoformat(DATE)
        a = synthetic_source('margin', {day: 30}, scope=DATE)
        b = synthetic_source('margin', {day: 31}, scope=DATE, finish=AS_OF)
        self.assertIs(market_versions([b, a])[('margin', day)], b)
        self.assertNotEqual(a.receipt_sha256, b.receipt_sha256)


class ShadowTests(unittest.TestCase):
    def test_open_session_requires_both_sources_before_advancing_kd(self):
        last = date(2025, 3, 6)
        today = date(2025, 3, 7)
        with self.assertRaisesRegex(ValueError, 'missing trading session quote'):
            _extend_history({last: {}}, [], {today: {'state': 'SESSION'}}, today)

    def test_closed_session_cannot_be_overridden_by_new_price_row(self):
        last = date(2025, 3, 6)
        today = date(2025, 3, 7)
        price = synthetic_source('ohlc', {today: {'close': Decimal(96)}})
        with self.assertRaisesRegex(ValueError, 'conflicts with trading calendar'):
            _extend_history({last: {}}, [price], {today: {'state': 'CLOSED'}}, today)

    def test_missing_historical_civil_date_blocks_kd_replay(self):
        data = BytesIO()
        with ZipFile(data, 'w') as z:
            z.writestr('results/input_series.csv', 'date,segment\n2021-01-04,0\n')
            z.writestr('results/sessions.csv', 'date,state\n2021-01-04,SESSION_TWO_OFFICIAL_REPORTS\n'
                       '2021-01-06,SESSION_TWO_OFFICIAL_REPORTS\n')
        with self.assertRaisesRegex(ValueError, 'civil-date ledger has a gap'):
            _history(data.getvalue(), as_utc(AS_OF))

    def test_seed_boundary_hands_full_history_to_frozen_function(self):
        first = date(2021, 1, 4)
        rows = [{'date': (first + timedelta(days=i)).isoformat(),
                 'close': 90, 'low': 85, 'open': 89, 'high': 100, 'turnover': 200,
                 'margin_100m': None, 'margin_status': 'MISSING_SOURCE',
                 'foreign_futures_net_short': i} for i in range(130)]

        def frozen_fixture(history):
            self.assertEqual(history[0]['date'], '2021-01-04')
            self.assertEqual(len(history), 130)
            return [{**row, 'k': i, 'd': i - 1, 'ma60': 90, 'ma120': 90,
                     'day_return': 0, 'drawdown20': -0.1, 'turnover_prev20': 200, 'down_streak': 0}
                    for i, row in enumerate(history)]

        rules = {'LABELS': {key: key for key in THRESHOLDS}, 'indicators': frozen_fixture,
                 'signals': lambda rows, i: {key: None if key.startswith('margin') else False
                                             for key in THRESHOLDS}}
        results, kd = _signals(rules, rows)
        self.assertEqual((kd['before_window']['k'], kd['first_window']['k'], kd['as_of']['k']), (9, 10, 129))
        self.assertEqual(len(results), 15)
        self.assertEqual(next(s for s in results if s['key'] == 'margin_drop_2')['state'], 'UNKNOWN')

    def test_close_conflict_refuses_dual_report(self):
        with self.assertRaisesRegex(ValueError, 'close conflict'):
            _merge({'close': Decimal('100')}, {'close': Decimal('100.01')})

    def test_git_tree_and_worktree_boundaries(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.assertEqual(private_path(root / 'out'), root / 'out')
            (root / '.git').write_text('gitdir: /elsewhere')
            with self.assertRaises(ValueError):
                private_path(root / 'new' / 'out')

    def test_idempotent_version_and_late_revision_do_not_replace_old_record(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            def evidence(sources, name):
                path = root / name
                raw = canonical({'history_sha256': PIN, 'frozen_sha256': PIN, 'sources': sources})
                path.write_bytes(raw)
                return path, digest(raw)
            first_spec, first_pin = evidence(['initial'], 'first.json')
            next_spec, next_pin = evidence(['initial', 'extra'], 'next.json')
            mutated_spec, mutated_pin = evidence(['mutation'], 'mutated.json')
            def build_fixture(root, spec, spec_pin, as_of, cutoff, deadline):
                warm = {'evidence_manifest_sha256': spec_pin}
                return ({'mode': MODE, 'study_id': STUDY_ID, 'date': as_of, 'formal_eligible': False,
                         'as_of_utc': cutoff, 'decision_cutoff_utc': deadline,
                         'late_revision': as_utc(cutoff) > as_utc(deadline),
                         'warmup_sha256': digest(canonical(warm))}, warm, {})
            out = root / 'out'
            with patch('shadow.build', side_effect=build_fixture), patch('shadow.render', return_value='html'):
                first = observe(root, first_spec, first_pin, DATE, AS_OF, DEADLINE, out)
                raw = (first / 'shadow.json').read_bytes()
                self.assertEqual(first, observe(root, first_spec, first_pin, DATE, AS_OF, DEADLINE, out))
                later = '2025-03-07T11:00:00Z'
                with self.assertRaisesRegex(ValueError, 'prior decision pin'):
                    observe(root, next_spec, next_pin, DATE, later, DEADLINE, out)
                with self.assertRaisesRegex(ValueError, 'must append'):
                    observe(root, mutated_spec, mutated_pin, DATE, later, DEADLINE, out, digest(raw))
                second = observe(root, next_spec, next_pin, DATE, later, DEADLINE, out, digest(raw))
            self.assertNotEqual(first, second)
            self.assertEqual((first / 'shadow.json').read_bytes(), raw)
            revision = json.loads((second / 'shadow.json').read_bytes())
            self.assertEqual(revision['previous_decision_sha256'], digest(raw))
            self.assertTrue(revision['late_revision'])


class HistoricalRevisionTests(unittest.TestCase):
    day = date.fromisoformat(DATE)

    def baseline(self, margin=None, futures=None, status='MISSING_SOURCE'):
        row = {'date': DATE, 'margin_100m': margin, 'foreign_futures_net_short': futures,
               'margin_status': status, 'sources': {'margin': PIN, 'futures': 'b' * 64}}
        metadata = {pin: {'completed_at_utc': '2025-03-07T06:10:00Z'}
                    for pin in row['sources'].values()}
        return {self.day: row}, metadata

    def tickets(self, **kwargs):
        return [synthetic_source('margin', {self.day: 12}, scope=DATE, **kwargs),
                synthetic_source('futures', {self.day: -7}, **kwargs)]

    def reconcile(self, rows, metadata, sources, cutoff=AS_OF):
        return _extend_history(rows, sources, {}, self.day, baseline_receipts=metadata,
                               cutoff=as_utc(cutoff), deadline=as_utc(DEADLINE))

    def test_historical_unknowns_are_filled_with_auditable_sources(self):
        rows, metadata = self.baseline()
        baseline = rows[self.day]
        audit = self.reconcile(rows, metadata, self.tickets())
        self.assertIsNone(baseline['margin_100m'])
        self.assertIsNone(baseline['foreign_futures_net_short'])
        self.assertEqual({e['status'] for e in audit}, {'ADOPTED_FILL'})
        self.assertEqual((rows[self.day]['margin_100m'], rows[self.day]['foreign_futures_net_short']), (12, -7))
        self.assertEqual(rows[self.day]['margin_status'], 'AVAILABLE')
        for e in audit:
            self.assertEqual(e['active_receipt_sha256'], e['candidate_receipt_sha256'])
            self.assertEqual(baseline['sources'][e['kind']], e['baseline_receipt_sha256'])

    def test_historical_values_take_newest_eligible_version_deterministically(self):
        candidates = [*self.tickets(),
                      synthetic_source('margin', {self.day: 15}, scope=DATE, finish=AS_OF)]
        runs = []
        for order in (candidates, candidates[::-1]):
            rows, metadata = self.baseline(10, 5, 'AVAILABLE')
            result = self.reconcile(rows, metadata, order)
            runs.append((canonical(rows[self.day]), canonical(result)))
            self.assertEqual(rows[self.day]['margin_100m'], 15)
            self.assertEqual(rows[self.day]['foreign_futures_net_short'], -7)
            self.assertEqual([a['status'] for a in result],
                             ['ADOPTED_REVISION', 'SUPERSEDED', 'ADOPTED_REVISION'])
        self.assertEqual(runs[0], runs[1])

    def test_quarantine_and_unversioned_baseline_remain_explicit(self):
        rows, metadata = self.baseline(status='QUARANTINED')
        del metadata['b' * 64]
        audit = self.reconcile(rows, metadata, self.tickets())
        self.assertEqual([a['status'] for a in audit],
                         ['REVIEW_REQUIRED_BASELINE_TIME', 'REVIEW_REQUIRED_QUARANTINE'])
        self.assertTrue(all(a['active_receipt_sha256'] == a['baseline_receipt_sha256'] for a in audit))
        self.assertIsNone(rows[self.day]['margin_100m'])
        self.assertIsNone(rows[self.day]['foreign_futures_net_short'])

    def test_late_history_does_not_enter_original_cutoff(self):
        finish = '2025-03-07T10:01:00Z'
        rows, metadata = self.baseline()
        immutable = canonical(rows[self.day])
        updates = self.tickets(finish=finish)
        self.assertEqual(self.reconcile(rows, metadata, updates, cutoff=DEADLINE), [])
        self.assertEqual(canonical(rows[self.day]), immutable)
        audit = self.reconcile(rows, metadata, updates, cutoff=finish)
        self.assertEqual({a['status'] for a in audit}, {'ADOPTED_FILL'})
        self.assertTrue(all(a['received_after_decision_cutoff'] for a in audit))

    def test_older_or_unavailable_history_does_not_change_baseline(self):
        rows, metadata = self.baseline(10, 5, 'AVAILABLE')
        old = self.tickets(finish='2025-03-07T06:00:00Z')
        timeout = synthetic_source('margin', scope=DATE, status='TIMEOUT', finish=AS_OF)
        audit = self.reconcile(rows, metadata, [*old, timeout])
        self.assertEqual([a['status'] for a in audit],
                         ['BASELINE_OR_OLDER', 'BASELINE_OR_OLDER', 'UNAVAILABLE'])
        self.assertEqual((rows[self.day]['margin_100m'], rows[self.day]['foreign_futures_net_short']), (10, 5))


class TrackAndRetryTests(unittest.TestCase):
    def test_outcome_requires_two_eligible_closes_and_calendar(self):
        day = date.fromisoformat(NEXT)
        finish = '2025-03-10T06:50:00Z'
        price = synthetic_source('ohlc', {day: {'close': Decimal(106)}}, finish=finish)
        turnover = synthetic_source('turnover', {day: {'close': Decimal(106)}}, finish=finish)
        result = outcomes(decision(), [annual(), price, turnover], NEXT, '2025-03-10T07:00:00Z')
        settled = result['outcomes'][0]
        self.assertEqual(settled['status'], 'MATURED_SHADOW_ONLY')
        self.assertEqual(Decimal(settled['percent']), 6)
        self.assertEqual(settled['evidence']['ohlc']['receipt_sha256'], price.receipt_sha256)
        self.assertEqual([row['h'] for row in result['outcomes']], [1, 3, 5, 10, 20, 40, 60])
        self.assertTrue(all(row['status'] == 'PENDING' for row in result['outcomes'][1:]))

    def test_missing_or_future_close_does_not_settle(self):
        day = date.fromisoformat(NEXT)
        price = synthetic_source('ohlc', {day: {'close': Decimal(106)}}, finish='2025-03-10T06:50:00Z')
        turnover = synthetic_source('turnover', {day: {'close': Decimal(106)}}, finish='2025-03-10T07:10:00Z')
        result = outcomes(decision(), [annual(), price, turnover], NEXT, '2025-03-10T07:00:00Z')
        self.assertIsNone(result['outcomes'][0]['percent'])
        self.assertEqual(result['outcomes'][0]['status'], 'BLOCKED_CLOSE')

    def test_conflicting_outcome_closes_never_settle(self):
        day = date.fromisoformat(NEXT)
        finish = '2025-03-10T06:50:00Z'
        price = synthetic_source('ohlc', {day: {'close': Decimal(106)}}, finish=finish)
        turnover = synthetic_source('turnover', {day: {'close': Decimal(105)}}, finish=finish)
        result = outcomes(decision(), [annual(), price, turnover], NEXT, '2025-03-10T07:00:00Z')
        self.assertEqual(result['outcomes'][0]['status'], 'BLOCKED_CLOSE')

    def test_outcomes_never_accept_formal_or_wrong_study_record(self):
        for fields in ({'formal_eligible': True}, {'study_id': 'formal'}, {'pit_count': 1}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                outcomes(decision(**fields), [annual()], NEXT, '2025-03-10T07:00:00Z')

    def test_missing_calendar_stops_later_horizons(self):
        result = outcomes(decision(date='2025-12-31', as_of_utc='2025-12-31T07:00:00Z'),
                          [annual()], '2026-01-02', '2026-01-02T08:00:00Z')
        self.assertTrue(all(row['status'] == 'BLOCKED_CALENDAR' for row in result['outcomes']))

    def test_retry_is_bounded_and_never_sends_requests(self):
        attempt = synthetic_source('margin', scope=DATE, status='NOT_PUBLISHED_OR_NO_DATA')
        with patch('socket.socket', side_effect=AssertionError('offline')):
            plan = retry_plan(DATE, AS_OF, [annual(), attempt])
        self.assertEqual(plan['maximum_total_checks'], 3)
        self.assertEqual(len(plan['proposed_taipei']), 2)
        self.assertFalse(plan['schedule_enabled'])
        self.assertEqual(plan['network_requests_made'], 0)

    def test_retry_does_not_bypass_307_or_next_open(self):
        attempt = synthetic_source('margin', scope=DATE, status='HTTP_307')
        self.assertEqual(retry_plan(DATE, AS_OF, [annual(), attempt])['status'],
                         'SOURCE_RESTRICTION_MANUAL_REVIEW')
        self.assertEqual(retry_plan(DATE, '2025-03-10T01:00:00Z', [annual()])['status'],
                         'WINDOW_EXPIRED')

    def _restriction_chain(self, status):
        first = synthetic_source('margin', scope=DATE, status='HTTP_307')
        later = synthetic_source('margin', scope=DATE, status=status, finish=AS_OF)
        result = retry_plan(DATE, AS_OF, [annual(), first, later])
        self.assertEqual(result['status'], 'SOURCE_RESTRICTION_MANUAL_REVIEW')
        self.assertEqual(result['proposed_taipei'], [])
        self.assertFalse(result['window_expired'])

    def test_retry_307_then_timeout_preserves_restriction(self):
        self._restriction_chain('TIMEOUT')

    def test_retry_307_then_no_data_preserves_restriction(self):
        self._restriction_chain('NOT_PUBLISHED_OR_NO_DATA')

    def test_retry_307_remains_restricted_after_next_open_without_proposals(self):
        attempts = [annual(), synthetic_source('margin', scope=DATE, status='HTTP_307')]
        expired = retry_plan(DATE, '2025-03-10T01:00:00Z', attempts)
        self.assertEqual(expired['status'], 'SOURCE_RESTRICTION_MANUAL_REVIEW')
        self.assertTrue(expired['window_expired'])
        self.assertEqual(expired['proposed_taipei'], [])

    def test_retry_reads_the_same_restriction_after_process_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'raw').mkdir()
            entries = []
            def add(name, kind, scope, body, raw):
                path = root / 'raw' / name
                path.with_suffix('.json').write_bytes(raw)
                if body is not None:
                    path.with_suffix('.body').write_bytes(body)
                entries.append({'kind': kind, 'member': 'raw/' + name, 'scope': scope,
                                'receipt_sha256': digest(raw)})
            cal = canonical({'stat': 'ok', 'date': '20250101', 'queryYear': 2025,
                             'fields': ['日期', '名稱', '說明'], 'data': []})
            add('calendar', 'calendar', '2025', cal,
                receipt(cal, HOST + '/holidaySchedule/holidaySchedule?date=20250101&response=json'))
            add('restriction', 'margin', DATE, b'restricted',
                receipt(b'restricted', MARGIN, status=307))
            add('timeout', 'margin', DATE, None,
                receipt(b'', MARGIN, status=None, sha256=None, effective_url=None, error='TIMEOUT',
                        started_at_utc='2025-03-07T07:15:00Z', completed_at_utc='2025-03-07T07:15:01Z'))
            manifest = canonical({'schema_version': 1, 'mode': MODE, 'study_id': STUDY_ID,
                                  'history_sha256': PIN, 'frozen_sha256': PIN, 'sources': entries})
            spec = root / 'manifest.json'
            spec.write_bytes(manifest)
            cmd = [sys.executable, str(Path(__file__).with_name('shadow_retry.py')), str(root),
                   str(spec), digest(manifest), '--session', DATE, '--as-of-utc', AS_OF]
            first = subprocess.check_output(cmd)
            second = subprocess.check_output(cmd)
            self.assertEqual(first, second)
            result = json.loads(second)
            self.assertEqual(result['status'], 'SOURCE_RESTRICTION_MANUAL_REVIEW')
            self.assertEqual([r['status'] for r in result['recorded_attempts']], ['HTTP_307', 'TIMEOUT'])
            self.assertEqual(result['proposed_taipei'], [])


if __name__ == '__main__':
    unittest.main()
