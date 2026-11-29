"""Manual private SHADOW replay using approved local R3.6 and evidence files."""
import argparse
import csv
from collections import Counter
from datetime import datetime, time, timedelta, timezone
from fcntl import LOCK_EX, flock
from html import escape
from io import BytesIO, StringIO
from pathlib import Path
import tempfile
from zipfile import ZipFile

from evidence_schema import iso_date, unique_json
from forward_review import canonical
from pit_guard import TZ, as_utc
from series import frozen
from shadow_sources import (MAX_ARCHIVE, MAX_BODY, digest, historical_margin, market_close, pin, pinned_bytes,
                            private_path, read_bytes, read_sources, source)
from study import HORIZONS

MODE = 'SHADOW_OBSERVATION_ONLY'
STUDY_ID = 'taiex-r36-private-shadow-v1'
SEED_DATE = '2021-01-04'
WARMUP = 120
THRESHOLDS = {
    'seasonal_touch': 'MA60 > MA120 且 low ≤ MA60 ≤ high',
    'margin_drop_2': '融資 t/t−1 − 1 ≤ −2%',
    'margin_drop5_5': '融資 t/t−5 − 1 ≤ −5%',
    'drawdown10': '收盤距近20日高點 ≤ −10%',
    'drawdown7': '收盤距近20日高點 ≤ −7%',
    'kd_k20': '9 日 RSV 遞迴 K ≤ 20',
    'day_drop3': '單日收盤變動 ≤ −3%',
    'high_turnover_fall': '收盤下跌且成交額 > 前20日均額 × 1.4',
    'lower_wick': '收盤下跌且下影線 / 昨收 ≥ 1.2%',
    'down4': '連續收盤下跌 ≥ 4 日',
    'foreign_sell5': '連續5日同口徑外資淨額 < 0',
    'foreign_sell8': '連續8日同口徑外資淨額 < 0',
    'foreign_large_sell': '同口徑外資淨額 < −1,500 億元',
    'foreign_turn_buy': '前兩日外資淨額各 < 0 且當日 > 0',
    'futures_short_high': '當日 TXF 外資空減多 > 前60交易日最高口數',
}
STATUS_ZH = {
    'AVAILABLE': '有資料', 'NOT_PUBLISHED_OR_NO_DATA': '未發布或官方回覆無資料',
    'TIMEOUT': '擷取逾時', 'MISSING_SOURCE': '來源缺漏', 'HTTP_307': '來源回覆 HTTP 307',
    'ACCOUNTING_MISMATCH': '融資金額等式不合', 'QUARANTINED': '審查隔離',
    'NO_APPROVED_SOURCE': '缺經核准的同口徑來源', 'MISSING_REQUIRED_WINDOW': '計算窗口資料缺漏',
    'TRUE': '已觸發', 'FALSE': '未觸發', 'UNKNOWN': '輸入未知',
}


def days(first, last):
    return (first + timedelta(days=n) for n in range((last - first).days + 1))


def _csv(raw):
    return list(csv.DictReader(StringIO(raw.decode('utf-8-sig'))))


def _single_entry(old, new):
    if old is None or old.finished < new.finished:
        return new
    if old.finished == new.finished and old.receipt_sha256 != new.receipt_sha256:
        raise ValueError('ambiguous equally timed source versions')
    return old


def calendar(sources, first, last):
    annual, closures = {}, {}
    for item in sources:
        if item.kind == 'calendar':
            annual[item.scope] = _single_entry(annual.get(item.scope), item)
        elif item.kind == 'closure':
            day = next(iter(item.rows))
            closures[day] = _single_entry(closures.get(day), item)
    states = {}
    for day in days(first, last):
        ref = annual.get(str(day.year))
        if ref is None:
            continue
        status = 'CLOSED' if day.weekday() >= 5 or day in ref.rows or day in closures else 'SESSION'
        evidence = closures.get(day, ref)
        states[day] = {'state': status, 'receipt_sha256': evidence.receipt_sha256}
    return states


def next_session(cal, day):
    for candidate in days(day + timedelta(days=1), day + timedelta(days=15)):
        if candidate not in cal:
            raise ValueError('calendar does not cover next trading open')
        if cal[candidate]['state'] == 'SESSION':
            return candidate
    raise ValueError('next trading session unverified')


