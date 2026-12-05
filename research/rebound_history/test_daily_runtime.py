"""Synthetic regression tests for the offline candidate runtime."""
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
import tempfile
from zipfile import ZipFile
import unittest
from unittest.mock import patch

import daily_runtime as runtime
from evidence_schema import unique_json
from forward_review import canonical
from pit_guard import as_utc
from runtime_sources import API, WEB, MONTHLY_FORMAT, acquisition, crosscheck, decode, roc_date
from shadow import MODE, STUDY_ID
from shadow_sources import digest

DAY = '2025-03-06'
TARGET = '2025-03-07'
RECEIVED = '2025-03-07T07:00:00Z'
CUTOFF = '2025-03-07T08:00:00Z'
PIN = 'a' * 64
QUOTE = API + 'indicesReport/MI_5MINS_HIST'
MARKET = WEB + 'exchangeReport/FMTQIK?response=open_data'
OHLC = {'Date': '1140307', 'OpeningIndex': '100.0', 'HighestIndex': '103.0',
        'LowestIndex': '99.0', 'ClosingIndex': '101.0'}
CSV = ('日期,成交股數,成交金額,成交筆數,發行量加權股價指數,漲跌點數\r\n'
       '"1140307","32","2000","25","101.0","+1"\r\n').encode()


def save(root, name, item):
    raw = item if isinstance(item, bytes) else canonical(item)
    (root / name).write_bytes(raw)
    return digest(raw)


def annual_calendar(root, day=TARGET, closed=()):
    year = day[:4]
    original = {'stat': 'ok', 'date': year + '0101', 'queryYear': int(year),
                'fields': ['日期', '名稱', '說明'], 'data': list(closed)}
    review = {'schema_version': 1, 'kind': 'ANNUAL_CALENDAR', 'year': int(year),
              'conclusion': 'CALENDAR_REVIEWED', 'edition': 'synthetic',
              'source': 'annual.json', 'source_sha256': save(root, 'annual.json', original),
              'source_url': WEB + 'holidaySchedule/holidaySchedule?response=json&date=' + year + '0101',
              'acquired_at_utc': year + '-01-01T05:00:00Z',
              'reviewed_at_utc': year + '-01-02T05:00:00Z',
              'valid_until_utc': year + '-12-31T00:00:00Z', 'reviewer': 'synthetic reviewer'}
    return {'date': day, 'status': 'CONFIRMED_SESSION', 'review': 'annual-review.json',
            'review_sha256': save(root, 'annual-review.json', review)}


def monthly_source(dataset, day, *, reference=None, include=True):
    from series import PRICE, TURN
    day = date.fromisoformat(day)
    stamp = (reference or day.isoformat()).replace('-', '')
    path = ('TAIEX/MI_5MINS_HIST' if dataset == '11755' else 'afterTrading/FMTQIK')
    notes = (['當日統計資訊含大盤、零股、盤後定價及鉅額交易，不含拍賣、標購。',
              '外幣成交值係以本公司當日下午3時30分公告匯率換算後加入成交金額。'] if include else
             ['當日統計資訊含一般、零股、盤後定價，不含鉅額、拍賣、標購。', '不加計外幣交易證券交易金額。'])
    numbers = ['100', '103', '99', '101'] if dataset == '11755' else ['32', '2000', '25', '101', '+1']
    body = canonical({'stat': 'OK', 'date': stamp, 'fields': PRICE if dataset == '11755' else TURN,
                      'data': [[f'{day.year-1911:03d}/{day:%m/%d}', *numbers]], 'notes': notes})
    return WEB + f'rwd/zh/{path}?date={stamp}&response=json', body


def wrapped(body, url=QUOTE, code=200, **extra):
    receipt = canonical({'url': url, 'effective_url': url, 'started_at_utc': '2025-03-07T06:58:00Z',
                         'completed_at_utc': RECEIVED, 'headers': {'content-type': 'application/json'},
                         'status': code, 'bytes': len(body), 'sha256': digest(body), **extra})
    return {'dataset': '11755', 'format': 'JSON', 'url': url, 'acquisition': 'HTTP',
            'recorded_at_utc': RECEIVED, 'body_sha256': digest(body),
            'receipt_sha256': digest(receipt)}, receipt


