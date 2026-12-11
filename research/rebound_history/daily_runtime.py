"""Run the daily SHADOW pipeline offline in an isolated candidate store."""
import argparse
from datetime import datetime, timezone
from fcntl import LOCK_EX, flock
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from evidence_schema import iso_date, unique_json
from forward_review import canonical
from pit_guard import TZ, as_utc
from runtime_sources import acquisition, crosscheck
from runtime_reviews import annual_review, audited_scope, single_session_review, verified_days
from shadow import MODE, STUDY_ID, observe
from shadow_sources import digest, market_close, pin, pinned_bytes, private_path, read_bytes
from shadow_ui.render import dataset, render
from track import track

CALENDAR_STATES = {'CONFIRMED_SESSION', 'WEEKEND_OR_CLOSED', 'EMERGENCY_CLOSED',
                   'MANUAL_SINGLE_SESSION', 'STALE_CALENDAR', 'SOURCE_RESTRICTION_MANUAL_REVIEW',
                   'UNCONFIRMED_SESSION'}
SCOPE_AXES = ('market', 'block_trades', 'foreign_currency', 'unit', 'trade_types')
MODES = {'ISOLATED_ONLY', 'REHEARSE_APPROVED_ENGINE'}


def calendar_gate(entry, day, cutoff, restricted=False, *, verified=None):
    state = entry['status']
    target = iso_date(day)
    if state not in CALENDAR_STATES or entry['date'] != day:
        raise ValueError('calendar evidence is only valid for its exact date')
    if restricted:
        return 'SOURCE_RESTRICTION_MANUAL_REVIEW'
    if state == 'MANUAL_SINGLE_SESSION':
        if verified is not None and verified.get('date') == day and target.weekday() < 5:
            return state
    elif state in {'CONFIRMED_SESSION', 'WEEKEND_OR_CLOSED', 'EMERGENCY_CLOSED'}:
        if verified is not None and verified['year'] == target.year:
            if cutoff > verified['valid_through']:
                return 'STALE_CALENDAR'
            is_closed = target.weekday() >= 5 or target in verified['closed']
            if state == 'WEEKEND_OR_CLOSED' and is_closed:
                return state
            if state == 'EMERGENCY_CLOSED' and target in verified['closed']:
                if any('臨時' in value for value in verified['closed'][target]):
                    return state
            if state == 'CONFIRMED_SESSION' and not is_closed:
                return state
    else:
        return state
    return 'UNCONFIRMED_SESSION'


def turnover_quality(day, expected_dates, vector, frozen_value=None, *, audited=None):
    """Compare evidenced scopes; never infer them from matching amounts."""
    if len(expected_dates) != 21 or expected_dates != sorted(set(expected_dates)) or expected_dates[-1] != day:
        raise ValueError('S03 requires the numerator and its preceding 20 trading dates')
    if [r['date'] for r in vector] != expected_dates:
        raise ValueError('turnover source vector differs from expected trading days')
    known = {axis: set() for axis in SCOPE_AXES}
    fully_proven = audited is not None
    for row in vector:
        iso_date(row['date'])
        if row['receipt_sha256'] is None and row.get('evidence_kind') == 'TRANSCRIPTION':
            pin(row['source_sha256'])
        else:
            pin(row['receipt_sha256'])
        if type(row['amount']) is not int or row['amount'] <= 0:
            raise ValueError('invalid turnover value')
        declared_scope = row['scope']
        if set(declared_scope) != set(SCOPE_AXES):
            raise ValueError('incomplete turnover scope')
        verified = audited.get(row['date']) if audited is not None else None
        if verified is None:
            fully_proven = False
            continue
        for axis in SCOPE_AXES:
            value = verified[axis]
            if value in (None, 'UNKNOWN'):
                fully_proven = False
            else:
                known[axis].add(value)
    conflict = sorted(axis for axis in SCOPE_AXES if len(known[axis]) > 1)
    return {'quality': 'MISMATCH' if conflict else 'MATCH' if fully_proven else 'UNVERIFIED',
            'conflict_axes': conflict, 'numerator': vector[-1], 'prior20': vector[:-1],
            'frozen_signal': frozen_value, 'frozen_multiple': '1.4'}