def market_versions(sources):
    # Each report version is preserved by its independently pinned receipt.
    versions = {}
    for entry in sorted(sources, key=lambda item: (item.finished, item.receipt_sha256)):
        if entry.kind not in ('ohlc', 'turnover', 'futures', 'margin'):
            continue
        dates = entry.rows if entry.kind != 'margin' else [iso_date(entry.scope)]
        for day in dates:
            key = entry.kind, day
            previous = versions.get(key)
            if previous is not None and entry.kind == 'margin' and entry.status != 'AVAILABLE':
                if previous.status == 'AVAILABLE':
                    continue  # A failed attempt does not erase already received data.
            versions[key] = _single_entry(previous, entry)
    return versions


def _merge(price, turnover):
    if price['close'] != turnover['close']:
        raise ValueError('dual-source close conflict')
    return {**{k: float(v) for k, v in price.items()}, 'turnover': turnover['turnover']}


def _nested_reader(archive):
    infos = archive.infolist()
    names = [i.filename for i in infos]
    if len(names) != len(set(names)):
        raise ValueError('duplicate archive members')

    def read(name):
        info = archive.getinfo(name)
        if (info.file_size > MAX_BODY or info.is_dir() or
                (info.external_attr >> 16) & 0o170000 == 0o120000):
            raise ValueError('unsafe historical archive member')
        return archive.read(info)
    return read


def _history(raw, cutoff):
    """Replay the approved history all the way back to the frozen KD seed."""
    with ZipFile(BytesIO(raw)) as archive:
        read = _nested_reader(archive)
        history = _csv(read('results/input_series.csv'))
        ledger = _csv(read('results/sessions.csv'))
        ledger_dates = [iso_date(row['date']) for row in ledger]
        if not ledger_dates or ledger_dates != list(days(ledger_dates[0], ledger_dates[-1])):
            raise ValueError('historical civil-date ledger has a gap')
        dates = [row['date'] for row in ledger if row['state'] == 'SESSION_TWO_OFFICIAL_REPORTS']
        if ([row['date'] for row in history] != dates or not dates or dates[0] != SEED_DATE or
                any(row['segment'] != history[0]['segment'] for row in history) or
                any(row['state'] == 'UNALIGNED_OR_MISSING_REPORT' for row in ledger)):
            raise ValueError('frozen KD history starts late or has a trading-session gap')
        cached, provenance, records = {}, {}, {}

        def historical_source(kind, tag, scope):
            key = kind, tag
            if key not in cached:
                name = f'raw/{kind}/{tag}'
                body, receipt = read(name + '.body'), read(name + '.json')
                found = (historical_margin(scope, body, receipt, cutoff) if kind == 'margin'
                         else source(kind, scope, body, receipt, cutoff))
                cached[key] = found
                provenance[found.receipt_sha256] = found.provenance()
            return cached[key]

        for row in history:
            date = iso_date(row['date'])
            if date > cutoff.astimezone(TZ).date():
                break
            month = row['date'][:7]
            item = {}
            for kind in ('ohlc', 'turnover'):
                item[kind] = historical_source(kind, month, month + '-01')
            data = _merge(item['ohlc'].rows[date], item['turnover'].rows[date])
            if any(data[k] != float(row[k]) for k in (*item['ohlc'].rows[date], 'turnover')):
                raise ValueError('approved history differs from saved official reports')
            records[date] = {'date': row['date'], **data,
                             'margin_100m': float(row['margin_100m']) if row['margin_100m'] else None,
                             'foreign_net_100m': None,
                             'foreign_futures_net_short': int(row['foreign_futures_net_short'])
                             if row['foreign_futures_net_short'] else None,
                             'sources': {k: v.receipt_sha256 for k, v in item.items()},
                             'margin_status': 'MISSING_SOURCE'}

        excluded = set(unique_json(read('results/summary.json'))['margin_excluded_by_review'])
        for date, row in list(records.items())[-WARMUP:]:
            found = historical_source('margin', row['date'], row['date'])
            row['sources']['margin'] = found.receipt_sha256
            if row['date'] in excluded:
                row['margin_status'] = 'QUARANTINED'
                verified = None
            else:
                row['margin_status'] = found.status
                verified = found.rows.get(date)
            if verified != row['margin_100m']:
                raise ValueError('approved margin differs from saved report')
        last = max(records)
        year = str(last.year)
        if any(date.year != last.year for date in list(records)[-WARMUP:]):
            raise ValueError('historical chip reconciliation must cover all warmup years')
        fut = historical_source('futures', year, [year + '-01-01', last.isoformat()])
        for date, row in list(records.items())[-WARMUP:]:
            if fut.rows.get(date) != row['foreign_futures_net_short']:
                raise ValueError('approved TXF differs from saved report')
            row['sources']['futures'] = fut.receipt_sha256
    return records, provenance


