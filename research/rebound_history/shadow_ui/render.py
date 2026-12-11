"""Build one private, offline HTML file from existing SHADOW decision versions."""
import argparse
from base64 import b64encode
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

MODE = 'SHADOW_OBSERVATION_ONLY'
STUDY_ID = 'taiex-r36-private-shadow-v1'
STATES = {'TRUE': True, 'FALSE': False, 'UNKNOWN': None}
SIGNALS = {
    'seasonal_touch', 'margin_drop_2', 'margin_drop5_5', 'drawdown10', 'drawdown7',
    'kd_k20', 'day_drop3', 'high_turnover_fall', 'lower_wick', 'down4',
    'foreign_sell5', 'foreign_sell8', 'foreign_large_sell', 'foreign_turn_buy',
    'futures_short_high',
}
HORIZONS = {1, 3, 5, 10, 20, 40, 60}
ROOT = Path(__file__).resolve().parent
MAX_FILES = 12_000_000


def digest(raw):
    return sha256(raw).hexdigest()


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate JSON key: ' + key)
        value[key] = item
    return value


def _nonfinite(value):
    raise ValueError('invalid JSON number: ' + value)


def read_json(path):
    with Path(path).open('rb') as handle:
        raw = handle.read(MAX_FILES + 1)
    if len(raw) > MAX_FILES:
        raise ValueError('file too large')
    return raw, json.loads(raw, object_pairs_hook=_object, parse_constant=_nonfinite)


def _day(value):
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError('expected ISO trading date')
    return day


def _time(value):
    moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if moment.tzinfo is None:
        raise ValueError('expected timestamp with timezone')
    return moment


def _pin(value):
    if not isinstance(value, str) or re.fullmatch(r'[a-f0-9]{64}', value) is None:
        raise ValueError('invalid snapshot digest')
    return value


def _shadow(record):
    if (record['mode'] != MODE or record['study_id'] != STUDY_ID or
            record['formal_eligible'] is not False or
            type(record['formal_sample_count']) is not int or record['formal_sample_count'] != 0 or
            type(record['pit_count']) is not int or record['pit_count'] != 0):
        raise ValueError('only approved SHADOW schema with formal samples zero is accepted')


def _outcomes(rows):
    if len(rows) != 7 or {row['h'] for row in rows} != HORIZONS:
        raise ValueError('unexpected exit horizons')
    return rows


def _decision(directory):
    path = Path(directory)
    raw, record = read_json(path / 'shadow.json')
    _shadow(record)
    day = record['date']
    _day(day)
    as_of = _time(record['as_of_utc'])
    if record['late_revision'] is not (as_of > _time(record['decision_cutoff_utc'])):
        raise ValueError('inconsistent observation timing')
    if _day(record['next_session']) <= _day(day):
        raise ValueError('invalid next trading day')
    parent = record['previous_decision_sha256']
    if parent is not None:
        _pin(parent)
    signals = record['signals']
    if len(signals) != 15 or {s['key'] for s in signals} != SIGNALS:
        raise ValueError('expected exactly 15 distinct frozen signals')
    for item in signals:
        state = item.get('state')
        if state not in STATES or item.get('trigger', 'missing') is not STATES[state]:
            raise ValueError('invalid three-state signal')
    counts = {key: sum(s['state'] == key for s in signals) for key in STATES}
    if counts != record['counts']:
        raise ValueError('inconsistent signal counts')
    warm_raw, warmup = read_json(path / 'warmup.json')
    cal_raw, cal = read_json(path / 'calendar.json')
    if (digest(warm_raw) != _pin(record['warmup_sha256']) or
            digest(cal_raw) != _pin(record['calendar_sha256']) or
            warmup['calendar_sha256'] != record['calendar_sha256'] or
            warmup['as_of_date'] != day or warmup['study_id'] != STUDY_ID or warmup['mode'] != MODE or
            warmup['independent_time'] is not False or warmup['formal_samples'] != 0 or
            cal[day]['state'] != 'SESSION'):
        raise ValueError('warmup or calendar differs from snapshot')
    sessions = warmup['sessions']
    if len(sessions) != 120 or sessions[-1]['date'] != day or sessions[-1]['close'] != record['close']:
        raise ValueError('warmup cannot supply decision-day values')
    current = sessions[-1]
    source_fields = ('date', 'open', 'high', 'low', 'close', 'turnover', 'margin_100m',
                     'margin_status', 'foreign_net_100m', 'foreign_futures_net_short', 'sources')
    sources = record['observed_sources']
    manual_review = [{'kind': item['kind'], 'scope': item['scope'], 'receipt_sha256': item['receipt_sha256'],
                      'completed_at_utc': item['completed_at_utc']}
                     for item in warmup['observed_sources'].values()
                     if item['kind'] == 'margin' and item['http_status'] == 307]
    return {**record, 'sha256': digest(raw), 'counts': counts, 'outcomes': _outcomes(record['outcomes']),
            'session': {key: current[key] for key in source_fields},
            'warmup_rows': [{key: row[key] for key in source_fields} for row in sessions],
            'historical_revisions': warmup['historical_chip_revisions'], 'restrictions': manual_review,
            'calendar': {day: entry['state'] for day, entry in cal.items()},
            'latest_receipt_utc': max((s['completed_at_utc'] for s in sources.values()), key=_time, default=None)}


