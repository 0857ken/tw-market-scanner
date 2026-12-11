"""Product-layer failures and approved real-source replay."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, timedelta
import os
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


import product_daily as daily
import daily_runtime
from daily_sources import Capture, events, night, night_session, session_dates
from render import digest
from pit_guard import as_utc


class ProductPolicyTests(unittest.TestCase):
    def test_privacy_manifest_prohibits_transport_metadata(self):
        daily.validate_display(b'<html>private product only</html>')
        for content in (b'{"cookie":"secret"}', b'/workspace/private', b'{"header_pairs":[]}',
                        b'a'*(daily.MAX_PAGE+1)):
            with self.assertRaises(ValueError):
                daily.validate_display(content)

    def test_cross_year_needs_both_source_years_and_excludes_holidays(self):
        start,end=date(2026,12,31),date(2027,1,4)
        with self.assertRaisesRegex(ValueError,'2027'):
            session_dates(start,end,{'2026':{}})
        self.assertEqual(session_dates(start,end,{'2027':{date(2027,1,1)}}),['2027-01-04'])
        self.assertEqual(session_dates(start,date(2027,1,3),{'2027':{date(2027,1,1)}}),[])


@unittest.skipUnless(os.environ.get('PRODUCT_R4A'), 'needs sealed R4-A original')
class OriginalReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=TemporaryDirectory(prefix='r4b-test-')
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root=Path(cls.temp.name)
        cls.store=cls.root/'store'
        cls.capture=cls.root/'capture'
        cls.baseline=daily.initialize(cls.store,Path(os.environ['PRODUCT_R4A']),os.environ['PRODUCT_R4A_SHA256'],cls.capture)
        cls.base=daily.read_object(cls.store,'baselines',cls.baseline)

    def release(self, filename, expected=None, hook=None):
        plan=self.capture/filename
        return daily.update(self.store,self.baseline,self.capture,plan,digest(plan.read_bytes()),expected,hook=hook)

    def manifest(self,key,name):
        return daily.jsonfile(self.store/'generations'/key/name)

    def test_sealed_early_late_recovery_concurrency_and_isolated_rollback(self):
        def fail(stage):
            if stage==self.stage:
                raise OSError(stage)

        self.stage='before_write'
        with self.assertRaises(OSError):
            self.release('plan.json',hook=fail)
        self.assertIsNone(daily._read_pointer(self.store))
        write=daily_runtime._file
        def partial(path,data):
            if path.name=='index.html':
                path.write_bytes(data[:500])
                raise OSError('partial display write')
            write(path,data)
        with patch.object(daily_runtime,'_file',side_effect=partial),self.assertRaisesRegex(OSError,'partial'):
            self.release('plan.json')
        self.assertIsNone(daily._read_pointer(self.store))
        early=self.release('plan.json')
        early_m=self.manifest(early,'market_manifest.json')
        self.assertIsNone(early_m['rows'][-1]['foreign_futures_net_short'])
        self.assertIsNone(early_m['rows'][-1]['turnover'])
        self.assertEqual(self.release('plan.json'),early)
        self.stage='before_switch'
        with self.assertRaises(OSError):
            self.release('plan-evening.json',early,fail)
        self.assertEqual(daily._read_pointer(self.store),early)
        with ThreadPoolExecutor(max_workers=2) as pool:
            late1,late2=pool.map(lambda _:self.release('plan-evening.json',early),range(2))
        self.assertEqual(late1,late2)
        self.assertNotEqual(late1,early)
        self.assertEqual(daily._read_pointer(self.store),late1)
        self.assertEqual(self.release('plan.json'),early)
        self.assertEqual(daily._read_pointer(self.store),late1)
        market=self.manifest(late1,'market_manifest.json')
        day=market['rows'][-1]
        expected=daily.jsonfile(self.capture/'market-by-session.json')
        for actual,saved in zip(market['rows'],expected,strict=True):
            self.assertEqual(actual['date'],saved['date'])
            for field in ('open','high','low','close'):
                self.assertEqual(actual[field],float(saved[field]))
            self.assertEqual(actual['turnover'],saved['turnover_TWD'])
            self.assertEqual(actual['foreign_futures_net_short'],saved['txf_net_short_contracts'])
        self.assertFalse(market['research_admitted'])
        self.assertIsNone(day['margin_100m'])
        self.assertEqual(day['margin_quote']['margin_identity_delta_thousand'],-1)
        self.assertEqual(market['rows'][0]['margin_quote']['margin_identity_delta_thousand'],-1)
        self.assertTrue(any(x['margin_revision'] for x in market['rows']))
        trial=market['calculations'][-1]
        self.assertEqual(trial['candidate_kd_count'],1441)
        self.assertEqual(trial['counts'],{'TRUE':2,'FALSE':7,'UNKNOWN':6})
        self.assertEqual(trial['turnover_quality'],'UNVERIFIED')
        archive_trials=daily.jsonfile(self.capture/'simulation-only.json')['days']
        for actual,saved in zip(market['calculations'],archive_trials,strict=True):
            self.assertEqual(actual['modes']['complete']['result']['states'],saved['result']['states'])
            for a,b in zip(actual['modes']['complete']['result']['kd'],saved['result']['kd'],strict=True):
                self.assertAlmostEqual(a,b,places=10)
        self.assertEqual(sorted(v['available'] for v in trial['window'].values()),[0,108,120,120,120])
        for kind,levels,known in (('complete',16,9),('close_only',14,2)):
            mode=trial['modes'][kind]
            self.assertEqual(sum(x[1] is not None for x in mode['levels']),levels)
            self.assertEqual(sum(v is not None for v in mode['result']['states'].values()),known)
        research=self.manifest(late1,'research_manifest.json')
        self.assertEqual(research,self.manifest(early,'research_manifest.json'))
        self.assertEqual((research['research_rows'],research['cells'],research['formal_samples']),(1211,105,0))
        events=self.manifest(late1,'event_manifest.json')
        self.assertEqual((len(events['entries']),len(events['days'])),(19,60))
        expected_statuses = {'OFFICIAL_TIME':4,'OFFICIAL_DATE':9,'UNVERIFIED':5,'TENTATIVE':1}
        self.assertEqual({state:sum(e['date_status']==state for e in events['entries'])
                          for state in expected_statuses}, expected_statuses)
        self.assertTrue(all(e['source_locator'] for e in events['entries'] if e['evidence']=='OFFICIAL_ORIGINAL'))
        self.assertTrue(all(e['date_status'] in ('TENTATIVE','UNVERIFIED') for e in events['entries']
                            if e['source_restricted']))
        self.assertIsNone(daily._read_pointer(self.store/'runtime-evidence'))
        runtime=next(p for p in (self.store/'runtime-evidence'/'diagnostics').iterdir() if p.name==market['diagnostic'])
        self.assertEqual((runtime/'result.json').read_bytes(),
                         (self.capture/'evening-runtime-result'/'result.json').read_bytes())
        staged=self.root/'display'
        daily.stage_display(self.store,late1,staged)
        self.assertEqual([p.name for p in staged.iterdir()],['index.html'])
        receipts=len(list((self.store/'receipts').iterdir()))
        daily.rollback(self.store,late1,early)
        self.assertEqual(daily._read_pointer(self.store),early)
        self.assertEqual(len(list((self.store/'receipts').iterdir())),receipts)
        self.assertEqual(self.manifest(late1,'research_manifest.json'),research)
        self.assertEqual(self.release('plan-evening.json',early),late1)
        sealed_plan=daily.jsonfile(self.capture/'plan-evening.json')
        for offset in (1,2):
            amended={**sealed_plan,'as_of_utc':(as_utc(sealed_plan['as_of_utc'])+timedelta(seconds=offset)).isoformat()}
            (self.capture/f'competing-{offset}.json').write_bytes(daily.canonical(amended))
        def writer(offset):
            try:
                return self.release(f'competing-{offset}.json',late1)
            except ValueError as exc:
                self.assertIn('compare-and-swap',str(exc))
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            chosen=[x for x in pool.map(writer,(1,2)) if x is not None]
        self.assertEqual(len(chosen),1)
        self.assertEqual(daily._read_pointer(self.store),chosen[0])
        self.assertEqual(self.manifest(chosen[0],'research_manifest.json'),research)
        path=self.store/'generations'/early/'index.html'
        path.write_bytes(path.read_bytes()+b'x')
        with self.assertRaisesRegex(ValueError,'generation changed'):
            daily.rollback(self.store,chosen[0],early)
        self.assertEqual(daily._read_pointer(self.store),chosen[0])

    def test_source_cutoff_and_invalid_manifest_reject(self):
        plan=self.capture/'plan.json'
        cap=Capture(self.capture,as_utc(daily.jsonfile(plan)['as_of_utc']))
        with self.assertRaisesRegex(ValueError,'after edition cutoff'):
            cap.read('TXFPM')
        raw=(self.capture/'raw'/'TXFPM.body').read_bytes()
        self.assertGreater(len(raw),0)
        with self.assertRaisesRegex(ValueError,'digest mismatch'):
            daily.sealed(self.capture/'raw'/'TXFPM.body','0'*64)
        with self.assertRaisesRegex(ValueError,'digest mismatch'):
            daily.update(self.store,self.baseline,self.capture,plan,'0'*64,None)

    def repin(self, root, filename, data):
        encoded = daily.canonical(data)
        (root/filename).write_bytes(encoded)
        sums = root/'SHA256SUMS'
        entries = dict(line.split('  ',1)[::-1] for line in sums.read_text().splitlines())
        entries[filename] = digest(encoded)
        sums.write_text(''.join(f'{sha}  {name}\n' for name,sha in entries.items()))
        daily.verify_capture(root,digest(sums.read_bytes()))
        as_of = daily.jsonfile(root/'plan-evening.json')['as_of_utc']
        return Capture(root,as_utc(as_of))

    def test_resealed_event_claims_require_real_rows_and_derived_holidays(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)/'copy'
            copytree(self.capture,root)
            original = daily.jsonfile(root/'calendar-60d.json')
            for label, changes in (
                ('wrong event', {'title':'合成事件'}),
                ('wrong date', {'source_date':'2026-12-11','taipei':'2026-12-11T21:30:00+08:00'}),
                ('wrong time', {'source_local_time':'09:30','taipei':'2026-12-10T22:30:00+08:00'}),
                ('wrong timezone', {'timezone':'America/Chicago','source_local_time':'07:30'}),
                ('missing title in source', {'title':'美國消費者物價指數（April 2040）'}),
                ('missing published time', {'source_local_time':None,'taipei':None}),
                ('same instant but wrong seconds', {'taipei':'2026-12-10T21:30:10+08:00'}),
            ):
                with self.subTest(label=label):
                    changed = deepcopy(original)
                    changed['events'][0].update(changes)
                    cap = self.repin(root,'calendar-60d.json',changed)
                    result = events(cap)['entries'][0]
                    self.assertEqual(result['date_status'],'UNVERIFIED')
                    self.assertIsNone(result['taipei'])
                    self.assertIsNone(result['source_locator'])

            changed = deepcopy(original)
            changed['events'][0].update(title='合成事件', source_date='2026-12-11',
                                       source_local_time='10:30', taipei='2026-12-11T23:30:00+08:00')
            changed['events'][2]['primary_content_archived'] = True
            holiday = next(e for e in changed['events'] if e['title']=='行憲紀念日')
            holiday['source_date'] = '2026-12-24'
            fake_closed = next(d for d in changed['taiwan_sessions'] if d['date']=='2026-12-24')
            fake_closed.update(status='CONFIRMED',session='CLOSED',reason='行憲紀念日')
            cap = self.repin(root,'calendar-60d.json',changed)
            result = events(cap)
            named = {e['title']:e for e in result['entries']}
            self.assertEqual(named['合成事件']['date_status'],'UNVERIFIED')
            self.assertEqual(named['行憲紀念日']['date_status'],'UNVERIFIED')
            self.assertEqual(result['entries'][2]['evidence'],'SOURCE_RESTRICTED')
            days = {d['date']:d for d in result['days']}
            self.assertEqual(days['2026-12-24']['session'],'EXPECTED_SESSION')
            self.assertEqual(days['2026-12-25']['session'],'CLOSED')

    def test_resealed_night_rejects_mutated_dates_slots_and_contracts(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)/'copy'
            copytree(self.capture,root)
            original = daily.jsonfile(root/'night-rows.json')
            early = Capture(root,as_utc(daily.jsonfile(root/'plan.json')['as_of_utc']))
            self.assertEqual(night(early),{'qualification':'UNVERIFIED','rows':[]})
            cap = self.repin(root,'night-rows.json',original)
            self.assertEqual(night(cap)['belongs_to'],'2026-12-10')
            self.assertEqual(night(cap)['trade_session'],
                             '2026-12-09T15:00:00+08:00/2026-12-10T05:00:00+08:00')
            for changes in (
                {'belongs_to':'2027-01-04','trade_session':'2027-01-01T15:00:00+08:00/2027-01-02T05:00:00+08:00'},
                {'belongs_to':'2026-12-09'},
                {'trade_session':'2026-12-10T08:45:00+08:00/2026-12-10T13:45:00+08:00'},
                {'rows':[['TX','202702',*original['rows'][0][2:]]]},
            ):
                with self.subTest(changes=changes):
                    cap = self.repin(root,'night-rows.json',original | changes)
                    self.assertEqual(night(cap),{'qualification':'UNVERIFIED','rows':[]})

    def test_night_header_crosses_weekend_and_holiday_but_rejects_day_session(self):
        # Synthetic header using the real format; only rule and annual calendar come from the archive.
        cap = Capture(self.capture,as_utc(daily.jsonfile(self.capture/'plan-evening.json')['as_of_utc']))
        raw, _, _ = cap.read('night')
        rule, _, _ = cap.read('nightRule')
        report = raw.decode().replace('2026/12/10','2027/01/04').replace('2026/12/09','2026/12/31')
        rule = rule.decode()
        finished = as_utc('2027-01-01T05:01:00+08:00')
        self.assertEqual(night_session(cap,report,rule,finished),
                         ('2027-01-04','2026-12-31T15:00:00+08:00/2027-01-01T05:00:00+08:00'))
        for invalid in (report.replace('2027/01/04','2027/01/01'),
                        report.replace('2027/01/04','2027/01/05'),
                        report.replace('2026/12/31','2027/01/02'),
                        report.replace('盤後交易時段行情表','一般交易時段行情表')):
            with self.assertRaises(ValueError):
                night_session(cap,invalid,rule,finished)
        with self.assertRaisesRegex(ValueError,'before the historical session ended'):
            night_session(cap,report,rule,as_utc('2027-01-01T04:59:00+08:00'))
