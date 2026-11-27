"""Track close-to-close outcomes for a pinned private SHADOW decision."""
import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from evidence_schema import iso_date, unique_json
from forward_review import canonical
from pit_guard import TZ, as_utc
from shadow import MODE, STUDY_ID, _load, calendar, days, market_versions, write_version
from shadow_sources import digest, pin, pinned_bytes, private_path
from study import HORIZONS


def outcomes(snapshot, sources, as_of, as_of_utc):
    decision = unique_json(snapshot)
    if (not isinstance(decision, dict) or decision.get('mode') != MODE or
            decision.get('study_id') != STUDY_ID or decision.get('formal_eligible') is not False or
            decision.get('pit_count') != 0 or decision.get('formal_sample_count') != 0):
        raise ValueError('only a private SHADOW snapshot can be tracked')
    first, last = iso_date(decision['date']), iso_date(as_of)
    cutoff = as_utc(as_of_utc)
    if (not first <= last <= cutoff.astimezone(TZ).date() or cutoff > datetime.now(timezone.utc) or
            cutoff < as_utc(decision['as_of_utc'])):
        raise ValueError('outcome cutoff precedes decision or uses a future date')
    baseline = Decimal(str(decision['close']))
    if not baseline.is_finite() or baseline <= 0:
        raise ValueError('invalid decision close')
    sources = [entry for entry in sources if entry.finished <= cutoff]
    cal = calendar(sources, first, last)
    if cal.get(first, {}).get('state') != 'SESSION':
        raise ValueError('outcome calendar does not confirm decision trading session')
    versions = market_versions(sources)
    sessions, calendar_gap = [], False
    for day in days(first + timedelta(days=1), last):
        if day not in cal:
            calendar_gap = True
            break
        if cal[day]['state'] == 'SESSION':
            sessions.append(day)

    result = []
    for h in HORIZONS:
        day = sessions[h - 1] if len(sessions) >= h else None
        status = 'BLOCKED_CALENDAR' if calendar_gap else 'PENDING'
        value, evidence = None, {}
        if day is not None:
            price, turnover = (versions.get((kind, day)) for kind in ('ohlc', 'turnover'))
            status = 'BLOCKED_CLOSE'
            evidence = {'calendar_receipt_sha256': cal[day]['receipt_sha256']}
            if price is not None and turnover is not None:
                o, t = price.rows[day]['close'], turnover.rows[day]['close']
                evidence.update({'ohlc': price.provenance(), 'turnover': turnover.provenance()})
                if o == t and o > 0:
                    status = 'MATURED_SHADOW_ONLY'
                    value = str(100 * (o / baseline - 1))
        result.append({'h': h, 'status': status, 'percent': value,
                       'exit_session': day.isoformat() if day else None, 'evidence': evidence})
    ledger = {d.isoformat(): cal[d] for d in days(first, last) if d in cal}
    return {'schema_version': 1, 'mode': MODE, 'study_id': STUDY_ID, 'formal_eligible': False,
            'pit_count': 0, 'formal_sample_count': 0, 'decision_sha256': digest(snapshot),
            'decision_date': decision['date'], 'as_of_date': as_of, 'as_of_utc': cutoff.isoformat(),
            'calendar': ledger, 'calendar_sha256': digest(canonical(ledger)), 'outcomes': result}


def track(root, manifest, manifest_pin, decision_path, decision_pin, as_of, cutoff, out):
    private_path(out)
    snapshot = pinned_bytes(private_path(decision_path), decision_pin)
    _, _, sources, late = _load(root, manifest, manifest_pin, as_utc(cutoff))
    record = outcomes(snapshot, sources, as_of, cutoff)
    record['evidence_manifest_sha256'] = pin(manifest_pin)
    record['unavailable_at_cutoff'] = late
    return write_version(out, 'outcomes', record['decision_date'], {'outcomes.json': canonical(record)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('evidence_root', type=Path)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('manifest_sha256')
    parser.add_argument('shadow_json', type=Path)
    parser.add_argument('shadow_sha256')
    parser.add_argument('--as-of', required=True)
    parser.add_argument('--as-of-utc', required=True)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    print(track(args.evidence_root, args.manifest, args.manifest_sha256, args.shadow_json,
                args.shadow_sha256, args.as_of, args.as_of_utc, args.out))


if __name__ == '__main__':
    main()