def _receipt(path):
    raw, saved = read_json(path)
    body = Path(path).with_suffix('.body')
    with body.open('rb') as handle:
        body_bytes = handle.read(MAX_FILES + 1)
    if (not 0 < len(body_bytes) <= MAX_FILES or len(body_bytes) != saved['bytes'] or
            digest(body_bytes) != _pin(saved['sha256']) or
            _time(saved['started_at_utc']) > _time(saved['completed_at_utc'])):
        raise ValueError('receipt and raw response mismatch')
    return digest(raw), saved, body_bytes


def _turnover_scopes(paths, versions):
    accepted = {item['observed_sources']['turnover']['receipt_sha256']: item['observed_sources']['turnover']
                for item in versions.values() if 'turnover' in item['observed_sources']}
    result = {}
    for path in paths:
        pin, saved, body = _receipt(path)
        record = accepted.get(pin)
        if (not record or saved['status'] != 200 or record['body_sha256'] != saved['sha256']
                or record['completed_at_utc'] != saved['completed_at_utc']):
            raise ValueError('turnover receipt is not linked to a supplied decision')
        payload = json.loads(body, object_pairs_hook=_object, parse_constant=_nonfinite)
        notes = payload.get('notes', [])
        if not isinstance(notes, list) or any(not isinstance(note, str) for note in notes):
            raise ValueError('invalid official turnover notes')
        result[pin] = notes
    return result


def _restrictions(paths):
    records = []
    for path in paths:
        pin, saved, _ = _receipt(path)
        url = urlsplit(saved['url'])
        if (saved['status'] != 307 or url.scheme != 'https' or url.netloc != 'www.twse.com.tw' or
                url.path not in ('/holidaySchedule/holidaySchedule', '/rwd/zh/holidaySchedule/holidaySchedule')):
            raise ValueError('expected a saved TWSE calendar HTTP 307')
        records.append({'kind': 'calendar', 'scope': 'TWSE 休市年曆', 'receipt_sha256': pin,
                        'completed_at_utc': saved['completed_at_utc']})
    return records


