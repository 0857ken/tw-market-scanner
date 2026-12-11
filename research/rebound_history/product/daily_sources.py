"""Receipt-backed R4-A import adapter. This module performs no network I/O."""
from datetime import date, timedelta
from io import StringIO
from collections import defaultdict
from urllib.parse import parse_qs, urlsplit
import csv
import re

from render import digest
from pit_guard import TZ, as_utc
from runtime_sources import acquisition
from series import TableRows, margin_day
from shadow_sources import pin, source, source_url
from evidence_schema import unique_json


class Capture:
    def __init__(self, root, cutoff):
        self.root, self.cutoff = root, cutoff
        self.index = {}
        for item in unique_json((root / 'source-index.json').read_bytes()):
            key = item['key']
            if key in self.index or not re.fullmatch('[A-Za-z0-9]+', key):
                raise ValueError('invalid source-key inventory')
            self.index[key] = item

    def read(self, tag, *, allow_later=False):
        item = self.index[tag]
        raw = (self.root / 'raw' / (tag + '.body')).read_bytes()
        receipt = (self.root / 'raw' / (tag + '.json')).read_bytes()
        rec = unique_json(receipt)
        if (digest(receipt) != pin(item['receipt_sha256']) or digest(raw) != pin(item['body_sha256'])
                or rec.get('sha256') != item['body_sha256'] or rec.get('bytes') != len(raw)
                or item['bytes'] != len(raw) or rec.get('url') != item['url']
                or rec.get('status') != item['http_status']
                or as_utc(rec['completed_at_utc']) != as_utc(item['finished'])):
            raise ValueError('source bytes or receipt mismatch: ' + tag)
        if not allow_later and as_utc(rec['completed_at_utc']) > self.cutoff:
            raise ValueError('source received after edition cutoff: ' + tag)
        return raw, receipt, rec

    def verify(self):
        for tag in self.index:
            self.read(tag, allow_later=True)

    def provenance(self, tag):
        item = self.index[tag]
        return {'url': item['url'], 'received_at': item['finished'],
                'receipt_sha256': item['receipt_sha256'], 'status': item['http_status']}

    def report(self, tag, dataset, fmt, target):
        raw, receipt, rec = self.read(tag)
        entry = {'url': rec['url'], 'dataset': dataset, 'format': fmt, 'acquisition': 'HTTP',
                 'receipt_sha256': digest(receipt), 'body_sha256': digest(raw),
                 'recorded_at_utc': rec['completed_at_utc']}
        return acquisition(entry, raw, receipt, target, self.cutoff)['rows']

    def txf(self, tag):
        raw, receipt, rec = self.read(tag)
        query = parse_qs(urlsplit(rec['url']).query)
        dates = [query[k][0].replace('/', '-') for k in ('queryStartDate', 'queryEndDate')]
        result = source('futures', dates, raw, receipt, self.cutoff)
        all_positions = defaultdict(list)
        for row in csv.DictReader(StringIO(raw.decode('cp950'))):
            day = date.fromisoformat(row['日期'].replace('/', '-'))
            all_positions[day].append((row['身份別'], int(row['多方未平倉口數']), int(row['空方未平倉口數'])))
        allowed = {'自營商', '投信', '外資及陸資'}
        if any(len(entries) != 3 or {e[0] for e in entries} != allowed for entries in all_positions.values()):
            raise ValueError('incomplete TXF investor inventory')
        return {d.isoformat(): value if any(a or b for _, a, b in all_positions[d]) else None
                for d, value in result.rows.items()}

    def margin(self, tag):
        raw, receipt, rec = self.read(tag)
        stamp = parse_qs(urlsplit(rec['url']).query)['date'][0]
        day = date.fromisoformat(f'{stamp[:4]}-{stamp[4:6]}-{stamp[6:]}')
        checked = source('margin', day.isoformat(), raw, receipt, self.cutoff)
        if checked.status not in {'ACCOUNTING_MISMATCH', 'AVAILABLE'}:
            return day.isoformat(), None
        parsed = margin_day(raw, day.isoformat())
        return day.isoformat(), {k: parsed[k] for k in ('margin_100m', 'margin_today_thousand',
                'margin_previous_thousand', 'margin_identity_delta_thousand')}


