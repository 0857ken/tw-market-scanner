"""Decode preserved official distributions; never fetch or admit research rows."""
import csv
from datetime import date
from decimal import Decimal
from io import StringIO
import re

from evidence_schema import iso_date, unique_json
from forward_review import canonical
from pit_guard import TZ, as_utc
from shadow_sources import MAX_BODY, digest, market_close, pin

INDEX = '發行量加權股價指數'
API = 'https://openapi.twse.com.tw/v1/'
WEB = 'https://www.twse.com.tw/'
LAYOUTS = {
    ('11755', 'JSON'): (API + 'indicesReport/MI_5MINS_HIST',
                        ('Date', 'OpeningIndex', 'HighestIndex', 'LowestIndex', 'ClosingIndex')),
    ('11755', 'CSV'): (WEB + 'indicesReport/MI_5MINS_HIST?response=open_data',
                       ('日期', '開盤指數', '最高指數', '最低指數', '收盤指數')),
    ('11672', 'JSON'): (API + 'exchangeReport/FMTQIK',
                        ('Date', 'TradeVolume', 'TradeValue', 'Transaction', 'TAIEX', 'Change')),
    ('11672', 'CSV'): (WEB + 'exchangeReport/FMTQIK?response=open_data',
                       ('日期', '成交股數', '成交金額', '成交筆數', INDEX, '漲跌點數')),
    ('11555', 'JSON'): (API + 'exchangeReport/MI_INDEX',
                        ('日期', '指數', '收盤指數', '漲跌', '漲跌點數', '漲跌百分比', '特殊處理註記')),
    ('11555', 'CSV'): (WEB + 'exchangeReport/MI_INDEX?response=open_data',
                       ('日期', '指數/報酬指數', '收盤指數', '漲跌(+/-)', '漲跌點數',
                        '漲跌百分比(%)', '特殊處理註記')),
}
MARGIN_REFERENCE = {
    'JSON': API + 'exchangeReport/MI_MARGN',
    'CSV': WEB + 'exchangeReport/MI_MARGN?response=open_data&selectType=ALL',
}
UNITS = {
    '11755': {'open': 'POINTS', 'high': 'POINTS', 'low': 'POINTS', 'close': 'POINTS'},
    '11672': {'shares': 'SHARES', 'amount': 'TWD', 'trades': 'TRADES',
              'close': 'POINTS', 'change': 'POINTS'},
    '11555': {'close': 'POINTS'},
    '11680': {},
}
PARSER = 'TWSE_DISTRIBUTION_V1'


def route(dataset, fmt, url):
    if dataset == 'CALENDAR_RESTRICTION' and fmt == 'HTTP':
        if not isinstance(url, str) or not re.fullmatch(
            r'https://www\.twse\.com\.tw/(?:rwd/zh/)?holidaySchedule/holidaySchedule\?'
            r'(?:response=json&date=[0-9]{4}0101|date=[0-9]{4}0101&response=json)', url
        ):
            raise ValueError('calendar URL outside approved routes')
        return ()
    if dataset in ('11755', '11672') and fmt in ('TRANSCRIPT', 'IMAGE'):
        paths = (r'indicesReport/MI_5MINS_HIST' if dataset == '11755'
                 else r'rwd/zh/afterTrading/FMTQIK')
        if not isinstance(url, str) or not re.fullmatch(
            re.escape(WEB) + paths + r'\?(?:date=[0-9]{8}&response=html|response=html&date=[0-9]{8})', url
        ):
            raise ValueError('transcription URL outside approved report routes')
        query_day = re.search(r'date=([0-9]{8})', url)[1]
        date(int(query_day[:4]), int(query_day[4:6]), int(query_day[6:]))
        return ()
    layout = LAYOUTS.get((dataset, fmt))
    approved = MARGIN_REFERENCE.get(fmt) if dataset == '11680' else (layout[0] if layout else None)
    if approved is None or approved != url:
        raise ValueError('source URL, dataset or format not allowlisted')
    return layout[1] if layout else ()


def roc_date(token):
    if not isinstance(token, str) or not re.fullmatch(r'[0-9]{3}(?:[0-9]{4}|/[0-9]{2}/[0-9]{2})', token):
        raise ValueError('invalid ROC trading date')
    n = token.replace('/', '')
    if int(n[:3]) < 1:
        raise ValueError('ROC year must be positive')
    return date(1911 + int(n[:3]), int(n[3:5]), int(n[5:])).isoformat()