CHIP_FIELDS = {'margin': 'margin_100m', 'futures': 'foreign_futures_net_short'}


def _historical_chip_revisions(rows, candidates, baseline_receipts, last_historical, deadline):
    """Reconcile receipt-pinned updates over a copy of each baseline chip row."""
    warm_days = {day for day in list(rows)[-WARMUP:] if day <= last_historical}
    eligible = {}
    for item in candidates:
        if item.kind not in CHIP_FIELDS:
            continue
        item_days = {iso_date(item.scope)} if item.kind == 'margin' else item.rows.keys()
        for day in warm_days.intersection(item_days):
            eligible.setdefault((day, item.kind), []).append(item)

    audit = []
    for (day, kind), items in sorted(eligible.items()):
        row = rows[day]
        field = CHIP_FIELDS[kind]
        baseline_value = row.get(field)
        baseline_pin = row.get('sources', {}).get(kind)
        baseline_meta = baseline_receipts.get(baseline_pin)
        baseline_time = as_utc(baseline_meta['completed_at_utc']) if baseline_meta else None
        quarantined = kind == 'margin' and row.get('margin_status') == 'QUARANTINED'
        selected = None
        decisions = []
        for item in sorted(items, key=lambda x: (x.finished, x.receipt_sha256)):
            proposed = item.rows.get(day)
            if item.status != 'AVAILABLE' or proposed is None:
                status = 'UNAVAILABLE'
            elif quarantined:
                status = 'REVIEW_REQUIRED_QUARANTINE'
            elif baseline_pin and baseline_time is None:
                status = 'REVIEW_REQUIRED_BASELINE_TIME'
            elif baseline_time is not None and item.finished <= baseline_time:
                status = 'BASELINE_OR_OLDER'
            else:
                selected = _single_entry(selected, item)
                status = 'ELIGIBLE'
            decisions.append((item, proposed, status))

        if selected is not None and selected.rows[day] != baseline_value:
            row = {**row, field: selected.rows[day],
                   'sources': {**row.get('sources', {}), kind: selected.receipt_sha256}}
            if kind == 'margin':
                row['margin_status'] = 'AVAILABLE'
            rows[day] = row

        for item, proposed, status in decisions:
            if status == 'ELIGIBLE':
                if item is not selected:
                    status = 'SUPERSEDED'
                elif proposed == baseline_value:
                    status = 'BASELINE_CONFIRMED'
                else:
                    status = 'ADOPTED_FILL' if baseline_value is None else 'ADOPTED_REVISION'
            audit.append({
                'date': day.isoformat(), 'kind': kind, 'status': status,
                'baseline_value': baseline_value, 'baseline_receipt_sha256': baseline_pin,
                'baseline_completed_at_utc': baseline_meta['completed_at_utc'] if baseline_meta else None,
                'candidate_value': proposed, 'candidate_receipt_sha256': item.receipt_sha256,
                'candidate_completed_at_utc': item.finished.isoformat(), 'candidate_status': item.status,
                'active_value': row.get(field), 'active_receipt_sha256': row.get('sources', {}).get(kind),
                'received_after_decision_cutoff': item.finished > deadline if deadline is not None else None,
            })
    return audit