def session_dates(start, end, years):
    dates=[]
    d=start+timedelta(days=1)
    while d<=end:
        yr=str(d.year)
        if yr not in years:
            raise ValueError('no qualified source calendar for '+yr)
        if d.weekday()<5 and d not in years[yr]:
            dates.append(d.isoformat())
        d+=timedelta(days=1)
    return dates


def market_rows(cap, plan, previous):
    day, first = plan['date'], previous['date']
    visible = {k for k, item in cap.index.items() if as_utc(item['finished']) <= cap.cutoff}
    imports = {entry.get('body', '').removeprefix('raw/').removesuffix('.body') for entry in plan['imports']}
    # The reviewed R4-A profile gives the selected archive edition precedence.
    price_tags = sorted(visible & {'novOH', 'monthOH', 'monthOHPM'}, key=lambda t: cap.index[t]['finished'])
    turn_tags = sorted(visible & {'novTR', 'monthTR', 'monthTRPM', 'csvTR', 'csvTRPM'},
                       key=lambda t: cap.index[t]['finished'])
    txf_tags = sorted(visible & {'TXF','TXFPM'}, key=lambda t: cap.index[t]['finished'])
    prices, turnovers, futures, margins = {}, {}, {}, {}
    for tag in price_tags:
        prices.update({k:(v,tag) for k,v in cap.report(tag,'11755','MONTHLY_JSON',day).items()})
    for tag in turn_tags:
        fmt = 'CSV' if tag.startswith('csv') else 'MONTHLY_JSON'
        for k,v in cap.report(tag,'11672',fmt,day).items():
            if k in turnovers and any(v[f] != turnovers[k][0][f] for f in ('amount','close')):
                raise ValueError('turnover editions disagree')
            turnovers[k]=(v,tag)
    for tag in txf_tags:
        futures.update({k:(v,tag) for k,v in cap.txf(tag).items()})
    for tag in sorted(visible, key=lambda t: cap.index[t]['finished']):
        if re.fullmatch('margin(?:[0-9]{4}|PM)?', tag):
            d,v=cap.margin(tag)
            margins[d]=(v,tag)
    years = {}
    start,end=map(date.fromisoformat,(first,day))
    for name in ('year','year27'):
        if name not in visible:
            continue
        raw, receipt, rec = cap.read(name)
        year=parse_qs(urlsplit(rec['url']).query)['date'][0][:4]
        years[year]=source('calendar',year,raw,receipt,cap.cutoff).rows
    dates=session_dates(start,end,years)
    if not dates or dates[-1]!=day or any(d not in prices for d in dates):
        raise ValueError('calendar closed, stale or missing a candidate trading session')
    # Explicit market rows may be retained even while research calendar admission is blocked.
    history=[]
    for d,(price,pt) in sorted(prices.items()):
        if not first < d <= day:
            continue
        td=date.fromisoformat(d)
        if td.weekday() >= 5 or d[:4] not in years or td in years[d[:4]]:
            raise ValueError('quote conflicts with the sourced annual calendar')
        tr, tt=turnovers.get(d,(None,None))
        if tr and float(tr['close']) != float(price['close']):
            raise ValueError('daily closing reports disagree')
        txf, ft=futures.get(d,(None,None))
        margin, mt=margins.get(d,(None,None))
        prev=history[-1] if history else None
        revision=None
        if margin and prev and prev['margin_quote'] is not None:
            old=prev['margin_quote']['margin_today_thousand']
            revised=margin['margin_previous_thousand']
            if old != revised:
                revision={'original_thousand':old,'next_report_previous_thousand':revised,
                          'original_source':prev['sources']['margin'],'revised_source':cap.provenance(mt),
                          'previous_session':prev['date']}
        history.append({k:float(v) for k,v in price.items()} | {
             'date':d,'turnover':tr['amount'] if tr else None,'margin_quote':margin,'margin_revision':revision,
             'margin_100m':margin['margin_100m'] if margin and not margin['margin_identity_delta_thousand'] else None,
             'foreign_net_100m':None,'foreign_futures_net_short':txf,
             'sources':{k:cap.provenance(t) for k,t in [('price',pt),('turnover',tt),('txf',ft),('margin',mt)] if t},
             'turnover_quality':'UNVERIFIED','research_admitted':False})
    if not history or history[-1]['date'] != day or not imports.intersection(price_tags):
        raise ValueError('stale or missing target-session candidate')
    return history


