"""Read qualified market and chip evidence for display outside the research ledger."""
from datetime import date, timedelta
from hashlib import sha256
from pathlib import PurePosixPath
from statistics import mean

from evidence_schema import unique_json
from pit_guard import TZ
from runtime_sources import acquisition
from shadow import calendar, days, market_versions
from shadow_sources import historical_margin, pin, source, source_url

CHIPS = ('margin_100m', 'foreign_futures_net_short', 'foreign_net_100m')


def digest(raw):
    return sha256(raw).hexdigest()


def read_manifest_sources(read, entries, cutoff, prefix):
    records = []
    for entry in entries:
        kind, scope = entry['kind'], entry['scope']
        member = prefix + entry['member']
        receipt = read(member + '.json')
        if digest(receipt) != pin(entry['receipt_sha256']):
            raise ValueError('changed versioned source receipt')
        meta = unique_json(receipt)
        raw = None if meta.get('status') is None else read(member + '.body')
        records.append(source(kind, scope, raw, receipt, cutoff))
    return records


def archived_chips(read, names, inputs, excluded_dates, cutoff, rejected):
    """Check every row against the dated balance and applicable TXF raw CSV."""
    futures, margins, missing = {}, {}, {}
    failed = {x['key'] for x in rejected if x['source'] == 'futures'}
    for name in sorted(names):
        path = PurePosixPath(name)
        if path.suffix != '.json' or len(path.parts) != 3 or path.parts[0] != 'raw':
            continue
        kind, label = path.parts[1], path.stem
        if kind not in ('futures', 'futures_alternates', 'margin'):
            continue
        raw = read(str(path.with_suffix('.body'))) if str(path.with_suffix('.body')) in names else None
        receipt = read(name)
        if kind == 'margin':
            if label in excluded_dates:
                missing[label] = 'QUARANTINED'
                continue
            observed = historical_margin(label, raw, receipt, cutoff)
            value = observed.rows.get(date.fromisoformat(label))
            if value is not None:
                margins[label] = value
            else:
                missing[label] = observed.status
        else:
            year = '2023' if kind == 'futures_alternates' else label
            last = inputs[-1]['date'] if year == inputs[-1]['date'][:4] else year + '-12-31'
            scope = ['2023-11-17', last] if kind == 'futures_alternates' else [year + '-01-01', last]
            if kind == 'futures' and label in failed:
                meta = unique_json(receipt)
                source_url('futures', scope, meta['url'])
                source_url('futures', scope, meta['effective_url'])
                if raw is None or len(raw) != meta['bytes'] or digest(raw) != pin(meta['sha256']):
                    raise ValueError('excluded TXF body does not match preserved receipt')
                continue
            checked = source('futures', scope, raw, receipt, cutoff)
            for day, value in checked.rows.items():
                if day.isoformat() in futures and futures[day.isoformat()] != value:
                    raise ValueError('conflicting historical TXF rows')
                futures[day.isoformat()] = value
    for row in inputs:
        day = row['date']
        if (row[CHIPS[0]] != margins.get(day) or row[CHIPS[1]] != futures.get(day) or row[CHIPS[2]] is not None):
            raise ValueError('archived chip series differs from verified source: ' + day)
    return missing


def restricted_price(read, tag, kind, day):
    member = 'evidence/raw/' + tag
    receipt = read(member + '.json')
    raw = read(member + '.body')
    record = unique_json(receipt)
    source_url(kind, day, record['url'])
    source_url(kind, day, record['effective_url'])
    if (record['status'] != 307 or len(raw) != record['bytes'] or digest(raw) != pin(record['sha256'])):
        raise ValueError('restricted price evidence does not reconcile')
    return {'status': record['status'], 'receipt_sha256': digest(receipt), 'body_sha256': digest(raw)}


def recovery_report(read, tag, dataset, fmt, cutoff):
    body, receipt = [read('raw/' + tag + ext) for ext in ('.body', '.json')]
    saved = unique_json(receipt)
    entry = {'dataset': dataset, 'format': fmt, 'url': saved['url'], 'acquisition': 'HTTP',
             'recorded_at_utc': saved['completed_at_utc'], 'body_sha256': digest(body),
             'receipt_sha256': digest(receipt)}
    return acquisition(entry, body, receipt, cutoff.astimezone(TZ).date().isoformat(), cutoff)


def recovery_quotes(read, cutoff):
    prices = recovery_report(read, 'api-ohlc', '11755', 'JSON', cutoff)
    csv_turn = recovery_report(read, 'csv11672', '11672', 'CSV', cutoff)
    api_turn = recovery_report(read, 'api-turnover', '11672', 'JSON', cutoff)
    api_index = recovery_report(read, 'api-index', '11555', 'JSON', cutoff)
    csv_index = recovery_report(read, 'csv11555', '11555', 'CSV', cutoff)
    rows = {}
    for day, market in sorted((csv_turn['rows'] | api_turn['rows']).items()):
        p = prices['rows'].get(day)
        index = (csv_index['rows'] | api_index['rows']).get(day)
        if index is None or not all(float(row['close']) == float(market['close']) for row in
                                    [index, *(r['rows'][day] for r in (prices, csv_turn, api_turn)
                                              if day in r['rows'])]):
            raise ValueError('cross-report market close mismatch: ' + day)
        rows[day] = ({k: float(v) for k, v in p.items()} if p else {'close': float(market['close'])}) | {
            'turnover': market['amount'],
            'price_status': 'RECOVERY_OHLC' if p else 'RECOVERY_CLOSE_ONLY',
            'price_receipts': [r['receipt_sha256'] for r in (prices, csv_turn, api_turn, api_index, csv_index)
                               if day in r['rows']]}
    return rows