def _extend_history(rows, sources, cal, target, *, baseline_receipts=None, cutoff=None, deadline=None):
    sources = [item for item in sources if cutoff is None or item.finished <= cutoff]
    last_historical = max(rows)
    versions = market_versions(sources)
    for (kind, date), item in versions.items():
        if kind in ('ohlc', 'turnover') and last_historical < date <= target and cal.get(date, {}).get('state') != 'SESSION':
            raise ValueError('official price row conflicts with trading calendar')
        if date in rows and kind in ('ohlc', 'turnover'):
            values = item.rows[date]
            if any((values[k] if k == 'turnover' else float(values[k])) != rows[date][k]
                   for k in values):
                raise ValueError('price revision of the pinned baseline requires a separately reviewed history version')

    for day in days(last_historical + timedelta(days=1), target):
        if day not in cal:
            raise ValueError('missing trading calendar date')
        if cal[day]['state'] != 'SESSION':
            continue
        price = versions.get(('ohlc', day))
        turnover = versions.get(('turnover', day))
        if price is None or turnover is None:
            raise ValueError('missing trading session quote')
        margin, futures = versions.get(('margin', day)), versions.get(('futures', day))
        refs = {'ohlc': price, 'turnover': turnover, 'margin': margin, 'futures': futures}
        rows[day] = {'date': day.isoformat(), **_merge(price.rows[day], turnover.rows[day]),
                     'margin_100m': margin.rows.get(day) if margin else None,
                     'foreign_net_100m': None,
                     'foreign_futures_net_short': futures.rows.get(day) if futures else None,
                     'sources': {k: v.receipt_sha256 for k, v in refs.items() if v},
                     'margin_status': margin.status if margin else 'MISSING_SOURCE'}

    return _historical_chip_revisions(rows, sources, baseline_receipts or {}, last_historical, deadline)


def _signals(rules, rows):
    indicators = rules['indicators'](rows)
    current, prev = indicators[-1], indicators[-2]
    states = rules['signals'](indicators, len(indicators) - 1)
    if set(states) != THRESHOLDS.keys() or set(rules['LABELS']) != THRESHOLDS.keys():
        raise ValueError('frozen 15-signal inventory mismatch')
    margin = current['margin_100m']
    prior_futures = [r['foreign_futures_net_short'] for r in indicators[-61:-1]]
    top = max(prior_futures) if len(prior_futures) == 60 and None not in prior_futures else None
    futures = current['foreign_futures_net_short']

    def percent(value):
        return None if value is None else value * 100

    values = {
        'seasonal_touch': [current['low'], current['high'], current['ma60'], current['ma120']],
        'margin_drop_2': [margin, prev['margin_100m']],
        'margin_drop5_5': [margin, indicators[-6]['margin_100m']],
        'drawdown10': percent(current['drawdown20']), 'drawdown7': percent(current['drawdown20']),
        'kd_k20': current['k'], 'day_drop3': percent(current['day_return']),
        'high_turnover_fall': [prev['close'], current['close'], current['turnover'], current['turnover_prev20']],
        'lower_wick': [current[k] for k in ('open', 'close', 'low')] + [prev['close']],
        'down4': current['down_streak'],
        'foreign_sell5': None, 'foreign_sell8': None, 'foreign_large_sell': None, 'foreign_turn_buy': None,
        'futures_short_high': {'current': futures, 'prior60_max': top,
                               'excess': futures - top if futures is not None and top is not None else None},
    }
    final = []
    for key, threshold in THRESHOLDS.items():
        verdict = states[key]
        state = 'UNKNOWN' if verdict is None else 'TRUE' if verdict is True else 'FALSE'
        if verdict is not None and type(verdict) is not bool:
            raise ValueError('frozen signal returned an invalid state')
        reason = None
        if verdict is None:
            if key.startswith('foreign_'):
                reason = 'NO_APPROVED_SOURCE'
            elif key.startswith('margin_') and margin is None:
                reason = current['margin_status']
            else:
                reason = 'MISSING_REQUIRED_WINDOW'
        label = rules['LABELS'][key] if key != 'high_turnover_fall' else '放量下跌'
        final.append({'key': key, 'label': label, 'threshold': threshold, 'state': state,
                      'trigger': verdict, 'reason': reason, 'observed': values[key]})
    start = len(indicators) - WARMUP
    before = indicators[start - 1] if start else {}
    kd = {'seed_date': SEED_DATE, 'seed_k': 50, 'seed_d': 50,
          'replayed_sessions': len(indicators),
          'before_window': {k: before.get(k) for k in ('date', 'k', 'd')},
          'first_window': {k: indicators[start][k] for k in ('date', 'k', 'd')},
          'as_of': {k: current[k] for k in ('date', 'k', 'd')},
          'history_rows_sha256': digest(canonical(rows))}
    return final, kd