def _value(raw, *, integer=False, nonnegative=False):
    token = r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)' + ('' if integer else r'(?:\.[0-9]{1,8})?')
    if not isinstance(raw, str) or len(raw) > 24 or not re.fullmatch('[+-]?' + token, raw):
        raise ValueError('invalid numeric field or unit')
    numeric = Decimal(raw.replace(',', ''))
    if nonnegative and numeric < 0:
        raise ValueError('negative market quantity')
    return int(numeric) if integer else str(numeric)


def _input_rows(body, fmt, columns):
    if fmt == 'CSV':
        reader = csv.reader(StringIO(body.decode('utf-8-sig'), newline=''), strict=True)
        if tuple(next(reader, ())) != columns:
            raise ValueError('unexpected CSV header or units')
        rows = [row for row in reader if row]
    else:
        parsed = unique_json(body)
        if not isinstance(parsed, list):
            raise ValueError('expected JSON array')
        rows = []
        for item in parsed:
            if not isinstance(item, dict) or item.keys() != set(columns):
                raise ValueError('unexpected JSON fields')
            rows.append([item[key] for key in columns])
    if any(len(row) != len(columns) or any(not isinstance(x, str) for x in row) for row in rows):
        raise ValueError('malformed distribution row')
    return rows


def decode(dataset, fmt, url, body):
    columns = route(dataset, fmt, url)
    if dataset in ('11680', 'CALENDAR_RESTRICTION'):
        raise ValueError('source cannot populate OHLC, turnover or market financing')
    result, seen = {}, set()
    for row in _input_rows(body, fmt, columns):
        day = roc_date(row[0])
        key = (day, row[1]) if dataset == '11555' else day
        if key in seen:
            raise ValueError('duplicate dataset row')
        seen.add(key)
        if dataset == '11755':
            o, h, l, c = map(_value, row[1:])
            if not 0 < Decimal(l) <= min(Decimal(o), Decimal(c)) <= max(Decimal(o), Decimal(c)) <= Decimal(h):
                raise ValueError('OHLC bounds violated')
            result[day] = dict(open=o, high=h, low=l, close=c)
        elif dataset == '11672':
            shares, amount, trades = (_value(v, integer=True, nonnegative=True) for v in row[1:4])
            close, change = map(_value, row[4:])
            if min(shares, amount, trades, Decimal(close)) <= 0:
                raise ValueError('nonpositive market row')
            result[day] = dict(shares=shares, amount=amount, trades=trades, close=close, change=change)
        elif row[1] == INDEX:
            close = _value(row[2])
            if Decimal(close) <= 0:
                raise ValueError('nonpositive index close')
            result[day] = {'close': close}
    if dataset == '11555' and len({day for day, _ in seen}) > 1:
        raise ValueError('mixed index publication dates')
    if len({day[:7] for day in result}) > 1:
        raise ValueError('mixed monthly distribution')
    return result, digest(canonical(columns))