def extend(inputs, records, recovery, isolated, versions, isolated_txf):
    first = date.fromisoformat(inputs[-1]['date']) + timedelta(days=1)
    end = date.fromisoformat(max(recovery))
    cal = calendar(records, first, end)
    observed = {o['date']: o for o in versions}
    candidates = market_versions(records)
    new_rows = []
    segment = inputs[-1]['segment']
    price_block = list(inputs[-120:])
    for day in days(first, end):
        if cal.get(day, {}).get('state') == 'CLOSED':
            if day.isoformat() in recovery or day.isoformat() in observed:
                raise ValueError('sealed quote conflicts with known closure')
            continue
        key = day.isoformat()
        quote = {'price_status': 'MISSING' if day in cal else 'UNCONFIRMED_CALENDAR'}
        price, turnover = (candidates.get((k, day)) for k in ('ohlc', 'turnover'))
        if day in cal and price and turnover and price.rows[day]['close'] == turnover.rows[day]['close']:
            quote = {k: float(v) for k, v in price.rows[day].items()} | {
                'turnover': turnover.rows[day]['turnover'], 'price_status': 'LATE_ARCHIVE_OHLC',
                'price_receipts': [price.receipt_sha256, turnover.receipt_sha256]}
        if key in recovery:
            quote = recovery[key]
        margin, futures = (candidates.get((k, day)) for k in ('margin', 'futures'))
        row = dict.fromkeys(('open', 'high', 'low', 'close', 'turnover', 'ma20', 'ma60', 'ma120',
                             'drawdown20', 'day_return', *CHIPS)) | quote | {
            'date': key, 'segment': segment, 'calendar': 'REVIEWED_SESSION' if day in cal else 'UNCONFIRMED',
            'observation': 'COMPLETE_PRIVATE' if key in observed else 'MARKET_ONLY',
            'chip_receipts': {k: r.receipt_sha256 for k, r in [('margin', margin), ('txf', futures)] if r},
            'margin_status': margin.status if margin else 'MISSING_SOURCE'}
        if day in cal:
            row[CHIPS[0]] = margin.rows.get(day) if margin else None
            row[CHIPS[1]] = futures.rows.get(day) if futures else None
        if key == isolated['target_date']:
            row['observation'] = 'ISOLATED'
            row['calendar'] = 'ISOLATED_SESSION'
            row['margin_status'] = 'QUARANTINED_ACCOUNTING_MISMATCH'
            row[CHIPS[0]] = None
            row['isolated_close'] = float(isolated['ohlc'][3])
            if row[CHIPS[1]] != isolated_txf:
                raise ValueError('isolated TXF component differs from raw CSV')
        if key in observed:
            version = observed[key]
            # Verify matching qualified prices while leaving the sealed decisions untouched.
            if any(row[k] != version['quote'][k] for k in ('open', 'high', 'low', 'close')):
                raise ValueError('extension price differs from private observation')
            row['observation_signals'] = {s['key']: s['state'] for s in version['signals']}
        if row['close'] is None or day not in cal:
            price_block.clear()
            segment += 1
        else:
            extend_indicators(row, price_block)
            price_block.append(row)
        row['segment'] = segment
        new_rows.append(row)
    return new_rows


def extend_indicators(row, prior):
    closes = [r['close'] for r in prior[-119:]] + [row['close']]
    for n in (20, 60, 120):
        if len(closes) >= n:
            row['ma' + str(n)] = mean(closes[-n:])
    high = [r['high'] for r in prior[-19:]] + [row['high']]
    if len(high) == 20 and None not in high:
        row['drawdown20'] = row['close'] / max(high) - 1
    if prior:
        row['day_return'] = row['close'] / prior[-1]['close'] - 1


def complete_window(rows, index, field, prior, *, include=True):
    start = index - prior
    if start < 0:
        return None
    window = rows[start:index + 1]
    if (any(row[field] is None or row.get('calendar') == 'UNCONFIRMED' for row in window)
            or len({row.get('chip_segment', row['segment']) for row in window}) != 1):
        return None
    return [row[field] for row in (window if include else window[:-1])]


def chip_metrics(rows, index):
    current = rows[index]
    margin, txf = current[CHIPS[0]], current[CHIPS[1]]
    result = {'margin': {}, 'txf': {}}
    for h in (1, 5):
        mm, ff = [complete_window(rows, index, k, h) for k in CHIPS[:2]]
        result['margin'][str(h)] = [margin - mm[0], margin / mm[0] - 1] if mm else None
        result['txf'][str(h)] = txf - ff[0] if ff else None
    for h in (20, 60):
        series = complete_window(rows, index, CHIPS[0], h - 1)
        result['margin']['high' + str(h)] = [max(series), margin - max(series), margin / max(series) - 1] if series else None
    segment = complete_window(rows, index, CHIPS[1], 60, include=False)
    result['txf']['prior60'] = [max(segment), min(segment), txf - max(segment)] if segment else None
    return result


def coverage(rows, fields):
    report = {}
    for field in fields:
        valid = [row['date'] for row in rows if row.get(field) is not None]
        missing = [row['date'] for row in rows if row.get(field) is None]
        report[field] = {'available': len(valid), 'total': len(rows), 'first': valid[0] if valid else None,
                         'last': valid[-1] if valid else None, 'missing': missing}
    return report