class DistributionTests(unittest.TestCase):
    def test_formats_crosscheck_without_independent_claim(self):
        body = canonical([OHLC])
        entry, receipt = wrapped(body)
        q = acquisition(entry, body, receipt, TARGET, as_utc(CUTOFF))
        market, _ = decode('11672', 'CSV', MARKET, CSV)
        self.assertEqual(market[TARGET]['amount'], 2000)
        audit = crosscheck([q, {'dataset': '11672', 'rows': market}], TARGET)
        self.assertEqual(audit['status'], 'MATCH')
        self.assertFalse(audit['independent_providers'])
        self.assertFalse(q['research_admitted'])

    def test_index_total_requires_exact_price_index_name(self):
        fields = ['日期', '指數', '收盤指數', '漲跌', '漲跌點數', '漲跌百分比', '特殊處理註記']
        row = dict(zip(fields, ['1140307', '發行量加權股價報酬指數', '130', '+', '1', '1', '']))
        result, _ = decode('11555', 'JSON', API + 'exchangeReport/MI_INDEX', canonical([row]))
        self.assertEqual(result, {})
        row['指數'] = '發行量加權股價指數'
        result, _ = decode('11555', 'JSON', API + 'exchangeReport/MI_INDEX', canonical([row]))
        self.assertEqual(result[TARGET]['close'], '130')

    def test_wrong_date_and_month_do_not_replace_target(self):
        body = canonical([OHLC])
        e, receipt = wrapped(body)
        t = as_utc(CUTOFF)
        self.assertEqual(acquisition(e, body, receipt, DAY, t)['evidence_status'], 'NO_ROW')
        self.assertEqual(acquisition(e, body, receipt, '2025-03-08', t)['evidence_status'], 'STALE')
        self.assertEqual(acquisition(e, body, receipt, '2025-02-28', t)['evidence_status'], 'WRONG_MONTH')
        self.assertEqual(roc_date('114/03/07'), TARGET)
        with self.assertRaises(ValueError):
            roc_date('1140229')

    def test_duplicate_missing_field_future_and_bad_bounds(self):
        for malformed in ([OHLC, OHLC], [{**OHLC, 'LowestIndex': '105'}],
                          [{**OHLC, 'OpeningIndex': '15元'}],
                          [{k: v for k, v in OHLC.items() if k != 'ClosingIndex'}]):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                decode('11755', 'JSON', QUOTE, canonical(malformed))
        body = canonical([{**OHLC, 'Date': '1140308'}])
        e, receipt = wrapped(body)
        with self.assertRaisesRegex(ValueError, 'follows acquisition'):
            acquisition(e, body, receipt, TARGET, as_utc(CUTOFF))

    def test_bad_units_and_unapproved_urls_rejected(self):
        with self.assertRaisesRegex(ValueError, 'units'):
            decode('11672', 'CSV', MARKET, CSV.decode().replace('成交金額', '成交金額(千元)').encode())
        for suffix in ('?date=20250307', '#tag', '/'):
            with self.assertRaisesRegex(ValueError, 'allowlisted'):
                decode('11755', 'JSON', QUOTE + suffix, canonical([OHLC]))

    def test_hash_forgery_and_restricted_response(self):
        e, receipt = wrapped(b'restricted', code=307)
        r = acquisition(e, b'restricted', receipt, TARGET, as_utc(CUTOFF))
        self.assertEqual(r['evidence_status'], 'SOURCE_RESTRICTION_MANUAL_REVIEW')
        self.assertEqual(r['rows'], {})
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            acquisition(e, b'changed', receipt, TARGET, as_utc(CUTOFF))
        with self.assertRaisesRegex(ValueError, 'pinned original'):
            acquisition(e, b'restricted', receipt + b' ', TARGET, as_utc(CUTOFF))

    def test_manual_import_never_synthesizes_receipt_or_admission(self):
        e = {'dataset': '11672', 'format': 'CSV', 'url': MARKET, 'acquisition': 'MANUAL_DOWNLOAD',
             'recorded_at_utc': RECEIVED, 'body_sha256': digest(CSV), 'imported_by': 'synthetic operator'}
        r = acquisition(e, CSV, None, TARGET, as_utc(CUTOFF))
        self.assertEqual(r['evidence_status'], 'CANDIDATE_ONLY')
        self.assertEqual(r['http']['status'], 'UNKNOWN')
        self.assertEqual(r['downloaded_at_utc'], 'UNKNOWN')
        self.assertFalse(r['research_admitted'])
        with self.assertRaisesRegex(ValueError, 'synthetic HTTP'):
            acquisition(e, CSV, b'{}', TARGET, as_utc(CUTOFF))

    def test_s07_manual_monthly_json_uses_verified_routes_and_preserves_raw_metadata(self):
        for dataset in ('11755', '11672'):
            url, body = monthly_source(dataset, '2024-11-15')
            entry = {'dataset': dataset, 'format': MONTHLY_FORMAT, 'url': url,
                     'acquisition': 'MANUAL_DOWNLOAD', 'imported_by': 'synthetic operator',
                     'downloaded_at_utc': '2024-12-01T00:00:00Z',
                     'recorded_at_utc': RECEIVED, 'body_sha256': digest(body)}
            with self.subTest(dataset=dataset):
                result = acquisition(entry, body, None, '2024-11-15', as_utc(CUTOFF))
                self.assertEqual(result['evidence_status'], 'CANDIDATE_ONLY')
                self.assertEqual(result['report_reference'], '2024-11-15')
                self.assertEqual(result['imported_by'], 'synthetic operator')
                self.assertEqual(result['http']['status'], 'UNKNOWN')
                self.assertEqual(result['body_sha256'], digest(body))
                self.assertFalse(result['research_admitted'])
                self.assertEqual(acquisition(entry, body, None, TARGET, as_utc(CUTOFF))['evidence_status'],
                                 'WRONG_MONTH')
                for bad in (url.replace('20241115', '20241114'), url.replace('response=json', 'response=csv'),
                            url + '&proxy=yes', url.replace('www.twse.com.tw', 'example.invalid')):
                    with self.assertRaises(ValueError):
                        acquisition({**entry, 'url': bad}, body, None, TARGET, as_utc(CUTOFF))

    def test_s07_monthly_wrong_unit_duplicate_and_wrong_day(self):
        url, body = monthly_source('11672', TARGET)
        item = unique_json(body)
        for changes in ({'fields': [*item['fields'][:2], '成交金額（千元）', *item['fields'][3:]]},
                        {'data': item['data'] * 2}, {'data': [['114/02/07', *item['data'][0][1:]]]}):
            with self.assertRaises(ValueError):
                decode('11672', MONTHLY_FORMAT, url, canonical({**item, **changes}))

    def test_market_financing_cannot_use_11680(self):
        body = canonical([{'個股': 'synthetic'}])
        e, receipt = wrapped(body, API + 'exchangeReport/MI_MARGN')
        r = acquisition({**e, 'dataset': '11680'}, body, receipt, TARGET, as_utc(CUTOFF))
        self.assertEqual(r['evidence_status'], 'REFERENCE_ONLY')
        self.assertEqual(r['rows'], {})