def events(cap):
    original=unique_json((cap.root/'calendar-60d.json').read_bytes())
    named=[]
    hosts={'www.taifex.com.tw','www.twse.com.tw','www.bls.gov','www.federalreserve.gov',
           'investors.micron.com','investors.jabil.com','www.nintendo.co.jp','www.newyorkfed.org'}
    for e in original['events']:
        tag=e['receipt'].removeprefix('raw/').removesuffix('.json')
        if as_utc(cap.index[tag]['finished'])>cap.cutoff:
            continue
        _,receipt,record=cap.read(tag)
        if digest(receipt)!=e['receipt_sha256'] or record['url']!=e['source_url'] or e['http_status']!=record['status']:
            raise ValueError('event receipt mismatch')
        url=urlsplit(e['source_url'])
        if url.scheme!='https' or url.netloc not in hosts:
            raise ValueError('unapproved calendar publisher: '+url.netloc)
        verified=e['primary_content_archived'] is True and record['status']==200
        if e['taipei'] and as_utc(e['taipei']).astimezone(TZ).isoformat()!=e['taipei']:
            raise ValueError('event Taipei timestamp mismatch')
        if e['taipei']:
            from zoneinfo import ZoneInfo
            local=as_utc(e['taipei']).astimezone(ZoneInfo(e['timezone']))
            if local.date().isoformat()!=e['source_date'] or local.strftime('%H:%M')!=e['source_local_time']:
                raise ValueError('event local timestamp mismatch')
        level='OFFICIAL_ORIGINAL' if verified else 'OFFICIAL_TEXT_NO_ORIGINAL'
        state=('TENTATIVE' if e['date_status']=='TENTATIVE' else 'UNVERIFIED' if not verified else
               'OFFICIAL_TIME' if e['taipei'] else 'OFFICIAL_DATE')
        named.append({k:e[k] for k in ('category','title','source_date','end_date','timezone','taipei','note')}|
            {'url':e['source_url'],'date_status':state,'published_at':e['official_published_at'],
             'retrieved_at':e['retrieved_at'],'evidence':level,'source_restricted':record['status'] in (307,403,429)})
    days=[]
    for row in original['taiwan_sessions']:
        tag=row['receipt'].removeprefix('raw/').removesuffix('.json')
        if as_utc(cap.index[tag]['finished'])>cap.cutoff:
            continue
        _,receipt,record=cap.read(tag)
        if digest(receipt)!=row['receipt_sha256'] or record['url']!=row['source_url']:
            raise ValueError('calendar day receipt mismatch')
        days.append({k:row[k] for k in ('date','status','session','reason','source_url')})
    if len({d['date'] for d in days}) != len(days):
        raise ValueError('duplicate calendar day')
    return {'as_of':cap.cutoff.isoformat(),'entries':named,'days':days,'unknown':original['unknown']}


def night(cap):
    raw, _, receipt=cap.read('night')
    if receipt['status']!=200 or receipt['url']!='https://www.taifex.com.tw/cht/3/futDailyMarketReport?commodityId=TX':
        raise ValueError('night scope mismatch')
    snapshot=unique_json((cap.root/'night-rows.json').read_bytes())
    checked=TableRows()
    checked.feed(raw.decode('utf-8'))
    if any(row not in checked.rows or row[0]!='TX' or not re.fullmatch('[0-9]{6}',row[1])
           for row in snapshot['rows']):
        raise ValueError('night table must match raw evidence')
    return {k:snapshot[k] for k in ('rows','trade_session','belongs_to','precise_last_tick','live_delay')}|{
        'source':receipt['url'],'received_at':receipt['completed_at_utc'],'qualification':'HISTORICAL_SESSION_ONLY'}
