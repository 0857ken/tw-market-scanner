"""Plan a bounded manual check for same-session margin evidence. No network I/O."""
import argparse
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from evidence_schema import iso_date
from forward_review import canonical
from pit_guard import TZ, as_utc
from shadow import MODE, STUDY_ID, _load, calendar, next_session
from shadow_sources import market_close

MAX_CHECKS = 3
TIMEOUT_SECONDS = 12


def retry_plan(session, as_of_utc, sources):
    day = iso_date(session)
    now = as_utc(as_of_utc)
    if not market_close(day) <= now <= datetime.now(timezone.utc):
        raise ValueError('retry plan time is outside the observed interval')
    sources = [item for item in sources if item.finished <= now]
    cal = calendar(sources, day, day + timedelta(days=15))
    if cal.get(day, {}).get('state') != 'SESSION':
        raise ValueError('verified trading session required for retry plan')
    following = next_session(cal, day)
    opened = datetime.combine(following, time(9), tzinfo=TZ)
    attempts = sorted((item for item in sources if item.kind == 'margin' and item.scope == session),
                      key=lambda item: item.finished)
    available = any(item.status == 'AVAILABLE' for item in attempts)
    remaining = []
    restricted = any(item.status == 'HTTP_307' for item in attempts)
    window_expired = now >= opened
    if restricted:
        status = 'SOURCE_RESTRICTION_MANUAL_REVIEW'
    elif window_expired:
        status = 'WINDOW_EXPIRED'
    elif available:
        status = 'AVAILABLE'
    elif len(attempts) >= MAX_CHECKS:
        status = 'ATTEMPT_LIMIT'
    else:
        slots = ((day, time(19, 30)), (day, time(21)), (following, time(8, 30)))
        remaining = [when.isoformat() for d, t in slots
                     if now < (when := datetime.combine(d, t, tzinfo=TZ)) < opened]
        remaining = remaining[:MAX_CHECKS - len(attempts)]
        status = 'MANUAL_CHECKS_PROPOSED' if remaining else 'NO_REMAINING_SLOT'
    return {'mode': MODE, 'study_id': STUDY_ID, 'session': session, 'status': status,
            'as_of_utc': now.isoformat(), 'next_open_taipei': opened.isoformat(),
            'timeout_seconds': TIMEOUT_SECONDS, 'maximum_total_checks': MAX_CHECKS,
            'recorded_attempts': [item.provenance() for item in attempts], 'proposed_taipei': remaining,
            'window_expired': window_expired,
            'network_requests_made': 0, 'schedule_enabled': False, 'formal_eligible': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('evidence_root', type=Path)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('manifest_sha256')
    parser.add_argument('--session', required=True)
    parser.add_argument('--as-of-utc', required=True)
    args = parser.parse_args()
    _, _, sources, _ = _load(args.evidence_root, args.manifest, args.manifest_sha256, as_utc(args.as_of_utc))
    print(canonical(retry_plan(args.session, args.as_of_utc, sources)).decode(), end='')


if __name__ == '__main__':
    main()