class QualificationTests(unittest.TestCase):
    def test_calendar_demands_verified_day_expiry_and_sticky_restriction(self):
        cut = as_utc(CUTOFF)
        value = {'date': TARGET, 'status': 'MANUAL_SINGLE_SESSION'}
        self.assertEqual(runtime.calendar_gate(value, TARGET, cut), 'UNCONFIRMED_SESSION')
        self.assertEqual(runtime.calendar_gate(value, TARGET, cut, True, verified=value),
                         'SOURCE_RESTRICTION_MANUAL_REVIEW')
        self.assertEqual(runtime.calendar_gate(value, TARGET, cut, verified=value), 'MANUAL_SINGLE_SESSION')
        with self.assertRaisesRegex(ValueError, 'exact date'):
            runtime.calendar_gate(value, '2025-03-10', cut, verified=value)
        value['status'] = 'CONFIRMED_SESSION'
        verified = {'year': 2025, 'valid_through': as_utc(RECEIVED), 'closed': {}}
        self.assertEqual(runtime.calendar_gate(value, TARGET, cut, verified=verified), 'STALE_CALENDAR')

    def test_s03_does_not_confuse_values_with_scope_or_change_frozen_signal(self):
        day = date.fromisoformat(TARGET)
        dates = [(day - timedelta(days=20-i)).isoformat() for i in range(21)]
        scope = dict(market='LISTED', block_trades='INCLUDED', foreign_currency='INCLUDED',
                     unit='TWD', trade_types='REGULAR')
        vector = [dict(date=d, amount=2000, receipt_sha256=PIN, scope=scope.copy(),
                       scope_evidence_sha256=PIN, session_specific=True, edition='OPEN') for d in dates]
        self.assertEqual(runtime.turnover_quality(TARGET, dates, vector)['quality'], 'UNVERIFIED')
        vector[0]['scope']['block_trades'] = 'EXCLUDED'
        result = runtime.turnover_quality(TARGET, dates, vector, False)
        self.assertEqual(result['quality'], 'UNVERIFIED')
        self.assertIs(result['frozen_signal'], False)
        self.assertEqual(len(result['prior20']), 20)
        vector[0]['session_specific'] = False
        self.assertEqual(runtime.turnover_quality(TARGET, dates, vector)['quality'], 'UNVERIFIED')
        with self.assertRaises(ValueError):
            runtime.turnover_quality(TARGET, dates, vector[1:])


class DailyTransactionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.evidence = self.root / 'evidence'
        self.evidence.mkdir()
        self.out = self.root / 'runtime'
        self.plan = {'schema_version': 1, 'mode': 'REHEARSE_APPROVED_ENGINE', 'date': TARGET,
                     'as_of_utc': CUTOFF, 'decision_cutoff_utc': CUTOFF, 'previous_release': None,
                     'calendar': annual_calendar(self.evidence),
                     'imports': [], 'engine': {'evidence_root': '.', 'manifest': 'engine.json',
                                              'manifest_sha256': PIN}}

    def execute(self, plan, **kwargs):
        path = self.root / 'plan.json'
        data = canonical(plan)
        path.write_bytes(data)
        return runtime.run(self.evidence, path, digest(data), self.out, **kwargs)

    @staticmethod
    def observe_fixture(*args):
        day, cutoff, _, output, _ = args[-5:]
        date_value = date.fromisoformat(day)
        record = {'date': day, 'as_of_utc': cutoff, 'mode': MODE, 'study_id': STUDY_ID,
                  'signals': [{'key': 'high_turnover_fall', 'trigger': None}]}
        version = output / STUDY_ID / 'decisions' / day / digest(canonical(record))
        version.mkdir(parents=True, exist_ok=True)
        (version / 'shadow.json').write_bytes(canonical(record))
        rows = [{'date': (date_value - timedelta(days=20-i)).isoformat(),
                 'turnover': 1000, 'sources': {'turnover': PIN}} for i in range(21)]
        (version / 'warmup.json').write_bytes(canonical({'sessions': rows}))
        return version

    def test_complete_replay_deduplication_atomic_interruption_and_cas(self):
        with (patch.object(runtime, 'observe', side_effect=self.observe_fixture),
              patch.object(runtime, 'track') as tracking, patch.object(runtime, '_render_ui')):
            first = self.execute(self.plan)
            self.assertEqual(self.execute(self.plan), first)
            prior = (self.out / 'CURRENT').read_bytes()
            original = (first / 'result.json').read_bytes()
            update = {**deepcopy(self.plan), 'previous_release': first.name,
                      'as_of_utc': '2025-03-07T09:00:00Z'}
            def fail():
                raise RuntimeError('synthetic crash before pointer')
            with self.assertRaisesRegex(RuntimeError, 'synthetic crash'):
                self.execute(update, before_switch=fail)
            self.assertEqual((self.out / 'CURRENT').read_bytes(), prior)
            result = self.execute(update)
            self.assertNotEqual(result, first)
            self.assertEqual(self.execute(update), result)
            self.assertEqual((first / 'result.json').read_bytes(), original)
            self.assertEqual(unique_json((result / 'result.json').read_bytes())['observation_days'], 1)
            self.assertTrue(tracking.called)
            with self.assertRaisesRegex(ValueError, 'prior daily'):
                self.execute({**update, 'as_of_utc': '2025-03-07T10:00:00Z'})

    def test_missing_engine_evidence_preserves_current_pointer(self):
        with (patch.object(runtime, 'observe', side_effect=self.observe_fixture),
              patch.object(runtime, 'track'), patch.object(runtime, '_render_ui')):
            first = self.execute(self.plan)
        update = {**self.plan, 'previous_release': first.name, 'as_of_utc': '2025-03-07T09:00:00Z'}
        with (patch.object(runtime, 'observe', side_effect=ValueError('missing eligible price')),
              patch.object(runtime, '_render_ui')):
            report = self.execute(update)
        self.assertEqual((self.out / 'CURRENT').read_text().strip(), first.name)
        self.assertIn('missing eligible price', (report / 'result.json').read_text())

    def test_unapproved_format_never_calls_engine(self):
        with patch.object(runtime, 'observe') as observer:
            dest = self.execute({**self.plan, 'mode': 'ISOLATED_ONLY'})
        self.assertFalse(observer.called)
        self.assertFalse((self.out / 'CURRENT').exists())
        self.assertEqual(unique_json((dest / 'result.json').read_bytes())['status'], 'BLOCKED')

    def isolated_result(self, **changes):
        plan = {**self.plan, 'mode': 'ISOLATED_ONLY', **changes}
        return unique_json((self.execute(plan) / 'result.json').read_bytes())

    def test_s05_and_s06_reject_reported_unrelated_file_and_weekends(self):
        file = 'unrelated.txt'
        pin = save(self.evidence, file, b'Not a TWSE report or review.')
        day = date.fromisoformat(TARGET)
        dates = [(day - timedelta(days=i)).isoformat() for i in range(20, -1, -1)]
        scope = dict(market='TWSE_LISTED', block_trades='INCLUDED', foreign_currency='INCLUDED',
                     unit='TWD', trade_types='REGULAR')
        vector = [dict(date=d, amount=2000, receipt_sha256=PIN, scope=scope,
                       scope_evidence=file, scope_evidence_sha256=pin, session_specific=True,
                       edition='OPEN') for d in dates]
        legacy = {'date': TARGET, 'status': 'MANUAL_SINGLE_SESSION', 'evidence': file,
                  'evidence_sha256': pin, 'reviewed_at_utc': RECEIVED}
        result = self.isolated_result(calendar=legacy, turnover_vector=vector, turnover_dates=dates)
        self.assertEqual(result['calendar_status'], 'UNCONFIRMED_SESSION')
        self.assertEqual(result['calendar_evidence']['qualification'], 'LEGACY_REFERENCE_ONLY')
        self.assertEqual(result['turnover_quality']['quality'], 'UNVERIFIED')
        self.assertFalse((self.out / 'CURRENT').exists())

    def scope_fixture(self, *, mismatch=False):
        day = date.fromisoformat(TARGET)
        dates = [(day - timedelta(days=i)).isoformat() for i in range(45, -1, -1)
                 if (day - timedelta(days=i)).weekday() < 5][-21:]
        rows, imports = [], []
        for d in dates:
            included = not (mismatch and d == dates[0])
            url, body = monthly_source('11672', d, include=included)
            entry, receipt = wrapped(body, url)
            paths = {'body': d + '.body', 'receipt': d + '.http'}
            save(self.evidence, paths['body'], body)
            save(self.evidence, paths['receipt'], receipt)
            imports.append({**entry, **paths, 'dataset': '11672', 'format': MONTHLY_FORMAT})
            scope = dict(market='TWSE_LISTED', block_trades='INCLUDED' if included else 'EXCLUDED',
                         foreign_currency='INCLUDED' if included else 'EXCLUDED', unit='TWD',
                         trade_types='REGULAR_ODD_LOT_AFTER_HOURS_EXCLUDING_AUCTION_TENDER')
            review = {'schema_version': 1, 'kind': 'TURNOVER_SCOPE', 'date': d,
                      'scope': scope, 'conclusion': 'NOTES_APPLY_TO_SESSION', 'edition': digest(body),
                      'source_url': url, 'source_sha256': digest(body), 'receipt_sha256': digest(receipt),
                      'reviewer': 'synthetic reviewer', 'reviewed_at_utc': RECEIVED}
            name = d + '.review'
            rows.append({'date': d, 'amount': 2000, 'scope': scope, 'edition': digest(body),
                         'receipt_sha256': digest(receipt), 'session_specific': True,
                         'scope_evidence': name, 'scope_evidence_sha256': save(self.evidence, name, review)})
        return {'turnover_dates': dates, 'turnover_vector': rows, 'imports': imports}

    def test_s05_preserves_true_match_mismatch_and_freezes_signal_separately(self):
        matched = self.isolated_result(**self.scope_fixture())['turnover_quality']
        self.assertEqual(matched['quality'], 'MATCH')
        self.assertEqual(len(matched['prior20']), 20)
        self.assertIsNone(matched['frozen_signal'])
        self.assertEqual(matched['frozen_multiple'], '1.4')
        self.assertTrue((self.out / 'local-evidence' / matched['numerator']['scope_evidence_sha256'] /
                         'original').is_file())
        mismatched = self.isolated_result(**self.scope_fixture(mismatch=True))['turnover_quality']
        self.assertEqual(mismatched['quality'], 'MISMATCH')
        self.assertEqual(mismatched['conflict_axes'], ['block_trades', 'foreign_currency'])
        self.assertEqual(matched['prior20'][0]['amount'], mismatched['prior20'][0]['amount'])

    def test_s05_no_match_with_forged_receipt_unrelated_review_or_omitted_session(self):
        fixture = self.scope_fixture()
        for field, replacement in [('receipt_sha256', PIN), ('edition', 'forged'), ('amount', 2001),
                                   ('scope_evidence', 'unrelated.txt')]:
            plan = deepcopy(fixture)
            row = plan['turnover_vector'][0]
            row[field] = replacement
            if field == 'scope_evidence':
                row['scope_evidence_sha256'] = save(self.evidence, replacement, b'unrelated')
            with self.subTest(field=field):
                self.assertEqual(self.isolated_result(**plan)['turnover_quality']['quality'], 'UNVERIFIED')
        moved = '2025-02-01'
        fixture['turnover_dates'][0] = moved
        fixture['turnover_vector'][0]['date'] = moved
        self.assertEqual(self.isolated_result(**fixture)['turnover_quality']['quality'], 'UNVERIFIED')

    def test_s06_single_day_requires_matching_official_fields_date_reviewer_and_clock(self):
        source = 'single.body'
        review_file = 'single.review'
        review = {'schema_version': 1, 'kind': 'SINGLE_SESSION', 'date': TARGET, 'conclusion': 'TRADED',
                  'source_url': QUOTE, 'dataset': '11755', 'format': 'JSON', 'source': source,
                  'source_sha256': save(self.evidence, source, canonical([OHLC])),
                  'acquired_at_utc': RECEIVED, 'reviewed_at_utc': RECEIVED, 'reviewer': 'synthetic reviewer'}
        calendar = {'date': TARGET, 'status': 'MANUAL_SINGLE_SESSION', 'review': review_file}
        def evaluate(changes):
            return self.isolated_result(calendar={**calendar, 'review_sha256':
                save(self.evidence, review_file, {**review, **changes})})['calendar_status']
        self.assertEqual(evaluate({}), 'MANUAL_SINGLE_SESSION')
        for change in ({'date': DAY}, {'source_url': 'https://example.invalid/'}, {'source_sha256': PIN},
                       {'reviewer': ''}, {'reviewed_at_utc': '2025-03-07T09:00:00Z'},
                       {'source_sha256': save(self.evidence, 'other.body', b'unrelated'),
                        'source': 'other.body'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                evaluate(change)

    def test_s06_annual_version_binds_year_closure_and_expiry(self):
        entry = annual_calendar(self.evidence, closed=[[TARGET, '臨時休市', '臨時公告']])
        self.assertEqual(self.isolated_result(calendar=entry)['calendar_status'], 'UNCONFIRMED_SESSION')
        self.assertEqual(self.isolated_result(calendar={**entry, 'status': 'EMERGENCY_CLOSED'})['calendar_status'],
                         'EMERGENCY_CLOSED')
        review = unique_json((self.evidence / entry['review']).read_bytes())
        changed = {**entry, 'review_sha256': save(self.evidence, entry['review'],
                                                  {**review, 'valid_until_utc': RECEIVED})}
        self.assertEqual(self.isolated_result(calendar=changed)['calendar_status'], 'STALE_CALENDAR')
        changed = {**entry, 'review_sha256': save(self.evidence, entry['review'], {**review, 'year': 2024})}
        with self.assertRaisesRegex(ValueError, 'year'):
            self.isolated_result(calendar=changed)

    def test_archived_restriction_sticks_on_future_runs(self):
        url = WEB + 'holidaySchedule/holidaySchedule?response=json&date=20250101'
        body = b'upstream synthetic 307'
        e, receipt = wrapped(body, url, 307)
        (self.evidence / 'raw.body').write_bytes(body)
        (self.evidence / 'raw.json').write_bytes(receipt)
        plan = {**self.plan, 'mode': 'ISOLATED_ONLY'}
        self.execute({**plan, 'imports': [{**e, 'dataset': 'CALENDAR_RESTRICTION',
                                          'format': 'HTTP', 'body': 'raw.body', 'receipt': 'raw.json'}]})
        out = self.execute(plan)
        result = unique_json((out / 'result.json').read_bytes())
        self.assertEqual(result['calendar_status'], 'SOURCE_RESTRICTION_MANUAL_REVIEW')


class FullSyntheticRuntimeTests(unittest.TestCase):
    """Use real engine/track/UI entry points with wholly synthetic archived inputs."""

    def test_two_complete_days_and_late_version_through_engine(self):
        from shadow import THRESHOLDS
        from series import PRICE, TURN
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            evidence = root / 'evidence'
            evidence.mkdir()
            (evidence / 'base').mkdir()
            (evidence / 'raw').mkdir()
            store = root / 'store'
            start = date(2021, 1, 4)
            sessions = [start + timedelta(days=i) for i in range(190)
                        if (start + timedelta(days=i)).weekday() < 5]
            historical, future = sessions[:120], sessions[120:122]
            last = historical[-1]
            future_string = [d.isoformat() for d in future]

            def roc(day):
                return f'{day.year-1911:03d}/{day:%m/%d}'

            def price_rows(kind, days, scope):
                dims = ['100','105','99','101'] if kind == 'ohlc' else ['1000','2000','100','101','0']
                return canonical({'stat': 'OK', 'date': scope.replace('-', ''),
                                  'fields': PRICE if kind == 'ohlc' else TURN,
                                  'data': [[roc(day), *dims] for day in days]})

            def receipt(url, body, when):
                return canonical({'url': url, 'effective_url': url, 'status': 200,
                                  'started_at_utc': when, 'completed_at_utc': when,
                                  'sha256': digest(body), 'bytes': len(body)})

            history = evidence / 'base' / 'history.zip'
            with ZipFile(history, 'w') as z:
                def archive(name, url, body):
                    z.writestr('raw/' + name + '.body', body)
                    z.writestr('raw/' + name + '.json', receipt(url, body, last.isoformat() + 'T06:30:00Z'))
                z.writestr('results/input_series.csv',
                    'date,open,high,low,close,turnover,margin_100m,foreign_futures_net_short,segment\n' +
                    ''.join(f'{day},100,105,99,101,2000,,-1,0\n' for day in historical))
                z.writestr('results/sessions.csv', 'date,state\n' + ''.join(
                    f'{day},' + ('SESSION_TWO_OFFICIAL_REPORTS' if day in historical else 'WEEKEND_NO_TRADE_IN_REPORTS') + '\n'
                    for day in (start + timedelta(days=i) for i in range((last-start).days+1))))
                z.writestr('results/summary.json', canonical({'margin_excluded_by_review': []}))
                for month in sorted({day.isoformat()[:7] for day in historical}):
                    rows = [day for day in historical if day.isoformat()[:7] == month]
                    when = month + '-01'
                    for kind, path in (('ohlc', 'indicesReport/MI_5MINS_HIST'),
                                       ('turnover', 'exchangeReport/FMTQIK')):
                        archive(kind+'/'+month, WEB+path+'?date='+when.replace('-', '')+'&response=json',
                                price_rows(kind, rows, when))
                for day in historical:
                    archive('margin/'+day.isoformat(), WEB+'exchangeReport/MI_MARGN?date='+day.strftime('%Y%m%d')+
                            '&response=json&selectType=MS', canonical({'stat':'很抱歉，沒有符合條件的資料'}))
                fut = ('日期,商品名稱,身份別,多方未平倉口數,空方未平倉口數,多空未平倉口數淨額\n' +
                       ''.join(f'{day:%Y/%m/%d},臺股期貨,外資及陸資,2,1,1\n' for day in historical)).encode()
                archive('futures/2021', 'https://www.taifex.com.tw/cht/3/futContractsDateDown?'
                        'queryStartDate=2021/01/01&queryEndDate='+last.strftime('%Y/%m/%d')+'&commodityId=TXF', fut)

            # This toy archive exercises the loader and outputs; real R3.6 is tested separately.
            script = (f'LABELS = {dict(THRESHOLDS)!r}\n'
                      'def indicators(rows):\n'
                      '    return [dict(r, k=50, d=50, ma60=101, ma120=101, high20=105, '
                      'drawdown20=-0.03, day_return=0.01, turnover_prev20=2000, down_streak=0) for r in rows]\n'
                      'def signals(rows, i):\n'
                      '    return dict.fromkeys(LABELS, None)\n').encode()
            frozen = evidence / 'base' / 'frozen.zip'
            with ZipFile(frozen, 'w') as z:
                z.writestr('tools/backtest.py', script)
                z.writestr('data/r25_frozen_rules.json', canonical({
                    'signal_keys': list(THRESHOLDS), 'basis_as_of': '2021-01-04',
                    'files_sha256': {'tools/backtest.py': digest(script)}}))
            sources = []
            def add(name, kind, scope, url, body, when):
                r = receipt(url, body, when)
                (evidence/'raw'/f'{name}.body').write_bytes(body)
                (evidence/'raw'/f'{name}.json').write_bytes(r)
                sources.append({'kind': kind, 'scope': scope, 'member': 'raw/'+name, 'receipt_sha256': digest(r)})
            cal_body = canonical({'stat':'ok','date':'20210101','queryYear':2021,'fields':['日期','名稱','說明'],'data':[]})
            add('calendar', 'calendar', '2021', WEB+'holidaySchedule/holidaySchedule?date=20210101&response=json',
                cal_body, '2021-01-01T05:00:00Z')
            for day in future:
                ds = day.isoformat()
                for kind, path in (('ohlc', 'rwd/zh/TAIEX/MI_5MINS_HIST'), ('turnover', 'rwd/zh/afterTrading/FMTQIK')):
                    add(kind+ds, kind, ds, WEB+path+'?date='+day.strftime('%Y%m%d')+'&response=json',
                        price_rows(kind, [day], ds), ds+'T06:30:00Z')
            manifest = canonical({'schema_version':1,'mode':MODE,'study_id':STUDY_ID,'sources':sources,
                                  'history_sha256':digest(history.read_bytes()), 'frozen_sha256':digest(frozen.read_bytes())})
            (evidence/'engine.json').write_bytes(manifest)
            plan_path = root/'plan.json'

            def run(day, parent=None, late_pin=None):
                cutoff = day + ('T09:00:00Z' if late_pin else 'T07:00:00Z')
                record = {'schema_version':1,'mode':'REHEARSE_APPROVED_ENGINE','date':day,
                          'as_of_utc':cutoff,'decision_cutoff_utc':day+'T08:00:00Z','previous_release':parent,
                          'imports':[], 'calendar': annual_calendar(evidence, day),
                          'engine': {'evidence_root':'.','manifest':'engine.json','manifest_sha256':digest(manifest),
                                     'previous_decision_sha256':late_pin}}
                raw = canonical(record)
                plan_path.write_bytes(raw)
                return runtime.run(evidence, plan_path, digest(raw), store)

            first = run(future_string[0])
            self.assertTrue((first/'SHADOW.html').is_file())
            self.assertEqual(run(future_string[0]), first)
            second = run(future_string[1], first.name)
            current = next((second/'versions').glob(f'*/decisions/{future_string[1]}/*/shadow.json'))
            third = run(future_string[1], second.name, digest(current.read_bytes()))
            result = unique_json((third/'result.json').read_bytes())
            self.assertEqual(result['observation_days'], 2)
            self.assertFalse(result['official_admitted'])
            self.assertIsNone(result['turnover_quality']['frozen_signal'])
            self.assertEqual(len(list((third/'versions').rglob('shadow.json'))), 3)
            self.assertTrue(any('MATURED_SHADOW_ONLY' in f.read_text()
                                for f in (third/'versions').rglob('outcomes.json')))


if __name__ == '__main__':
    unittest.main()
