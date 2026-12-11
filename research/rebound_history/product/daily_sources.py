"""Receipt-backed R4-A import adapter. This module performs no network I/O."""
from datetime import date, datetime, time, timedelta
from html import unescape
from io import StringIO
from collections import defaultdict
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo
import csv
import re

from render import digest
from pit_guard import TZ, as_utc
from runtime_sources import acquisition
from series import TableRows, margin_day
from shadow_sources import pin, source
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


BLS = {
    'CPI': ('cpi.htm', 'Consumer Price Index', '美國消費者物價指數'),
    'NFP': ('empsit.htm', 'Employment Situation', '美國就業情勢'),
}
NINTENDO = 'https://www.nintendo.co.jp/ir/en/schedule/index.html'
NIGHT_REPORT = 'https://www.taifex.com.tw/cht/3/futDailyMarketReport?commodityId=TX'
NIGHT_RULE = 'https://www.taifex.com.tw/cht/4/aHIntroduction'
RESTRICTED = {307, 403, 429}


def official_response(record, url):
    return (record['status'] == 200 and record['method'] == 'GET'
            and record['url'] == record['effective_url'] == url
            and as_utc(record['started_at_utc']) <= as_utc(record['completed_at_utc']))


def official_calendar(cap, tag, year):
    raw, receipt, record = cap.read(tag)
    if not official_response(record, record['url']):
        raise ValueError('calendar response unavailable')
    return source('calendar', year, raw, receipt, cap.cutoff).rows


def scoped_table(html, attribute):
    tables = re.findall(r'<table\b[^>]*' + re.escape(attribute) + r'[^>]*>(.*?)</table\s*>',
                        html, re.S)
    if len(tables) != 1:
        raise ValueError('missing or ambiguous source table')
    parser = TableRows()
    parser.feed(tables[0])
    return parser.rows


def english_date(text):
    # Provider months are fixed English abbreviations, regardless of host locale.
    months = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()
    m = re.fullmatch(r'([A-Z][a-z]{2})\.? (\d{1,2}), (\d{4})', text)
    if not m:
        raise ValueError('unrecognized source date')
    return date(int(m[3]), months.index(m[1]) + 1, int(m[2])).isoformat()


def event_content(cap, tag, raw, record, event):
    """Return the exact official row supporting the claim, or no qualification."""
    if not official_response(record, record['url']) or event['end_date'] is not None:
        return None
    category, day = event['category'], event['source_date']
    if category == 'TWSE':
        if event['timezone'] != 'Asia/Taipei' or event['source_local_time'] or event['taipei']:
            return None
        holiday = official_calendar(cap, tag, day[:4]).get(date.fromisoformat(day))
        if holiday and event['title'] == holiday[0]:
            return 'TWSE 日期／名稱列 ' + day
    elif category in BLS:
        path, english_name, title = BLS[category]
        if (record['url'] != 'https://www.bls.gov/schedule/news_release/' + path
                or event['timezone'] != 'America/New_York' or not event['taipei']):
            return None
        html = raw.decode('utf-8')
        if f'<h2>Schedule of Releases for the {english_name}</h2>' not in html:
            return None
        table = scoped_table(html, 'class="release-list"')
        if not table or table[0] != ['Reference Month', 'Release Date', 'Release Time']:
            return None
        for month, release, clock in table[1:]:
            if event['title'] != f'{title}（{month}）' or day != english_date(release):
                continue
            h, minute, period = re.fullmatch(r'(0?[1-9]|1[0-2]):([0-5][0-9]) (AM|PM)', clock).groups()
            if event['source_local_time'] == f'{int(h) % 12 + (12 if period == "PM" else 0):02}:{minute}':
                return 'BLS release-list / ' + month
    elif category == 'EARNINGS' and record['url'] == NINTENDO:
        if (event['title'] != 'Nintendo 九個月財報' or event['timezone'] != 'Asia/Tokyo'
                or event['source_local_time'] or event['taipei']):
            return None
        table = scoped_table(raw.decode('utf-8'), 'class="sch_table"')
        if any(len(row) == 2 and row[1] == 'Nine Months Earnings Release'
               and english_date(row[0]) == day for row in table):
            return 'Nintendo Schedule / Nine Months Earnings Release'
    return None


