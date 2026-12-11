"""Build prefix-only scenario inputs and the offline event calendar from verified data."""
from datetime import date
from statistics import mean
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pit_guard import as_utc
from shadow import calendar

PRICE = ('open', 'high', 'low', 'close')
EVENT_SOURCES = {
    'TWSE': ('證交所交易與休市', 'https://www.twse.com.tw/', 'Asia/Taipei'),
    'TXF': ('台指期結算', 'https://www.taifex.com.tw/', 'Asia/Taipei'),
    'FOMC': ('FOMC', 'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm', 'America/New_York'),
    'CPI': ('美國 CPI', 'https://www.bls.gov/schedule/news_release/cpi.htm', 'America/New_York'),
    'NFP': ('美國非農就業', 'https://www.bls.gov/schedule/news_release/empsit.htm', 'America/New_York'),
    'EARNINGS': ('企業財報', None, None),
}


def build_references(inputs, extension, rules, first):
    """Store actual last K/D, plus required trailing inputs for a one-day continuation."""
    rows = inputs + extension
    prices, closes, chip, prior_segment = [], [], [], None
    result = {}
    for row in rows:
        segment = row['segment']
        if segment != prior_segment:
            prices, closes = [], []
            prior_segment = segment
        if row.get('calendar') == 'UNCONFIRMED' or (chip and
                chip[-1].get('chip_segment', chip[-1]['segment']) != row.get('chip_segment', segment)):
            chip = []
        chip.append(row)
        if row['close'] is None or row.get('calendar') == 'UNCONFIRMED':
            prices, closes = [], []
        else:
            closes.append(row)
            if all(row[k] is not None for k in PRICE):
                prices.append(row)
            else:
                prices = []
        if row['date'] >= first and closes:
            result[row['date']] = reference(row, closes, prices, chip)
    # Run the frozen recursion once per *complete* continuous OHLC segment.
    # Incomplete price rows cut the recursive state rather than borrowing a later seed.
    group, segment = [], None

    def keep_group():
        if not group:
            return
        for n, r in enumerate(rules['indicators'](group)):
            if r['date'] in result and group[0]['date'] == inputs[0]['date'] and n >= 8:
                result[r['date']]['kd'] = [r['k'], r['d'],
                    max(x['high'] for x in group[n-7:n+1]), min(x['low'] for x in group[n-7:n+1])]

    for row in rows:
        if row['segment'] != segment or any(row[k] is None for k in PRICE):
            keep_group()
            group = []
            segment = row['segment']
        if all(row[k] is not None for k in PRICE):
            group.append(row)
    keep_group()
    return result


def reference(row, closes, prices, chip):
    def summary(seq, n, calc):
        return calc(seq[-n:]) if len(seq) >= n else None

    def high_low(seq):
        return [max(x['high'] for x in seq), min(x['low'] for x in seq)]

    def values(key, n):
        seq = [r.get(key) for r in chip[-n:]]
        return seq if len(seq) == n and None not in seq else None

    previous = {k: closes[-2][k] for k in ('date', *PRICE)} if len(closes) > 1 else None
    return {'close': row['close'], 'previous': previous,
            'fixed_ma': {str(n): summary(closes, n, lambda s: mean(x['close'] for x in s))
                         for n in (20, 60, 120)},
            'rolling': {str(n): summary(closes, n-1, lambda s: sum(x['close'] for x in s))
                        for n in (20, 60, 120)},
            'range20': summary(prices, 20, high_low), 'high19': summary(prices, 19, lambda s: high_low(s)[0]),
            'turnover20': summary(closes, 20, lambda s: mean(x['turnover'] for x in s)
                                 if all(x['turnover'] is not None for x in s) else None),
            'prior_closes': [x['close'] for x in closes[-4:]],
            'margin1': chip[-1].get('margin_100m'), 'margin5': chip[-5].get('margin_100m') if len(chip)>=5 else None,
            'txf60': max(values('foreign_futures_net_short', 60) or [], default=None),
            'cash7': [r.get('foreign_net_100m') for r in chip[-7:]], 'kd': None}


def official_event(category, title, event_date, url, *, receipt=None, published=None,
                   moment=None, status='OFFICIAL_DATE', receipt_sha256=None):
    """Only exact dates/timezones from original evidence enter the confirmed inventory."""
    _, homepage, timezone = EVENT_SOURCES[category]
    address = urlsplit(url)
    if homepage is None or address.scheme != 'https' or address.netloc != urlsplit(homepage).netloc:
        raise ValueError('invalid official event URL')
    day = date.fromisoformat(event_date)
    if day.isoformat() != event_date or status not in ('OFFICIAL_DATE', 'OFFICIAL_TIME', 'OBSERVED_SESSION'):
        raise ValueError('invalid calendar event status or date')
    taipei = None
    if moment is not None:
        parsed = as_utc(moment)
        if status != 'OFFICIAL_TIME' or parsed.astimezone(ZoneInfo(timezone)).date() != day:
            raise ValueError('event time is inconsistent with the source-local date')
        taipei = parsed.astimezone(ZoneInfo('Asia/Taipei')).isoformat()
    elif status == 'OFFICIAL_TIME':
        raise ValueError('confirmed time needs an actual timestamp')
    return {'category': category, 'title': title, 'source_date': event_date, 'timezone': timezone,
            'taipei': taipei, 'url': url, 'date_status': status, 'retrieved_at': receipt,
            'published_at': published, 'receipt_sha256': receipt_sha256}


def build_calendar(records, rows, cutoff):
    """Use the reviewed annual TWSE closure evidence and observed archive dates."""
    official = {r.receipt_sha256:r for r in records if r.kind in ('calendar', 'closure')}
    start = date(cutoff.year, 1, 1)
    last = date(cutoff.year, 12, 31)
    events = []
    quote_days = {r['date'] for r in rows if r['close'] is not None}
    for day, state in calendar(records, start, last).items():
        evidence = official[state['receipt_sha256']]
        record = evidence.receipt
        iso = day.isoformat()
        common = {'receipt': evidence.finished.isoformat(), 'published': record.get('official_published_at'),
                  'receipt_sha256': evidence.receipt_sha256}
        explicit = evidence.rows.get(day)
        if state['state'] == 'CLOSED' and explicit is not None:
            title = explicit[0] if isinstance(explicit, tuple) else '臨時休市（官方公告）'
            events.append(official_event('TWSE', title, iso, record['url'], **common))
        elif iso in quote_days and state['state'] == 'SESSION':
            events.append(official_event('TWSE','封存行情交易日',iso,record['url'],
                                         status='OBSERVED_SESSION',**common))
    return {'as_of': cutoff.isoformat(), 'entries': events,
            'availability': [dict(category=k, title=title, url=url, timezone=tz,
                                  status='AVAILABLE' if any(e['category']==k for e in events) else 'MISSING')
                             for k,(title,url,tz) in EVENT_SOURCES.items()]}
