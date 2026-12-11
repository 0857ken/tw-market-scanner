"""Tests for the scenario export and the accepted source chain."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from render import ASSETS, archive, dataset, rows_from_csv, source_archives
from lab import build_references, official_event
from series import frozen


class CalendarTests(unittest.TestCase):
    def test_local_us_event_time_converts_to_next_taipei_date_in_winter(self):
        event = official_event('FOMC', 'Decision', '2026-12-09',
            'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm',
            moment='2026-12-09T14:00:00-05:00', status='OFFICIAL_TIME')
        self.assertEqual(event['taipei'], '2026-12-10T03:00:00+08:00')
        unknown = official_event('TWSE', 'Closure', '2026-12-25', 'https://www.twse.com.tw/test')
        self.assertIsNone(unknown['taipei'])
        self.assertIsNone(unknown['published_at'])

    def test_untrusted_or_inconsistent_confirmation_rejected(self):
        for spec in [
            ('CPI','2026-02-30','https://www.bls.gov/schedule',{}),
            ('CPI','2026-12-09','https://www.bls.gov.example/schedule',{}),
            ('CPI','2026-12-09','https://www.bls.gov/schedule',{'status':'ESTIMATED'}),
            ('CPI','2026-12-09','https://www.bls.gov/schedule',{'status':'OFFICIAL_TIME'}),
            ('CPI','2026-12-09','https://www.bls.gov/schedule',{'status':'OFFICIAL_TIME','moment':'2026-12-08T20:00:00Z'}),
        ]:
            with self.subTest(spec=spec),self.assertRaises(ValueError):
                official_event(spec[0], 'CPI', spec[1], spec[2], **spec[3])


@unittest.skipUnless(all(os.getenv(k) for k in ('PRODUCT_ORIGINAL','PRODUCT_ORIGINAL_SHA256','PRODUCT_R2','PRODUCT_R2_SHA256')),
                     'needs verified R1 and R2 originals')
class ArchiveScenarioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r1=Path(os.environ['PRODUCT_ORIGINAL'])
        cls.r2=Path(os.environ['PRODUCT_R2'])
        cls.data=dataset(cls.r1, os.environ['PRODUCT_ORIGINAL_SHA256'], r2=cls.r2, r2_sha=os.environ['PRODUCT_R2_SHA256'])

    def test_r2_rebuild_and_missing_last_price_window(self):
        data=self.data
        self.assertEqual((len(data['rows']),len(data['comparison']),len(data['extensions'])),(1211,105,13))
        refs=data['lab']['references']
        latest=refs[data['market']['date']]
        self.assertEqual(latest['close'],float(data['market']['close']))
        self.assertIsNone(latest['kd'])
        self.assertIsNone(latest['rolling']['20'])
        self.assertNotIn(data['isolated']['target_date'],refs)
        self.assertEqual(sha256(self.r2.read_bytes()).hexdigest(),data['lab']['r2_sha256'])
        statuses={r['category']:r['status'] for r in data['lab']['calendar']['availability']}
        self.assertEqual(statuses['TWSE'],'AVAILABLE')
        self.assertTrue(any(e['title']=='行憲紀念日' for e in data['lab']['calendar']['entries']))
        self.assertTrue(all(statuses[k]=='MISSING' for k in ('FOMC','CPI','NFP','TXF','EARNINGS')))

    def test_real_prefix_against_unchanged_frozen_rules(self):
        runtime,_,_=source_archives(self.r1.read_bytes())
        with archive(runtime) as main:
            with archive(main.read('original/REBOUND-PR13-OFFICIAL-SOURCE-RECOVERY-20261203.zip')) as recovery:
                with archive(recovery.read('originals/REBOUND-PR13-POSTCLOSE-20261130.zip')) as post:
                    with archive(post.read('originals/REBOUND-PR13-NEXT-SESSION-PRECLOSE-20261129.zip')) as pre:
                        with archive(pre.read('REBOUND-PR13-SHADOW-LIVE-E2E-20261129.zip')) as live:
                            original=live.read('evidence/base/frozen.zip')
                            with archive(live.read('evidence/base/history.zip')) as hist:
                                rows=rows_from_csv(hist.read('results/input_series.csv'))
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'original.zip'
            path.write_bytes(original)
            rules,_=frozen(path,self.data['source']['frozen_sha256'])
        indicators=rules['indicators'](rows)
        refs=build_references(rows,[],rules,self.data['summary']['study_from'])
        cases=[]
        expected=[]
        for i in range(225,len(rows),23):
            r=rows[i]; prev=rows[i-1]
            ref=refs[prev['date']]
            args={k:r[k] for k in ('open','high','low','close','turnover')} | {
                'margin':r['margin_100m'],'txf':r['foreign_futures_net_short'],'cash':r['foreign_net_100m']}
            cases.append([ref,args])
            actual=indicators[i]
            expected.append((rules['signals'](indicators,i),[actual['k'],actual['d']],
                             [actual[f'ma{n}'] for n in (20,60,120)]))
        runner='''const fs=require("node:fs"), sim=require(process.argv[1]).simulate;
        console.log(JSON.stringify(JSON.parse(fs.readFileSync(0)).map(([r,x])=>sim(r,x))));'''
        child=subprocess.run(['node','-e',runner,str(ASSETS/'simulation.cjs')],input=json.dumps(cases),
                             text=True,capture_output=True,check=True)
        for (signals,kd,mas), derived in zip(expected,json.loads(child.stdout),strict=True):
            self.assertEqual(signals,derived['states'])
            for original,trial in zip(kd,derived['kd'],strict=True):
                self.assertAlmostEqual(original,trial,places=10)
            for original,n in zip(mas,('20','60','120'),strict=True):
                self.assertAlmostEqual(original,derived['ma'][n],places=9)
