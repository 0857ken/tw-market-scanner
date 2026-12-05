"""Bind local runtime reviews to official bytes. This provides no time attestation."""
from datetime import date, datetime, timedelta
import re

from evidence_schema import iso_date, unique_json
from pit_guard import TZ, as_utc
from runtime_sources import MONTHLY_FORMAT, decode, route
from series import calendar_year
from shadow_sources import market_close, pin


def _review(raw, kind, cutoff):
    entry = unique_json(raw)
    if (not isinstance(entry, dict) or type(entry.get('schema_version')) is not int or
            entry['schema_version'] != 1 or entry.get('kind') != kind or
            not isinstance(entry.get('reviewer'), str) or not entry['reviewer'].strip()):
        raise ValueError('missing structured local review or reviewer')
    when = as_utc(entry['reviewed_at_utc'])
    if when > cutoff:
        raise ValueError('review follows local cutoff')
    return entry, when


def annual_review(raw, load, cutoff):
    rec, reviewed = _review(raw, 'ANNUAL_CALENDAR', cutoff)
    year = rec['year']
    if (type(year) is not int or not 1912 <= year < 9999 or
            rec['conclusion'] != 'CALENDAR_REVIEWED' or not isinstance(rec.get('edition'), str) or not rec['edition'].strip()):
        raise ValueError('invalid calendar year, edition or conclusion')
    url = rec['source_url']
    route('CALENDAR_RESTRICTION', 'HTTP', url)
    if re.search(r'date=([0-9]{8})', url)[1] != f'{year}0101':
        raise ValueError('calendar URL disagrees with review year')
    body = load(rec['source'], rec['source_sha256'])
    payload = unique_json(body)
    if (not isinstance(payload, dict) or str(payload.get('stat', '')).lower() != 'ok' or
            payload.get('date') != f'{year}0101' or not isinstance(payload.get('data'), list) or
            any(not isinstance(row, list) or len(row) != 3 or any(not isinstance(cell, str) for cell in row)
                for row in payload['data'])):
        raise ValueError('raw annual calendar does not confirm the year')
    closed = calendar_year(body, str(year))
    acquired = as_utc(rec['acquired_at_utc'])
    valid_through = as_utc(rec['valid_until_utc'])
    if not acquired <= reviewed < valid_through <= datetime(year+1, 1, 1, tzinfo=TZ):
        raise ValueError('invalid calendar acquisition or expiration')
    return {'year': year, 'valid_through': valid_through, 'closed': closed, 'review': rec}


def single_session_review(raw, load, day, cutoff):
    rec, reviewed = _review(raw, 'SINGLE_SESSION', cutoff)
    if rec['date'] != day or rec['conclusion'] != 'TRADED' or rec['dataset'] not in ('11755', '11672'):
        raise ValueError('single-session review does not confirm this TWSE day')
    acquired = as_utc(rec['acquired_at_utc'])
    if not market_close(iso_date(day)) <= acquired <= reviewed:
        raise ValueError('review or acquisition precedes trading close')
    body = load(rec['source'], rec['source_sha256'])
    rows, _ = decode(rec['dataset'], rec['format'], rec['source_url'], body)
    if day not in rows or market_close(iso_date(max(rows))) > acquired:
        raise ValueError('official raw report does not confirm the reviewed date')
    return rec


def verified_days(day, calendar):
    """Use the reviewed annual calendar, with no cross-year extrapolation."""
    day = iso_date(day)
    if calendar is None or day.year != calendar['year']:
        return None
    sessions = []
    while day.year == calendar['year'] and len(sessions) < 21:
        if day.weekday() < 5 and day not in calendar['closed']:
            sessions.append(day.isoformat())
        day -= timedelta(days=1)
    return list(reversed(sessions)) if len(sessions) == 21 else None


def _scope_notes(body):
    notes = unique_json(body).get('notes')
    if not isinstance(notes, list) or not notes or any(not isinstance(n, str) for n in notes):
        return None
    current = '當日統計資訊含大盤、零股、盤後定價及鉅額交易，不含拍賣、標購。'
    earlier = '當日統計資訊含一般、零股、盤後定價，不含鉅額、拍賣、標購。'
    declarations = [note for note in notes if note.startswith('當日統計資訊')]
    if declarations not in ([current], [earlier]):
        return None
    includes_fx = any(note.startswith('外幣成交值係以本公司當日下午3時30分公告匯率換算後加入成交金額。')
                      for note in notes)
    excludes_fx = '不加計外幣交易證券交易金額。' in notes
    return {'market': 'TWSE_LISTED', 'block_trades': 'INCLUDED' if declarations == [current] else 'EXCLUDED',
            'foreign_currency': ('INCLUDED' if includes_fx else 'EXCLUDED') if includes_fx != excludes_fx else 'UNKNOWN',
            'unit': 'TWD', 'trade_types': 'REGULAR_ODD_LOT_AFTER_HOURS_EXCLUDING_AUCTION_TENDER'}


def audited_scope(row, raw, record, body, cutoff):
    rec, reviewed = _review(raw, 'TURNOVER_SCOPE', cutoff)
    if (record['dataset'] != '11672' or record['format'] != MONTHLY_FORMAT or
            record['report_reference'] != row['date'] or max(record['rows'], default=None) != row['date'] or
            rec['date'] != row['date'] or
            rec['conclusion'] != 'NOTES_APPLY_TO_SESSION' or
            rec['source_url'] != record['url'] or pin(rec['source_sha256']) != record['body_sha256'] or
            pin(rec['receipt_sha256']) != record['receipt_sha256'] or
            rec['edition'] != record['distribution_edition'] or row.get('edition') != rec['edition'] or
            rec['scope'] != row['scope'] or row.get('session_specific') is not True or
            as_utc(record['recorded_at_utc']) > reviewed or
            record['rows'].get(row['date'], {}).get('amount') != row['amount']):
        raise ValueError('turnover review does not bind the report edition, date, receipt and amount')
    verified = _scope_notes(body)
    if verified is None or rec['scope'] != verified:
        raise ValueError('local scope review is unsupported by the report notes')
    return verified