def event_receipt(cap, item):
    match = re.fullmatch(r'raw/([A-Za-z0-9]+)\.json', item['receipt'])
    if not match:
        raise ValueError('invalid event receipt path')
    tag = match[1]
    if as_utc(cap.index[tag]['finished']) > cap.cutoff:
        return None
    raw, receipt, record = cap.read(tag)
    if (digest(receipt) != item['receipt_sha256'] or digest(raw) != item['response_sha256']
            or record['url'] != item['source_url']):
        raise ValueError('event receipt mismatch')
    return tag, raw, record


def events(cap, market=()):
    original = unique_json((cap.root/'calendar-60d.json').read_bytes())
    hosts = {'www.taifex.com.tw','www.twse.com.tw','www.bls.gov','www.federalreserve.gov',
             'investors.micron.com','investors.jabil.com','www.nintendo.co.jp','www.newyorkfed.org'}
    named = []
    for event in original['events']:
        evidence = event_receipt(cap, event)
        if evidence is None:
            continue
        tag, raw, record = evidence
        url = urlsplit(record['url'])
        if url.scheme != 'https' or url.netloc not in hosts:
            raise ValueError('unapproved calendar publisher: ' + url.netloc)
        restricted = record['status'] in RESTRICTED
        date.fromisoformat(event['source_date'])
        locator = None
        try:
            if event['taipei']:
                utc = as_utc(event['taipei'])
                local = utc.astimezone(ZoneInfo(event['timezone']))
                if (utc.astimezone(TZ).isoformat() != event['taipei']
                        or local.date().isoformat() != event['source_date']
                        or local.strftime('%H:%M:%S') != event['source_local_time'] + ':00'
                        or local.microsecond):
                    raise ValueError('event timestamp mismatch')
            if event['date_status'] == 'CONFIRMED':
                locator = event_content(cap, tag, raw, record, event)
        except (ValueError, KeyError, TypeError, AttributeError):
            # A changed schema or unmatched claim cannot promote an event.
            pass
        state = ('OFFICIAL_TIME' if event['taipei'] else 'OFFICIAL_DATE') if locator else (
            'TENTATIVE' if event['date_status'] == 'TENTATIVE' else 'UNVERIFIED')
        named.append({k:event[k] for k in ('category','title','source_date','end_date','timezone')} | {
            'taipei':event['taipei'] if locator else None, 'url':record['url'], 'date_status':state,
            'published_at':None,'retrieved_at':record['completed_at_utc'],
            'evidence':'OFFICIAL_ORIGINAL' if locator else 'SOURCE_RESTRICTED' if restricted else 'UNVERIFIED',
            'source_restricted':restricted, 'source_locator':locator})
    days = []
    calendars = {}
    observed = {row['date'] for row in market if row['turnover'] is not None}
    for row in original['taiwan_sessions']:
        evidence = event_receipt(cap, row)
        if evidence is None:
            continue
        tag, _, record = evidence
        day = date.fromisoformat(row['date'])
        key = (tag, str(day.year))
        if key not in calendars:
            try:
                calendars[key] = official_calendar(cap, *key)
            except (ValueError, KeyError, TypeError):
                calendars[key] = None
        closed = calendars[key]
        if closed is None:
            status, session, reason = 'UNVERIFIED', 'UNKNOWN', '缺少可核對的當年度原件'
        elif day in closed:
            status, session, reason = 'CONFIRMED', 'CLOSED', closed[day][0]
        elif day.weekday() >= 5:
            status, session, reason = 'CONFIRMED', 'CLOSED', '週末'
        elif day.isoformat() in observed:
            status, session, reason = 'CONFIRMED', 'OBSERVED_SESSION', '雙報表有行情'
        else:
            status, session, reason = 'TENTATIVE', 'EXPECTED_SESSION', '依現行年曆，仍需日後檢查臨時公告'
        days.append({'date':day.isoformat(),'status':status,'session':session,'reason':reason,
                     'source_url':record['url']})
    if len({d['date'] for d in days}) != len(days):
        raise ValueError('duplicate calendar day')
    return {'as_of':cap.cutoff.isoformat(),'entries':named,'days':days,'unknown':original['unknown']}