def _path(root, name):
    if not isinstance(name, str) or Path(name).is_absolute() or '..' in Path(name).parts:
        raise ValueError('unsafe private input path')
    value = private_path(root / name)
    if not value.is_relative_to(root):
        raise ValueError('private input escapes its evidence root')
    return value


def _sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _file(path, data):
    with path.open('xb') as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _immutable(folder, files):
    """Install a complete content-addressed directory, or check existing bytes."""
    folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder.parent, prefix='.staging-') as temp:
        stage = Path(temp) / 'object'
        stage.mkdir(mode=0o700)
        for name, value in files.items():
            _file(stage / name, value)
        _sync(stage)
        try:
            stage.rename(folder)
        except OSError:
            if not folder.is_dir() or folder.is_symlink() or {p.name for p in folder.iterdir()} != files.keys():
                raise
            if any((folder / name).read_bytes() != value for name, value in files.items()):
                raise ValueError('immutable evidence conflict')
        _sync(folder.parent)


def _ingest(root, store, entries, day, cutoff):
    checked = []
    for entry in entries:
        body = read_bytes(_path(root, entry['body'])) if entry.get('body') else None
        receipt = read_bytes(_path(root, entry['receipt'])) if entry.get('receipt') else None
        metadata = canonical(entry)
        key = digest(canonical([digest(metadata), digest(body) if body else None,
                                digest(receipt) if receipt else None]))
        paths = {'import.json': metadata}
        if body is not None:
            paths['response.body'] = body
        if receipt is not None:
            paths['receipt.json'] = receipt
        _immutable(store / 'evidence' / key, paths)
        if body is None:
            if receipt is not None or entry['acquisition'] != 'FAILED_REQUEST':
                raise ValueError('missing original response')
            from runtime_sources import route
            route(entry['dataset'], entry['format'], entry['url'])
            if as_utc(entry['recorded_at_utc']) > cutoff or not entry.get('error'):
                raise ValueError('unverified failed request')
            value = {**entry, 'evidence_status': 'NO_RESPONSE', 'rows': {}, 'research_admitted': False}
        else:
            try:
                value = acquisition(entry, body, receipt, day, cutoff)
            except (ValueError, KeyError, TypeError, UnicodeError) as exc:
                value = {'dataset': entry.get('dataset'), 'url': entry.get('url'),
                         'evidence_status': 'REJECTED', 'reason': str(exc), 'rows': {},
                         'research_admitted': False}
        checked.append({'evidence_key': key, **value})
    return checked


def _restrictions(store, cutoff):
    """Check archived attempts, including versions omitted by a later manifest."""
    flagged = set()
    for p in (store / 'evidence').glob('*/receipt.json'):
        receipt, raw, meta = p.read_bytes(), (p.parent / 'response.body').read_bytes(), (p.parent / 'import.json').read_bytes()
        if p.parent.name != digest(canonical([digest(meta), digest(raw), digest(receipt)])):
            raise ValueError('archived source changed')
        entry = unique_json(meta)
        if as_utc(entry['recorded_at_utc']) > cutoff:
            continue
        status = unique_json(receipt).get('status')
        if type(status) is int and (300 <= status < 400 or status in (401, 403, 429)):
            try:
                verified = acquisition(entry, raw, receipt, cutoff.astimezone(TZ).date().isoformat(), cutoff)
            except (ValueError, KeyError, TypeError):
                continue
            if verified['evidence_status'] == 'SOURCE_RESTRICTION_MANUAL_REVIEW':
                flagged.add(verified['url'])
    return flagged


def _manifest(directory):
    return {p.relative_to(directory).as_posix(): digest(p.read_bytes())
            for p in sorted(directory.rglob('*')) if p.is_file() and not p.name.startswith('.')
            and p.relative_to(directory).as_posix() != 'manifest.json'}


def _verified_release(store, key):
    folder = store / 'generations' / pin(key)
    manifest = pinned_bytes(folder / 'manifest.json', key)
    if unique_json(manifest) != _manifest(folder):
        raise ValueError('last complete generation changed')
    return folder