def acquisition(entry, body, receipt_bytes, target, cutoff):
    """Preserve chronology and identify explicitly unusable evidence."""
    target = iso_date(target)
    received = as_utc(entry['recorded_at_utc'])
    if received > cutoff:
        raise ValueError('receipt or import is after the local as-of')
    dataset, fmt, url = (entry[k] for k in ('dataset', 'format', 'url'))
    route(dataset, fmt, url)
    kind = entry['acquisition']
    request = {'method': 'UNKNOWN', 'started_at_utc': 'UNKNOWN', 'completed_at_utc': 'UNKNOWN',
               'effective_url': 'UNKNOWN', 'status': 'UNKNOWN', 'content_type': 'UNKNOWN',
               'request_id': 'UNKNOWN', 'http_date': 'UNKNOWN', 'etag': 'UNKNOWN',
               'last_modified': 'UNKNOWN', 'official_published_at': 'UNKNOWN'}
    if kind == 'HTTP':
        if receipt_bytes is None or digest(receipt_bytes) != pin(entry['receipt_sha256']):
            raise ValueError('receipt differs from the pinned original')
        receipt = unique_json(receipt_bytes)
        started, finished = (as_utc(receipt[k]) for k in ('started_at_utc', 'completed_at_utc'))
        headers = {k.lower(): v for k, v in receipt.get('headers', {}).items()}
        if (receipt['url'] != url or receipt['effective_url'] != url or
                receipt.get('method', 'GET') != 'GET' or type(receipt['status']) is not int or
                not started <= finished <= received or type(receipt['bytes']) is not int or
                receipt['bytes'] != len(body) or pin(receipt['sha256']) != digest(body)):
            raise ValueError('HTTP receipt, URL, time or body mismatch')
        request = {**request, 'method': receipt.get('method', 'UNKNOWN'), 'started_at_utc': started.isoformat(),
                   'completed_at_utc': finished.isoformat(), 'effective_url': receipt['effective_url'],
                   'status': receipt['status'], 'content_type': headers.get('content-type', 'UNKNOWN'),
                   'request_id': headers.get('x-request-id', 'UNKNOWN'), 'http_date': headers.get('date', 'UNKNOWN'),
                   'etag': headers.get('etag', 'UNKNOWN'), 'last_modified': headers.get('last-modified', 'UNKNOWN')}
    elif kind in ('MANUAL_DOWNLOAD', 'TRANSCRIPTION', 'SCREENSHOT'):
        if receipt_bytes is not None or not str(entry.get('imported_by') or '').strip():
            raise ValueError('manual import needs operator and cannot have a synthetic HTTP receipt')
        when = entry.get('downloaded_at_utc')
        if when is not None and as_utc(when) > received:
            raise ValueError('download cannot follow import')
    else:
        raise ValueError('unrecognized acquisition method')
    if not body or len(body) > MAX_BODY or digest(body) != pin(entry['body_sha256']):
        raise ValueError('altered or oversized original')
    status = request['status']
    rows, schema = {}, None
    if kind in ('TRANSCRIPTION', 'SCREENSHOT'):
        quality = 'ISOLATED_NUMERICAL_ONLY'
    elif fmt in ('TRANSCRIPT', 'IMAGE'):
        raise ValueError('transcription or screenshot format cannot supply a download')
    elif type(status) is int and (300 <= status < 400 or status in (401, 403, 429)):
        quality = 'SOURCE_RESTRICTION_MANUAL_REVIEW'
    elif kind == 'HTTP' and status != 200:
        quality = 'HTTP_ERROR'
    elif dataset in ('11680', 'CALENDAR_RESTRICTION'):
        quality = 'REFERENCE_ONLY'
    else:
        mime = str(request['content_type']).lower().split(';')[0]
        if kind == 'HTTP' and mime not in {'JSON': {'application/json'}, 'CSV': {'text/csv'}}[fmt]:
            raise ValueError('HTTP MIME type conflicts with declared format')
        rows, schema = decode(dataset, fmt, url, body)
        capture = as_utc(request['started_at_utc']) if kind == 'HTTP' else (
            as_utc(entry['downloaded_at_utc']) if entry.get('downloaded_at_utc') else received)
        if rows and market_close(iso_date(max(rows))) > capture:
            raise ValueError('distribution row follows acquisition')
        if target.isoformat() in rows:
            quality = 'CANDIDATE_ONLY'
        elif rows and target.strftime('%Y-%m') not in {d[:7] for d in rows}:
            quality = 'WRONG_MONTH'
        elif rows and max(rows) < target.isoformat():
            quality = 'STALE'
        else:
            quality = 'NO_ROW'
    return {'dataset': dataset, 'format': fmt, 'producer': 'TWSE', 'url': url,
            'acquisition': kind, 'evidence_status': quality, 'research_admitted': False,
            'recorded_at_utc': received.isoformat(), 'timezone': 'Asia/Taipei',
            'downloaded_at_utc': entry.get('downloaded_at_utc') or 'UNKNOWN',
            'imported_by': entry.get('imported_by'), 'http': request, 'rows': rows,
            'body_sha256': digest(body), 'receipt_sha256': digest(receipt_bytes) if receipt_bytes else None,
            'bytes': len(body), 'parser_version': PARSER, 'schema_sha256': schema,
            'distribution_edition': request['etag'] if request['etag'] != 'UNKNOWN' else digest(body),
            'units': UNITS.get(dataset, {}), 'market': 'TWSE_LISTED', 'product': INDEX if dataset != '11680' else None}


def crosscheck(records, day):
    versions = [r for r in records if day in r['rows']]
    closes = {Decimal(r['rows'][day]['close']) for r in versions}
    reports = {r['dataset'] for r in versions}
    return {'market_date': day, 'reports': sorted(reports), 'providers': ['TWSE'] if reports else [],
            'independent_providers': False, 'kind': 'CROSS_REPORT_SAME_PROVIDER',
            'status': 'MISMATCH' if len(closes) > 1 else 'MATCH' if len(reports) > 1 else 'UNVERIFIED'}