def _load(root, spec, spec_pin, cutoff):
    root = private_path(root)
    raw = pinned_bytes(private_path(spec), spec_pin)
    manifest = unique_json(raw)
    if (set(manifest) != {'schema_version', 'mode', 'study_id', 'history_sha256', 'frozen_sha256', 'sources'} or
            type(manifest['schema_version']) is not int or manifest['schema_version'] != 1 or
            manifest['mode'] != MODE or manifest['study_id'] != STUDY_ID):
        raise ValueError('SHADOW evidence manifest required')
    sources, late = read_sources(root, manifest['sources'], cutoff)
    return root, manifest, sources, late


def _trusted_archive(root, name, expected):
    path = root / 'base' / name
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError('base archive cannot be symlinked')
    return pinned_bytes(path, expected, MAX_ARCHIVE)


def _observation_time(as_of, cutoff, deadline):
    if cutoff < market_close(as_of) or deadline < market_close(as_of):
        raise ValueError('SHADOW cutoffs must follow session close')
    if cutoff > datetime.now(timezone.utc):
        raise ValueError('as-of cutoff is in the future')


def build(root, spec, spec_pin, as_of, cutoff, deadline):
    target = iso_date(as_of)
    cutoff, deadline = as_utc(cutoff), as_utc(deadline)
    _observation_time(target, cutoff, deadline)
    root, manifest, sources, late = _load(root, spec, spec_pin, cutoff)
    historical = _trusted_archive(root, 'history.zip', manifest['history_sha256'])
    rules_raw = _trusted_archive(root, 'frozen.zip', manifest['frozen_sha256'])
    with tempfile.TemporaryDirectory(prefix='shadow-frozen-') as tmp:
        path = Path(tmp) / 'frozen.zip'
        path.write_bytes(rules_raw)
        from forward_capture import verify_frozen_archive
        verify_frozen_archive(path, pin(manifest['frozen_sha256']))
        rules, frozen_manifest = frozen(path, pin(manifest['frozen_sha256']))
    rows, provenance = _history(historical, cutoff)
    last_historical = max(rows)
    if target <= last_historical:
        raise ValueError('SHADOW target must follow the approved historical baseline')
    if len(rows) < WARMUP:
        raise ValueError('approved history is too short for warmup')
    cal = calendar(sources, list(rows)[-WARMUP], target + timedelta(days=15))
    if cal.get(target, {}).get('state') != 'SESSION':
        raise ValueError('as-of date is not a verified trading day')
    next_day = next_session(cal, target)
    if deadline >= datetime.combine(next_day, time(9), tzinfo=TZ):
        raise ValueError('decision cutoff must precede next verified trading open')
    historical_revisions = _extend_history(rows, sources, cal, target, baseline_receipts=provenance,
                                           cutoff=cutoff, deadline=deadline)
    warm = list(rows.values())[-WARMUP:]
    if [day.isoformat() for day in days(iso_date(warm[0]['date']), target)
            if cal.get(day, {}).get('state') == 'SESSION'] != [row['date'] for row in warm]:
        raise ValueError('warmup trading sessions disagree with its reviewed calendar')
    final, kd = _signals(rules, list(rows.values()))
    seen = {entry.receipt_sha256: entry.provenance() for entry in sources}
    source_manifest = {**provenance, **seen}
    start = iso_date(warm[0]['date'])
    for row in warm:
        row['calendar_receipt_sha256'] = cal[iso_date(row['date'])]['receipt_sha256']
    calendar_record = {d.isoformat(): cal[d] for d in days(start, target)}
    warmup = {'schema_version': 1, 'mode': MODE, 'study_id': STUDY_ID, 'as_of_date': as_of,
              'history_sha256': pin(manifest['history_sha256']), 'frozen_sha256': pin(manifest['frozen_sha256']),
              'frozen_member_sha256': frozen_manifest['files_sha256']['tools/backtest.py'],
              'evidence_manifest_sha256': pin(spec_pin), 'calendar_sha256': digest(canonical(calendar_record)),
              'kd': kd, 'sessions': warm, 'observed_sources': source_manifest, 'unavailable_at_cutoff': late,
              'historical_chip_revisions': historical_revisions,
              'independent_time': False, 'formal_samples': 0}
    snapshot = {'schema_version': 1, 'mode': MODE, 'study_id': STUDY_ID, 'date': as_of,
                'as_of_utc': cutoff.isoformat(), 'decision_cutoff_utc': deadline.isoformat(),
                'late_revision': cutoff > deadline, 'formal_eligible': False, 'pit_count': 0,
                'formal_sample_count': 0, 'shadow_session_count': 1,
                'observation_key': f'{STUDY_ID}/{as_of}', 'close': rows[target]['close'],
                'observed_sources': {k: {**seen[v], 'observed_after_decision_cutoff':
                                         as_utc(seen[v]['completed_at_utc']) > deadline}
                                     for k, v in rows[target]['sources'].items()},
                'next_session': next_day.isoformat(), 'margin_status': rows[target]['margin_status'],
                'cash_status': 'NO_APPROVED_SOURCE', 'signals': final,
                'counts': {state: sum(row['state'] == state for row in final) for state in ('TRUE', 'FALSE', 'UNKNOWN')},
                'warmup_coverage': {key: sum(row[field] is not None for row in warm)
                                    for key, field in {'prices': 'close', 'futures': 'foreign_futures_net_short',
                                                       'margin': 'margin_100m', 'cash': 'foreign_net_100m'}.items()},
                'warmup_sha256': digest(canonical(warmup)), 'calendar_sha256': warmup['calendar_sha256'],
                'historical_chip_revision_counts': dict(sorted(Counter(
                    entry['status'] for entry in historical_revisions).items())),
                'outcomes': [{'h': h, 'status': 'PENDING', 'percent': None} for h in HORIZONS]}
    return snapshot, warmup, calendar_record