def night_section(report):
    blocks = re.findall(r'<!--\s*-+dataStart-+\s*-->(.*?)<!--\s*-+dataEnd-+\s*-->', report, re.S)
    if len(blocks) != 1:
        raise ValueError('night report section missing or ambiguous')
    return blocks[0]


def night_session(cap, report, rule, started):
    printed = re.split(r'<table\b', night_section(report), maxsplit=1)
    if len(printed) != 2:
        raise ValueError('night report header missing or ambiguous')
    header = ' '.join(unescape(re.sub(r'<[^>]+>', ' ', printed[0])).split())
    match = re.fullmatch(r'日期： (\d{4}/\d{2}/\d{2}) 臺股期貨 \( TX \) 行情表 '
                         r'(\d{4}/\d{2}/\d{2}) 15:00~次日05:00 盤後交易時段行情表 '
                         r'單位：口\(成交量、未沖銷契約量\)', header)
    rule_text = ' '.join(unescape(re.sub(r'<[^>]+>', ' ', rule)).split())
    if (not match or '國內股價指數類商品、國外股價指數類商品(日本東證期貨除外)及原油類商品： 15:00~次日05:00。' not in rule_text
            or '盤後交易時段之交易屬於次一一般交易時段' not in rule_text):
        raise ValueError('night date, market session or rule is unverified')
    day, start = (date.fromisoformat(value.replace('/', '-')) for value in match.groups())
    years = {}
    for year in {start.year, day.year}:
        tag = f'year{year % 100:02}'
        # The R4-A original uses the unsuffixed key for its initial year.
        years[str(year)] = official_calendar(cap, tag if tag in cap.index else 'year', str(year))
    if (start.weekday() >= 5 or start in years[str(start.year)]
            or not 0 < (day - start).days <= 14
            or session_dates(start, day, years)[:1] != [day.isoformat()]):
        raise ValueError('night does not belong to the next sourced trading session')
    begin = datetime.combine(start, time(15), tzinfo=TZ)
    end = datetime.combine(start + timedelta(days=1), time(5), tzinfo=TZ)
    if started < end:
        raise ValueError('night report received before the historical session ended')
    return day.isoformat(), begin.isoformat() + '/' + end.isoformat()


def night(cap):
    try:
        return verified_night(cap)
    except (ValueError, KeyError, TypeError, FileNotFoundError):
        return {'qualification':'UNVERIFIED','rows':[]}


def verified_night(cap):
    raw, _, receipt = cap.read('night')
    rule_raw, _, rule = cap.read('nightRule')
    if not official_response(receipt, NIGHT_REPORT) or not official_response(rule, NIGHT_RULE):
        raise ValueError('night scope or rule mismatch')
    html = raw.decode('utf-8')
    day, session = night_session(cap, html, rule_raw.decode('utf-8'), as_utc(receipt['started_at_utc']))
    snapshot = unique_json((cap.root/'night-rows.json').read_bytes())
    if snapshot['belongs_to'] != day or snapshot['trade_session'] != session:
        raise ValueError('night snapshot date or session differs from source')
    rows = scoped_table(night_section(html), 'class="table_f table-sticky td-sticky w-1000"')
    selected = snapshot['rows']
    if (not selected or any(len(row) != 15 or row[0] != 'TX' or rows.count(row) != 1
                            or not re.fullmatch(r'[0-9]{4}(0[1-9]|1[0-2])', row[1]) for row in selected)
            or len({row[1] for row in selected}) != len(selected)):
        raise ValueError('night contract rows must match the raw night table')
    return {'rows':selected, 'trade_session':session, 'belongs_to':day,
            'precise_last_tick':None,'live_delay':None,'source':receipt['url'],
            'received_at':receipt['completed_at_utc'],'qualification':'HISTORICAL_SESSION_ONLY'}