def _read_pointer(store):
    p = store / 'CURRENT'
    return pin(p.read_text().strip()) if p.exists() else None


def _context(plan, records, cal, scopes, restrictions, latest=None, reasons=()):
    return {'mode': MODE, 'study_id': STUDY_ID, 'formal_eligible': False, 'formal_samples': 0,
            'target_date': plan['date'], 'research_date': latest,
            'as_of_utc': plan['as_of_utc'], 'calendar_status': cal, 'reasons': list(reasons),
            'restricted_urls': sorted(restrictions),
            'sources': [{'dataset': r.get('dataset'), 'url': r.get('url'),
                         'last_data_date': max(r['rows'], default=None),
                         'received_at': r.get('recorded_at_utc'),
                         'status': ('SOURCE_RESTRICTION_MANUAL_REVIEW'
                                    if r.get('url') in restrictions else r['evidence_status'])}
                        for r in records],
            'crosscheck': crosscheck([r for r in records if r.get('url') not in restrictions], plan['date']),
            'turnover_quality': scopes}


def _render_ui(versions, context, dest):
    decisions = sorted(p.parent for p in versions.rglob('shadow.json'))
    outcomes = sorted(versions.rglob('outcomes.json'))
    if decisions:
        payload = dataset(decisions, outcomes)
        payload['runtime_context'] = context
        _file(dest, render(payload).encode())


def _switch(store, key):
    with TemporaryDirectory(dir=store, prefix='.pointer-') as temp:
        pending = Path(temp) / 'CURRENT'
        _file(pending, (key + '\n').encode())
        pending.replace(store / 'CURRENT')
    _sync(store)


def _plan(root, plan):
    if plan.get('schema_version') != 1 or plan['mode'] not in MODES:
        raise ValueError('unsupported private daily plan')
    cutoff, deadline = (as_utc(plan[k]) for k in ('as_of_utc', 'decision_cutoff_utc'))
    day = iso_date(plan['date'])
    if cutoff > datetime.now(timezone.utc) or deadline < market_close(day):
        raise ValueError('invalid research cutoff')
    cal = plan['calendar']
    if 'evidence_sha256' in cal:
        pinned_bytes(_path(root, cal['evidence']), cal['evidence_sha256'])
    for row in plan.get('turnover_vector', []):
        if row.get('evidence_kind') == 'TRANSCRIPTION':
            pinned_bytes(_path(root, row['source']), row['source_sha256'])
        if row.get('scope_evidence_sha256') is not None:
            pinned_bytes(_path(root, row['scope_evidence']), row['scope_evidence_sha256'])
    return cutoff


def _calendar_evidence(root, store, entry, day, cutoff):
    def load(path, sha):
        body = pinned_bytes(_path(root, path), sha)
        _immutable(store / 'local-evidence' / digest(body), {'original': body})
        return body

    if 'evidence_sha256' in entry:
        load(entry['evidence'], entry['evidence_sha256'])
    raw = load(entry['review'], entry['review_sha256']) if 'review' in entry else None
    if entry['status'] == 'MANUAL_SINGLE_SESSION':
        single = single_session_review(raw, load, day, cutoff) if raw is not None else None
        annual = annual_review(load(entry['annual_review'], entry['annual_review_sha256']), load,
                               cutoff) if 'annual_review' in entry else None
        if annual is not None and cutoff > annual['valid_through']:
            annual = None
        return single, annual, single
    if raw is not None and entry['status'] in {'CONFIRMED_SESSION', 'WEEKEND_OR_CLOSED', 'EMERGENCY_CLOSED'}:
        annual = annual_review(raw, load, cutoff)
        return annual, annual if cutoff <= annual['valid_through'] else None, annual['review']
    return None, None, None