def render(snapshot):
    def cell(value):
        return '<td>' + escape(str(value)) + '</td>'

    def row(values):
        return '<tr>' + ''.join(map(cell, values)) + '</tr>'

    signals = ''.join(row((s['label'], s['threshold'], s['state'], STATUS_ZH[s['state']],
                           STATUS_ZH.get(s['reason'], ''), s['observed'])) for s in snapshot['signals'])
    receipts = ''.join(row((kind, value['completed_at_utc'], value['status'],
                             STATUS_ZH.get(value['status'], value['status']), value['body_sha256']))
                       for kind, value in snapshot['observed_sources'].items())
    return ('''<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>台股反彈地圖｜私人觀察</title>
<style>body{font:16px system-ui;margin:2rem;color:#233}th,td{padding:.45rem;text-align:left;border-bottom:1px solid #ddd}</style>
<h1>台股反彈地圖｜私人觀察</h1>'''
            + f'<p>{MODE} · {escape(snapshot["date"])} · 資料截至 {escape(snapshot["as_of_utc"])}</p>'
            + '<p>正式樣本 0。重疊訊號使用相同交易日。正式 PIT／OOS 仍待驗收。</p>'
            + ('<p>此版觀察晚於原決策截止。</p>' if snapshot['late_revision'] else '')
            + f'<p>收盤 {snapshot["close"]} · 120 日完整度 {escape(str(snapshot["warmup_coverage"]))}</p>'
            + f'<p>已觸發／未觸發／未知 {escape(str(snapshot["counts"]))}</p>'
            + f'<p>融資 {STATUS_ZH[snapshot["margin_status"]]} · 外資現貨 {STATUS_ZH[snapshot["cash_status"]]}</p>'
            + '<h2>來源與取得時間</h2><table><tr><th>來源<th>取得 UTC<th>狀態<th>說明<th>SHA256'
            + receipts + '</table><h2>凍結訊號</h2><table>'
            + '<tr><th>訊號<th>門檻<th>狀態<th>判定<th>缺值原因<th>觀察值'
            + signals + '</table></html>\n')