def dataset(decisions, outcome_files, turnover_receipts=(), blocked_receipts=(), reference_at=None):
    versions = {}
    for path in decisions:
        version = _decision(path)
        if version['sha256'] in versions:
            continue
        versions[version['sha256']] = version
    if not versions:
        raise ValueError('at least one decision snapshot is required')
    by_date = {}
    for key, record in versions.items():
        parent = record['previous_decision_sha256']
        if parent is not None and (parent not in versions or versions[parent]['date'] != record['date'] or
                _time(versions[parent]['as_of_utc']) >= _time(record['as_of_utc']) or
                versions[parent]['decision_cutoff_utc'] != record['decision_cutoff_utc']):
            raise ValueError('missing or inconsistent previous decision version')
        by_date.setdefault(record['date'], []).append(key)
    for keys in by_date.values():
        if sum(versions[key]['previous_decision_sha256'] is None for key in keys) != 1:
            raise ValueError('each session requires one original decision')
        keys.sort(key=lambda key: (_time(versions[key]['as_of_utc']), key))
    tracked = {}
    for path in outcome_files:
        raw, record = read_json(path)
        _shadow(record)
        key = _pin(record['decision_sha256'])
        if key not in versions or record['decision_date'] != versions[key]['date']:
            raise ValueError('outcome does not belong to an included decision')
        moment = _time(record['as_of_utc'])
        if moment < _time(versions[key]['as_of_utc']) or _day(record['as_of_date']) < _day(record['decision_date']):
            raise ValueError('outcome predates its decision')
        existing = tracked.get(key)
        if existing and moment == existing[0] and digest(raw) != existing[1]:
            raise ValueError('ambiguous outcome versions')
        if not existing or moment > existing[0]:
            tracked[key] = (moment, digest(raw), record)
    for key, (_, outcome_hash, record) in tracked.items():
        versions[key]['outcomes'] = _outcomes(record['outcomes'])
        versions[key]['outcome_sha256'] = outcome_hash
        versions[key]['outcome_as_of_utc'] = record['as_of_utc']
        versions[key]['calendar'].update({day: entry['state'] for day, entry in record['calendar'].items()})

    return {'dates': dict(sorted(by_date.items(), reverse=True)), 'versions': versions,
            'turnover_scopes': _turnover_scopes(turnover_receipts, versions),
            'blocked_receipts': _restrictions(blocked_receipts), 'reference_at': reference_at}


def _csp_pin(value):
    return 'sha256-' + b64encode(sha256(value.encode()).digest()).decode()


def render(payload):
    if payload['reference_at'] is not None:
        _time(payload['reference_at'])
    data = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    data = data.replace('&', '\\u0026').replace('<', '\\u003c').replace('>', '\\u003e')
    html = (ROOT / 'template.html').read_text()
    css, script = ((ROOT / name).read_text() for name in ('styles.css', 'app.js'))
    csp = f"default-src 'none'; script-src '{_csp_pin(script)}'; style-src '{_csp_pin(css)}'; base-uri 'none'; form-action 'none'"
    # Replace in one pass so any tokens in private input stay literal.
    replacements = {'CSP': csp, 'CSS': css, 'JS': script, 'DATA': data}
    return re.sub(r'\{\{(CSP|CSS|JS|DATA)\}\}', lambda m: replacements[m[1]], html)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--decision', type=Path, action='append', required=True,
                        help='engine version directory with shadow, warmup and calendar JSON')
    parser.add_argument('--outcome', type=Path, action='append', default=[])
    parser.add_argument('--turnover-receipt', type=Path, action='append', default=[],
                        help='decision-pinned FMTQIK receipt JSON with .body sibling')
    parser.add_argument('--blocked-receipt', type=Path, action='append', default=[],
                        help='TWSE calendar HTTP 307 receipt JSON with .body sibling')
    parser.add_argument('--reference-at', help='fixed display clock for a reproducible QA screenshot')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    path = args.out.resolve()
    repo = ROOT.parents[2]
    if path.is_relative_to(repo) or any((p / '.git').is_file() or (p / '.git' / 'HEAD').is_file()
                                       for p in path.parents):
        parser.error('private HTML must stay outside Git working trees')
    html = render(dataset(args.decision, args.outcome, args.turnover_receipt, args.blocked_receipt, args.reference_at))
    with path.open('x', encoding='utf-8') as result:
        result.write(html)


if __name__ == '__main__':
    main()