def _scope_evidence(root, store, plan, records, annual, cutoff):
    vector = plan['turnover_vector']
    expected = plan['turnover_dates']
    days = verified_days(plan['date'], annual)
    if days is None or days != expected or days[-1] != plan['date']:
        return turnover_quality(plan['date'], expected, vector)
    admitted = {r.get('receipt_sha256'): r for r in records if r.get('receipt_sha256') and r['rows']}
    scopes = {}
    for row in vector:
        receipt_pin = row['receipt_sha256']
        proof_pin = row.get('scope_evidence_sha256')
        if receipt_pin not in admitted or proof_pin is None or not row.get('scope_evidence'):
            continue
        record = admitted[receipt_pin]
        source = store / 'evidence' / record['evidence_key']
        body = pinned_bytes(source / 'response.body', record['body_sha256'])
        pinned_bytes(source / 'receipt.json', receipt_pin)
        try:
            raw = pinned_bytes(_path(root, row['scope_evidence']), proof_pin)
            scope = audited_scope(row, raw, record, body, cutoff)
            _immutable(store / 'local-evidence' / digest(raw), {'original': raw})
            scopes[row['date']] = scope
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            # Unrelated local text, missing pins and unsupported notes are not evidence.
            continue
    return turnover_quality(plan['date'], expected, vector, audited=scopes)


def _seed(root, plan):
    option = plan.get('seed')
    if option is None:
        return None
    versions = _path(root, option['directory'])
    if not versions.is_dir() or any(p.is_symlink() for p in versions.rglob('*')):
        raise ValueError('invalid seed version directory')
    if digest(canonical(_manifest(versions))) != pin(option['manifest_sha256']):
        raise ValueError('approved seed versions changed')
    return versions


def run(root, plan_path, plan_sha, out, *, before_switch=None):
    root, out = private_path(root), private_path(out)
    if root == out or out.is_relative_to(root) or root.is_relative_to(out):
        raise ValueError('runtime store must be separate from evidence inputs')
    plan = unique_json(pinned_bytes(private_path(plan_path), plan_sha))
    cutoff = _plan(root, plan)
    day = plan['date']
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (out / '.lock').open('ab') as lock:
        flock(lock, LOCK_EX)
        current = _read_pointer(out)
        prior = _verified_release(out, current) if current else None
        records = _ingest(root, out, plan['imports'], day, cutoff)
        restrictions = _restrictions(out, cutoff)
        calendar_restricted = any('holidaySchedule/holidaySchedule?' in url and 'date=' + day[:4] + '0101' in url
                                  for url in restrictions)
        verified, annual, review = _calendar_evidence(root, out, plan['calendar'], day, cutoff)
        cal = calendar_gate(plan['calendar'], day, cutoff, calendar_restricted, verified=verified)
        scopes = (_scope_evidence(root, out, plan, records, None if calendar_restricted else annual, cutoff)
                  if 'turnover_vector' in plan else None)
        previous_versions = prior / 'versions' if prior else _seed(root, plan)
        latest = max((unique_json(p.read_bytes())['date']
                      for p in previous_versions.rglob('shadow.json')), default=None) if previous_versions else None
        if prior and unique_json((prior / 'result.json').read_bytes())['plan_sha256'] == plan_sha:
            return prior
        if current != plan.get('previous_release'):
            raise ValueError('prior daily generation changed; supply intended parent pin')
        reasons = []
        if plan['mode'] == 'ISOLATED_ONLY':
            reasons.append('NEW_DISTRIBUTIONS_NOT_ADMITTED')
        if cal not in {'CONFIRMED_SESSION', 'MANUAL_SINGLE_SESSION'}:
            reasons.append(cal)
        if cutoff < market_close(iso_date(day)):
            reasons.append('BEFORE_CLOSE')
        if any(r['evidence_status'] == 'REJECTED' for r in records):
            reasons.append('INVALID_IMPORTED_EVIDENCE')
        context = _context(plan, records, cal, scopes, restrictions, latest, reasons)
        context['calendar_evidence'] = review or {
            'date': day, 'claimed_status': plan['calendar']['status'],
            'evidence_sha256': plan['calendar'].get('evidence_sha256'),
            'qualification': 'LEGACY_REFERENCE_ONLY' if plan['calendar'].get('evidence_sha256') else 'NO_VERIFIED_REVIEW'}
        if reasons:
            return _diagnostic(out, context, plan_sha, previous_versions, records)
        return _rehearse(root, out, plan, plan_sha, previous_versions, records, context, scopes, before_switch)