def write_version(root, category, day, files):
    iso_date(day)
    if category not in ('decisions', 'outcomes'):
        raise ValueError('invalid SHADOW output category')
    root = private_path(root)
    target_root = root / STUDY_ID / category / day
    private_path(target_root)
    target_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    checks = ''.join(f'{digest(body)}  {name}\n' for name, body in sorted(files.items())).encode()
    destination = target_root / digest(checks)
    files = {**files, 'SHA256SUMS': checks}
    with tempfile.TemporaryDirectory(prefix='.pending-', dir=target_root) as temporary:
        stage = Path(temporary) / 'entry'
        stage.mkdir(mode=0o700)
        for name, raw in files.items():
            (stage / name).write_bytes(raw)
        try:
            stage.rename(destination)
        except OSError:
            if (destination.is_symlink() or not destination.is_dir() or
                    set(files) != {p.name for p in destination.iterdir()} or
                    any((destination / n).is_symlink() or (destination / n).read_bytes() != b
                        for n, b in files.items())):
                raise
    return destination


def _check_revision(parent, previous_pin, snapshot, new_manifest):
    if previous_pin is None:
        for folder in parent.iterdir():
            if folder.is_dir() and not folder.is_symlink():
                path = folder / 'shadow.json'
                if path.is_file() and path.read_bytes() == canonical(snapshot):
                    return
        if any(not child.name.startswith('.') for child in parent.iterdir()):
            raise ValueError('a revised observation requires a prior decision pin')
        return
    expected = pin(previous_pin)
    previous_path = next((p / 'shadow.json' for p in parent.iterdir()
                          if p.is_dir() and not p.is_symlink() and (p / 'shadow.json').is_file()
                          and digest(read_bytes(p / 'shadow.json')) == expected), None)
    if previous_path is None:
        raise ValueError('prior shadow decision pin absent')
    earlier = unique_json(pinned_bytes(previous_path, expected))
    if (earlier.get('mode') != MODE or earlier.get('study_id') != STUDY_ID or
            earlier.get('date') != snapshot['date'] or earlier.get('formal_eligible') is not False or
            as_utc(earlier['as_of_utc']) >= as_utc(snapshot['as_of_utc']) or
            earlier['decision_cutoff_utc'] != snapshot['decision_cutoff_utc']):
        raise ValueError('invalid earlier shadow version or changed decision cutoff')
    old_warmup = unique_json(pinned_bytes(previous_path.with_name('warmup.json'), earlier['warmup_sha256']))
    old = unique_json(pinned_bytes(previous_path.with_name('evidence.json'),
                                   old_warmup['evidence_manifest_sha256']))
    new = unique_json(new_manifest)
    if (any(old[key] != new[key] for key in ('history_sha256', 'frozen_sha256')) or
            any(source not in new['sources'] for source in old['sources'])):
        raise ValueError('raw revisions must append source versions and preserve baseline pins')


def observe(root, spec, spec_pin, as_of, cutoff, deadline, out, previous_pin=None):
    private_path(out)
    snapshot, warmup, calendar_record = build(root, spec, spec_pin, as_of, cutoff, deadline)
    raw_manifest = pinned_bytes(private_path(spec), spec_pin)
    parent = private_path(Path(out) / STUDY_ID / 'decisions' / as_of)
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    snapshot['previous_decision_sha256'] = pin(previous_pin) if previous_pin is not None else None
    with (parent / '.write.lock').open('ab') as lock:
        flock(lock, LOCK_EX)
        _check_revision(parent, previous_pin, snapshot, raw_manifest)
        return write_version(out, 'decisions', as_of, {'shadow.json': canonical(snapshot),
                             'warmup.json': canonical(warmup), 'calendar.json': canonical(calendar_record),
                             'evidence.json': raw_manifest, 'SHADOW.html': render(snapshot).encode()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('evidence_root', type=Path)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('manifest_sha256')
    parser.add_argument('--as-of', required=True)
    parser.add_argument('--as-of-utc', required=True)
    parser.add_argument('--decision-cutoff-utc', required=True)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--previous-decision-sha256')
    args = parser.parse_args()
    print(observe(args.evidence_root, args.manifest, args.manifest_sha256, args.as_of,
                  args.as_of_utc, args.decision_cutoff_utc, args.out, args.previous_decision_sha256))


if __name__ == '__main__':
    main()
