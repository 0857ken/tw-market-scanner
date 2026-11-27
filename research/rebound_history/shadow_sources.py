"""Validate the local source versions used by private shadow observations."""
import csv
from dataclasses import dataclass
from datetime import datetime, time
from hashlib import sha256
from io import StringIO
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlsplit

from evidence_schema import iso_date, official_source_url, unique_json
from pit_guard import TZ, as_utc
from series import calendar_year, futures_year, margin_day, price_month

MAX_BODY = 8_000_000
MAX_ARCHIVE = 64_000_000
TWSE = 'www.twse.com.tw'
TAIFEX = 'www.taifex.com.tw'
MARGIN_PATHS = {'/exchangeReport/MI_MARGN', '/rwd/zh/marginTrading/MI_MARGN'}
CALENDAR_PATHS = {'/holidaySchedule/holidaySchedule', '/rwd/zh/holidaySchedule/holidaySchedule'}


def digest(raw):
    return sha256(raw).hexdigest()


def pin(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', value):
        raise ValueError('expected a complete SHA256')
    return value.lower()


def private_path(path):
    path = Path(path).resolve()
    if any((p / '.git').is_file() or (p / '.git' / 'HEAD').is_file()
           for p in (path, *path.parents)):
        raise ValueError('SHADOW files must stay outside Git worktrees')
    return path


def read_bytes(path, limit=MAX_BODY):
    with Path(path).open('rb') as stream:
        body = stream.read(limit + 1)
    if not body or len(body) > limit:
        raise ValueError('file absent, empty or over size limit')
    return body


def pinned_bytes(path, expected, limit=MAX_BODY):
    expected = pin(expected)
    body = read_bytes(path, limit)
    if digest(body) != expected:
        raise ValueError('file SHA256 does not match independent pin')
    return body


def market_close(day):
    return datetime.combine(day, time(13, 30), tzinfo=TZ)


def _parts(url):
    if not isinstance(url, str) or not re.fullmatch(r'[!-~]+', url) or '#' in url:
        raise ValueError('malformed official URL')
    parsed = urlsplit(url)
    pairs = parse_qsl(parsed.query, strict_parsing=True, keep_blank_values=True)
    if parsed.scheme != 'https' or len(dict(pairs)) != len(pairs):
        raise ValueError('unsafe official URL or repeated query parameter')
    return parsed, dict(pairs)


def source_url(kind, scope, url):
    route, params = _parts(url)
    if kind in ('ohlc', 'turnover'):
        day = iso_date(scope)
        if not official_source_url(scope, kind, url) or params['date'] != day.strftime('%Y%m%d'):
            raise ValueError('price URL does not match approved TWSE report and reference date')
        return
    if kind == 'margin':
        day = iso_date(scope)
        allowed = (route.netloc == TWSE and route.path in MARGIN_PATHS and
                   params == {'date': day.strftime('%Y%m%d'), 'response': 'json', 'selectType': 'MS'})
    elif kind == 'calendar':
        if not isinstance(scope, str) or not re.fullmatch(r'[0-9]{4}', scope):
            raise ValueError('invalid calendar year')
        allowed = (route.netloc == TWSE and route.path in CALENDAR_PATHS and
                   params == {'date': scope + '0101', 'response': 'json'})
    elif kind == 'futures':
        first, last = map(iso_date, scope)
        allowed = (first <= last and first.year == last.year and route.netloc == TAIFEX and
                   route.path == '/cht/3/futContractsDateDown' and
                   params == {'queryStartDate': first.strftime('%Y/%m/%d'),
                              'queryEndDate': last.strftime('%Y/%m/%d'), 'commodityId': 'TXF'})
    elif kind == 'closure':
        iso_date(scope['date'])
        allowed = (route.netloc == TWSE and not params and url == scope['url'] and
                   re.fullmatch(r'/staticFiles/news/news/tsecnews/[a-f0-9]+\.pdf', route.path))
    else:
        raise ValueError('unapproved source kind')
    if not allowed:
        raise ValueError('unapproved official endpoint or query')


@dataclass(frozen=True)
class Source:
    kind: str
    scope: object
    receipt: dict
    receipt_sha256: str
    finished: datetime
    status: str
    rows: dict

    def provenance(self):
        return {'kind': self.kind, 'scope': self.scope, 'receipt_sha256': self.receipt_sha256,
                'body_sha256': self.receipt['sha256'], 'bytes': self.receipt['bytes'],
                'url': self.receipt['url'], 'effective_url': self.receipt.get('effective_url'),
                'started_at_utc': self.receipt.get('started_at_utc'),
                'completed_at_utc': self.receipt['completed_at_utc'],
                'http_status': self.receipt['status'], 'status': self.status,
                'legacy_capture': 'started_at_utc' not in self.receipt}


class AfterCutoff(ValueError):
    pass


def _receipt(kind, raw):
    record = unique_json(raw)
    if not isinstance(record, dict):
        raise ValueError('invalid source receipt')
    if kind == 'closure':
        if (record.get('method') != 'GET' or
                record.get('headers', {}).get('content-type') != 'application/pdf'):
            raise ValueError('invalid PDF receipt')
        return {**record, 'url': record['requested_url'], 'started_at_utc': record['start_utc'],
                'completed_at_utc': record['done_utc'], 'sha256': record['body_sha256'],
                'bytes': record['size']}
    return record


def _margin_data(body, day):
    response = unique_json(body)
    if not isinstance(response, dict):
        raise ValueError('invalid margin report')
    stat = response.get('stat')
    if stat == '很抱歉，沒有符合條件的資料' and response.get('date', day.strftime('%Y%m%d')) == day.strftime('%Y%m%d'):
        return 'NOT_PUBLISHED_OR_NO_DATA', {}
    if stat != 'OK':
        raise ValueError('unrecognized margin report')
    row = margin_day(body, day.isoformat())
    if row['margin_identity_delta_thousand']:
        return 'ACCOUNTING_MISMATCH', {}
    return 'AVAILABLE', {day: row['margin_100m']}


def _futures_data(body, first, last):
    try:
        text = body.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = body.decode('cp950')
    records = csv.DictReader(StringIO(text))
    fields = records.fieldnames or []
    if len(fields) != len(set(fields)) or not {'日期', '商品名稱', '身份別'} <= set(fields):
        raise ValueError('invalid TXF field inventory')
    for row in records:
        if (None in row or None in row.values() or row['商品名稱'] != '臺股期貨' or
                row['身份別'] not in {'自營商', '投信', '外資及陸資'} or
                not first <= iso_date(row['日期'].replace('/', '-')) <= last):
            raise ValueError('wrong TXF datum, product, investor or date')
    return futures_year(body, str(first.year))


def source(kind, scope, body, receipt_raw, cutoff):
    """Validate saved HTTP bytes, never fetching or following any URL."""
    receipt = _receipt(kind, receipt_raw)
    timeout = kind == 'margin' and receipt.get('status') is None and receipt.get('error') == 'TIMEOUT'
    if timeout:
        if body is not None or receipt.get('effective_url') is not None or receipt.get('sha256') is not None or receipt.get('bytes') != 0:
            raise ValueError('timeout must not claim HTTP response bytes')
    elif (body is None or not 0 < len(body) <= MAX_BODY or
          type(receipt.get('bytes')) is not int or receipt['bytes'] != len(body) or
          pin(receipt.get('sha256')) != digest(body)):
        raise ValueError('raw source size or SHA256 mismatch')
    source_url(kind, scope, receipt.get('url'))
    if not timeout:
        source_url(kind, scope, receipt.get('effective_url'))
    started = as_utc(receipt['started_at_utc'])
    finished = as_utc(receipt['completed_at_utc'])
    if not started <= finished:
        raise ValueError('source receipt time inverted')
    if finished > cutoff:
        raise AfterCutoff('source receipt after as-of cutoff')
    http = receipt.get('status')
    if kind == 'margin' and market_close(iso_date(scope)) > started:
        raise ValueError('margin attempt before trade close')
    if timeout:
        status, rows = 'TIMEOUT', {}
    elif kind == 'margin' and type(http) is int and http == 307:
        status, rows = 'HTTP_307', {}
    elif type(http) is not int or http != 200:
        raise ValueError('source response is not HTTP 200')
    elif kind in ('ohlc', 'turnover'):
        day = iso_date(scope)
        # A monthly query can include sessions through the receipt date.
        rows = price_month(body, scope[:7], kind, response_date=day.strftime('%Y%m%d'),
                           exact=True)
        if market_close(max(rows)) > started or (day.day != 1 and max(rows) > day):
            raise ValueError('price row is newer than its capture')
        status = 'AVAILABLE'
    elif kind == 'futures':
        first, last = map(iso_date, scope)
        rows = _futures_data(body, first, last)
        if min(rows) < first or max(rows) > last or datetime.combine(max(rows), time(13, 45), tzinfo=TZ) > started:
            raise ValueError('TXF row outside query window or receipt time')
        status = 'AVAILABLE'
    elif kind == 'margin':
        status, rows = _margin_data(body, iso_date(scope))
    elif kind == 'calendar':
        record = unique_json(body)
        if (str(record.get('stat', '')).lower() != 'ok' or
                record.get('date') != scope + '0101'):
            raise ValueError('annual calendar report reference differs from URL')
        rows = calendar_year(body, scope)
        status = 'AVAILABLE'
    else:
        day = iso_date(scope['date'])
        if (pin(scope['body_sha256']) != digest(body) or not body.startswith(b'%PDF-') or
                b'%%EOF' not in body[-1024:] or day > started.astimezone(TZ).date()):
            raise ValueError('reviewed closure PDF does not match its pin, format or date')
        rows, status = {day: 'EMERGENCY_CLOSED'}, 'AVAILABLE'
    return Source(kind, scope, receipt, digest(receipt_raw), finished, status, rows)


def historical_margin(scope, body, receipt_raw, cutoff):
    """Accept the older receipt only inside the independently pinned history ZIP."""
    receipt = _receipt('margin', receipt_raw)
    if receipt.get('origin') != 'verified_previous_capture':
        return source('margin', scope, body, receipt_raw, cutoff)
    day = iso_date(scope)
    original = receipt['archived_receipt']
    completed = as_utc(receipt['completed_at_utc'])
    source_url('margin', scope, receipt['url'])
    if (receipt.get('archive_member') != 'data/sources/margin-' + scope + '.json' or
            original.get('url') != receipt['url'] or
            original.get('query') != urlsplit(receipt['url']).query or
            original.get('fetchedAt') != receipt['completed_at_utc'] or
            type(receipt.get('status')) is not int or receipt['status'] != 200 or
            type(receipt.get('bytes')) is not int or
            not 0 < len(body) <= MAX_BODY or receipt['bytes'] != len(body) or
            original.get('bytes') != len(body) or pin(receipt.get('sha256')) != digest(body) or
            pin(original.get('sha256')) != receipt['sha256'] or
            not market_close(day) <= completed <= cutoff):
        raise ValueError('historical margin receipt, date or integrity mismatch')
    status, rows = _margin_data(body, day)
    return Source('margin', scope, receipt, digest(receipt_raw), completed, status, rows)


def _entry_path(root, member):
    if not isinstance(member, str) or not re.fullmatch(r'raw/[a-zA-Z0-9_-]+', member):
        raise ValueError('invalid source member')
    path = root / member
    if any(p.is_symlink() for p in (path.parent, path.with_suffix('.json'), path.with_suffix('.body'))):
        raise ValueError('source evidence cannot be symlinked')
    return path


def read_sources(root, entries, cutoff):
    accepted, late = [], []
    seen = set()
    for item in entries:
        if set(item) != {'kind', 'scope', 'member', 'receipt_sha256'} or item['member'] in seen:
            raise ValueError('ambiguous source manifest entry')
        seen.add(item['member'])
        path = _entry_path(root, item['member'])
        try:
            receipt = pinned_bytes(path.with_suffix('.json'), item['receipt_sha256'])
            body_path = path.with_suffix('.body')
            body = read_bytes(body_path) if body_path.is_file() else None
            checked = source(item['kind'], item['scope'], body, receipt, cutoff)
        except AfterCutoff:
            late.append(item['member'])
        else:
            accepted.append(checked)
    return accepted, sorted(late)