def _diagnostic(out, context, plan_sha, previous_versions, records):
    context = {**context, 'status': 'BLOCKED', 'plan_sha256': plan_sha, 'official_admitted': False}
    files = {'result.json': canonical(context), 'sources.json': canonical(records)}
    if previous_versions:
        with TemporaryDirectory(dir=out) as temp:
            html = Path(temp) / 'SHADOW.html'
            _render_ui(previous_versions, context, html)
            if html.exists():
                files[html.name] = html.read_bytes()
    folder = out / 'diagnostics' / digest(canonical({n: digest(v) for n, v in files.items()}))
    _immutable(folder, files)
    return folder


def _rehearse(root, out, plan, plan_sha, previous_versions, records, context, scopes, before_switch):
    spec = plan['engine']
    with TemporaryDirectory(dir=out, prefix='.daily-') as temp:
        stage = Path(temp) / 'generation'
        stage.mkdir(mode=0o700)
        versions = stage / 'versions'
        if previous_versions:
            shutil.copytree(previous_versions, versions)
        args = (_path(root, spec['evidence_root']), _path(root, spec['manifest']), pin(spec['manifest_sha256']))
        try:
            decision_dir = observe(*args, plan['date'], plan['as_of_utc'],
                                   plan['decision_cutoff_utc'], versions, spec.get('previous_decision_sha256'))
        except (ValueError, KeyError, FileNotFoundError) as exc:
            reason = 'APPROVED_ENGINE:' + str(exc)
            return _diagnostic(out, {**context, 'reasons': [*context['reasons'], reason]}, plan_sha, previous_versions, records)
        decision = unique_json((decision_dir / 'shadow.json').read_bytes())
        warmup = unique_json((decision_dir / 'warmup.json').read_bytes())
        rows = warmup['sessions'][-21:]
        signal = next(s for s in decision['signals'] if s['key'] == 'high_turnover_fall')
        if scopes:
            verified = scopes['prior20'] + [scopes['numerator']]
            if [(v['date'], v['amount'], v['receipt_sha256']) for v in verified] != [
                    (r['date'], r['turnover'], r['sources']['turnover']) for r in rows]:
                raise ValueError('turnover scope vector does not bind the engine input')
            scopes['frozen_signal'] = signal['trigger']
        else:
            scopes = turnover_quality(plan['date'], [r['date'] for r in rows], [
                {'date': r['date'], 'amount': r['turnover'], 'receipt_sha256': r['sources']['turnover'],
                 'scope': dict.fromkeys(SCOPE_AXES, 'UNKNOWN')} for r in rows], signal['trigger'])
        decisions = sorted(versions.rglob('shadow.json'))
        days = {unique_json(p.read_bytes())['date'] for p in decisions}
        latest = max(days)
        for source in decisions:
            track(*args, source, digest(source.read_bytes()), latest, plan['as_of_utc'], versions)
        context = {**context, 'status': 'COMPLETE_PRIVATE_REHEARSAL', 'plan_sha256': plan_sha,
                   'official_admitted': False, 'research_date': latest, 'turnover_quality': scopes,
                   'observation_days': len(days)}
        _file(stage / 'result.json', canonical(context))
        _file(stage / 'sources.json', canonical(records))
        _render_ui(versions, context, stage / 'SHADOW.html')
        manifest = canonical(_manifest(stage))
        _file(stage / 'manifest.json', manifest)
        key = digest(manifest)
        target = out / 'generations' / key
        target.parent.mkdir(mode=0o700, exist_ok=True)
        if target.exists():
            _verified_release(out, key)
        else:
            for directory, _, files in os.walk(stage, topdown=False):
                for name in files:
                    with (Path(directory) / name).open('rb') as handle:
                        os.fsync(handle.fileno())
                _sync(directory)
            stage.rename(target)
            _sync(target.parent)
        if before_switch is not None:
            before_switch()
        _switch(out, key)
        return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('evidence', type=Path)
    parser.add_argument('plan', type=Path)
    parser.add_argument('plan_sha256')
    parser.add_argument('store', type=Path)
    args = parser.parse_args()
    print(run(args.evidence, args.plan, args.plan_sha256, args.store))


if __name__ == '__main__':
    main()
