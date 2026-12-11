"""Render the private, offline rebound map from a pinned Daily Runtime delivery."""
import argparse
import csv
from datetime import date
from hashlib import sha256
from io import BytesIO, StringIO
from itertools import groupby
import json
from math import isclose
from pathlib import Path
from decimal import Decimal
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ASSETS = Path(__file__).resolve().parent
sys.path.insert(0, str(ASSETS.parent))
from evidence_schema import unique_json
from lab import build_calendar, build_references
from extensions import (CHIPS, archived_chips, chip_metrics, coverage, extend, read_manifest_sources,
                        recovery_quotes, restricted_price)
from pit_guard import TZ, as_utc
from runtime_sources import acquisition
from series import frozen
from shadow import _history, _nested_reader
from shadow_sources import pin, private_path
from study import HORIZONS, describe, evaluate, excursion
from shadow_ui.render import _decision

FIELDS = ('date', 'open', 'high', 'low', 'close', 'turnover', 'ma20', 'ma60', 'ma120',
          'drawdown20', 'day_return', 'margin_100m', 'foreign_futures_net_short', 'segment')


def digest(data):
    return sha256(data).hexdigest()


def archive(data):
    return ZipFile(BytesIO(data))


def csv_rows(raw):
    return list(csv.DictReader(StringIO(raw.decode('utf-8-sig'))))


def pinned_member(read, member, expected):
    raw = read(member)
    if digest(raw) != pin(expected):
        raise ValueError('archive member digest mismatch: ' + member)
    return raw


def rows_from_csv(raw):
    integer = {'segment', 'turnover', 'foreign_futures_net_short'}
    return [{k: v if k == 'date' else None if v == '' else int(v) if k in integer else float(v)
             for k, v in row.items()} for row in csv_rows(raw)]


def verify_table(archived, computed):
    """Compare every saved comparison cell against the unchanged research evaluator."""
    if len(archived) != len(computed):
        raise ValueError('comparison row count differs from the archive')
    for source, result in zip(archived, computed, strict=True):
        if source.keys() != result.keys():
            raise ValueError('comparison fields differ from the archive')
        for key, value in result.items():
            cell = source[key]
            equal = isclose(float(cell), value, rel_tol=2e-12, abs_tol=2e-12) if isinstance(value, float) else (
                cell == ('' if value is None else str(value)))
            if not equal:
                raise ValueError(f"comparison mismatch {source['signal']}/{source['horizon']}/{key}")


def episodes(rows, threshold=-.07):
    """Mark consecutive sessions below the threshold using only current/prior prices."""
    result = []
    for index, row in enumerate(rows):
        dd = row['drawdown20']
        if dd is None or dd > threshold:
            continue
        if result and result[-1]['end'] == index - 1 and row['segment'] == rows[index - 1]['segment']:
            result[-1]['end'] = index
        else:
            result.append({'start': index, 'end': index})
    for episode in result:
        end = episode['end']
        episode['status'] = ('未結束' if end == len(rows) - 1 else
                             '資料中斷' if rows[end + 1]['segment'] != rows[end]['segment']
                             or rows[end + 1]['drawdown20'] is None else '已結束')
    return result


def build_history(inputs, rules, summary, archived):
    comparison = evaluate(inputs, rules, summary['freeze']['basis_as_of'])['comparison']
    verify_table(archived, comparison)
    keys = list(rules['LABELS'])
    rows = []
    for _, group in groupby(inputs, key=lambda r: r['segment']):
        ind = rules['indicators'](list(group))
        for i, row in enumerate(ind):
            if row['date'] < summary['study_from']:
                continue
            states = rules['signals'](ind, i)
            if i < 4:
                states['down4'] = None
            ends = []
            for h in HORIZONS:
                value = excursion(ind, i, h)
                ends.append({'state': 'MATURED', 'date': ind[i+h]['date'], 'values': value} if value else
                            {'state': 'MISSING' if ind[-1]['date'] < inputs[-1]['date'] else 'PENDING'})
            rows.append({**{k: row[k] for k in FIELDS}, 'states': [states[k] for k in keys], 'ends': ends})

    if ([rows[0]['date'], rows[-1]['date'], len(rows)] !=
            [summary['study_from'], summary['through'], summary['audit_study']['SESSION_TWO_OFFICIAL_REPORTS']] or
            len(inputs) != summary['official_market_rows_including_warmup'] or summary['pit_qualified_days'] != 0):
        raise ValueError('study dates, count or eligibility differs from the archive')
    for cell in comparison:
        signal = keys.index(cell['signal'])
        h = HORIZONS.index(cell['horizon'])
        dates = [i for i, row in enumerate(rows) if row['states'][signal] is True]
        values = [rows[i]['ends'][h]['values'] for i in dates if rows[i]['ends'][h]['state'] == 'MATURED']
        baseline = describe([row['ends'][h]['values'] for row in rows if row['states'][signal] is not None
                             and row['ends'][h]['state'] == 'MATURED'])
        desc = describe(values)
        if len(dates) != cell['triggers'] or any(
            not (desc[k] == cell[k] or (desc[k] is not None and cell[k] is not None and
                                       isclose(desc[k], cell[k], abs_tol=2e-12))) for k in desc
        ):
            raise ValueError('events do not reproduce archived performance')
        cell.update(dates=dates, eligible_baseline=baseline,
                    eligible_delta_pp=desc['mean_pct']-baseline['mean_pct'] if values else None)
    return {'rows': rows, 'episodes': episodes(rows), 'labels': rules['LABELS'],
            'horizons': HORIZONS, 'comparison': comparison, 'summary': summary}


def observations(live, rules, tmp):
    versions = []
    read = _nested_reader(live)
    members = live.namelist()
    for member in members:
        if '/decisions/' not in member or not member.endswith('/shadow.json'):
            continue
        prefix = member.removesuffix('/shadow.json')
        folder = tmp / str(len(versions))
        folder.mkdir()
        checks = pinned_member(read, prefix + '/SHA256SUMS', prefix.rsplit('/', 1)[1])
        pins = dict((name, sha) for sha, name in (line.split('  ', 1) for line in checks.decode().splitlines()))
        for name in ('shadow.json', 'warmup.json', 'calendar.json'):
            (folder / name).write_bytes(pinned_member(read, prefix + '/' + name, pins[name]))
        version = _decision(folder)
        warm = version['warmup_rows']
        current = rules['indicators'](warm)[-1]
        quote = {k: current.get(k) for k in FIELDS if k != 'segment'}
        chips = {k: next(({'date': r['date'], 'value': r[k]} for r in reversed(warm) if r[k] is not None), None)
                 for k in ('margin_100m', 'foreign_futures_net_short')}
        versions.append({k: version[k] for k in ('date', 'as_of_utc', 'decision_cutoff_utc', 'late_revision',
                         'sha256', 'previous_decision_sha256', 'counts', 'signals', 'latest_receipt_utc',
                         'warmup_coverage')} | {'quote': quote, 'chips': chips})
    parents = {v['sha256']: v for v in versions}
    for v in versions:
        parent = v['previous_decision_sha256']
        if parent is not None and (parent not in parents or parents[parent]['date'] != v['date'] or
                                   as_utc(parents[parent]['as_of_utc']) >= as_utc(v['as_of_utc'])):
            raise ValueError('missing or invalid decision parent')
    return sorted(versions, key=lambda v: (v['date'], as_utc(v['as_of_utc'])))


def market_data(rec, cutoff):
    entries = []
    for dataset, tag in [('11672', 'csv11672'), ('11555', 'csv11555')]:
        body, receipt = [rec('raw/' + tag + ext) for ext in ('.body', '.json')]
        saved = unique_json(receipt)
        entry = {'dataset': dataset, 'format': 'CSV', 'url': saved['url'], 'acquisition': 'HTTP',
                 'recorded_at_utc': saved['completed_at_utc'], 'body_sha256': digest(body),
                 'receipt_sha256': digest(receipt)}
        parsed = acquisition(entry, body, receipt, cutoff.astimezone(TZ).date().isoformat(), cutoff)
        entries.append(parsed)
    turnover, cross = entries
    latest = max(turnover['rows'])
    row = turnover['rows'][latest]
    cross_row = cross['rows'].get(latest)
    if cross_row is None or Decimal(cross_row['close']) != Decimal(row['close']):
        raise ValueError('saved market reports disagree')
    prior = float(row['close']) - float(row['change'])
    return row | {'date': latest, 'day_return': float(row['change']) / prior if prior > 0 else None,
                  'received': [e['recorded_at_utc'] for e in entries]}


def source_archives(raw):
    with archive(raw) as package:
        member = 'original/REBOUND-PR13-DAILY-RUNTIME-R1.1-20261205.zip'
        if 'data-audit.json' not in package.namelist():
            return raw, None, None
        prior = unique_json(_nested_reader(package)('data-audit.json'))
        if package.namelist().count(member) != 1 or package.getinfo(member).file_size > 16_000_000:
            raise ValueError('invalid nested approved runtime archive')
        runtime = package.read(member)
        if digest(runtime) != pin(prior['sources']['runtime_sha256']):
            raise ValueError('embedded Daily Runtime differs from Product R1 audit')
        html = _nested_reader(package)('REBOUND-MAP-PRODUCT-R1.html')
        marker = b'id="product-data">'
        if html.count(marker) != 1:
            raise ValueError('R1 payload is ambiguous')
        previous = unique_json(html.split(marker, 1)[1].split(b'</script>', 1)[0])
        return runtime, prior, previous


def dataset(package, sha, *, r2=None, r2_sha=None):
    raw = private_path(package).read_bytes()
    if digest(raw) != pin(sha):
        raise ValueError('product source package SHA256 mismatch')
    input_sha = sha
    raw, prior, previous = source_archives(raw)
    sha = digest(raw)
    with (archive(raw) as bundle, TemporaryDirectory(prefix='rebound-product-') as temp):
        runtime = _nested_reader(bundle)
        runtime_context = unique_json(runtime('verification/isolated.json'))
        isolated = unique_json(runtime('verification/isolated-study.json'))
        if (runtime_context['mode'] != 'SHADOW_OBSERVATION_ONLY' or runtime_context['status'] != 'BLOCKED'
                or runtime_context['formal_samples'] != 0 or isolated['is_decision'] is not False
                or isolated['formal_samples'] != 0):
            raise ValueError('unexpected observation qualification')
        verification = runtime('verification/isolated.html').decode()
        with archive(runtime('original/REBOUND-PR13-OFFICIAL-SOURCE-RECOVERY-20261203.zip')) as recovery:
            rec = _nested_reader(recovery)
            cutoff = as_utc(runtime_context['as_of_utc'])
            market = market_data(rec, cutoff)
            recovery_prices = recovery_quotes(rec, cutoff)
            with archive(rec('originals/REBOUND-PR13-POSTCLOSE-20261130.zip')) as post:
                post_read = _nested_reader(post)
                post_manifest = unique_json(post_read('runtime-manifest.json'))
                blocked_price_receipts = {kind: restricted_price(
                    post_read, 'post30-' + kind, kind, isolated['target_date']) for kind in ('ohlc', 'turnover')}
                txf_component = unique_json(post_read('audit/txf-component.json'))
                margin_equation = unique_json(rec('margin-equation.json'))
                if (txf_component['status'] != 'COMPONENT_ONLY' or margin_equation['selection'] != 'QUARANTINED'
                        or margin_equation['row_date'] != isolated['target_date']):
                    raise ValueError('isolated component status changed')
                isolated_sources = read_manifest_sources(post_read, [
                    item for item in post_manifest['sources'] if item['member'].startswith('raw/post30-')
                ], cutoff, 'evidence/')
                with archive(post_read('originals/REBOUND-PR13-NEXT-SESSION-PRECLOSE-20261129.zip')) as pre:
                    live_bytes = _nested_reader(pre)('REBOUND-PR13-SHADOW-LIVE-E2E-20261129.zip')
            with archive(live_bytes) as live:
                read = _nested_reader(live)
                manifest = unique_json(read('live-manifest.json'))
                live_sources = read_manifest_sources(read, manifest['sources'], cutoff, 'evidence/')
                historical = pinned_member(read, 'evidence/base/history.zip', manifest['history_sha256'])
                original = pinned_member(read, 'evidence/base/frozen.zip', manifest['frozen_sha256'])
                temp = Path(temp)
                frozen_file = temp / 'frozen.zip'
                frozen_file.write_bytes(original)
                rules, frozen_manifest = frozen(frozen_file, manifest['frozen_sha256'])
                decisions = observations(live, rules, temp)
                last = [v for v in decisions if v['date'] == runtime_context['research_date']]
                if not last:
                    raise ValueError('latest complete research day missing from archive')
                archive_rows, _ = _history(historical, as_utc(last[-1]['as_of_utc']))
                with archive(historical) as hist:
                    get = _nested_reader(hist)
                    inputs = rows_from_csv(get('results/input_series.csv'))
                    summary = unique_json(get('results/summary.json'))
                    if frozen_manifest != summary['freeze'] or len(archive_rows) != len(inputs) or any(
                        any(row[k] != archive_rows[date.fromisoformat(row['date'])][k]
                            for k in ('open', 'high', 'low', 'close', 'turnover')) for row in inputs
                    ):
                        raise ValueError('history does not match frozen manifest or official price evidence')
                    history = build_history(inputs, rules, summary, csv_rows(get('results/comparison.csv')))
                    missing_margin = archived_chips(get, set(hist.namelist()), inputs,
                        summary['margin_excluded_by_review'], cutoff, unique_json(get('results/source_exclusions.json')))
                extensions = extend(inputs, live_sources + isolated_sources, recovery_prices, isolated,
                                    decisions, -int(txf_component['today']['多空未平倉口數淨額']))
                chip_segment = inputs[-1]['segment']
                for row in extensions:
                    row['chip_segment'] = chip_segment
                    if row['calendar'] == 'UNCONFIRMED':
                        chip_segment += 1
                sequence = inputs + extensions
                chips = {row['date']: {k: row[k] for k in CHIPS} | chip_metrics(sequence, i) |
                         {'margin_status': missing_margin.get(row['date'], row.get('margin_status',
                            'AVAILABLE' if row[CHIPS[0]] is not None else 'MISSING_SOURCE'))}
                         for i, row in enumerate(sequence) if row['date'] >= summary['study_from']}
    if prior is not None:
        dates = {k: [r['date'] for r in history['rows'] if r['states'][i] is True]
                 for i, k in enumerate(history['labels'])}
        if (dates != prior['trigger_dates'] or len(history['rows']) != prior['sessions'] or
                len(history['comparison']) != prior['cells']):
            raise ValueError('historical product contents differ from the R1 audit')
        immutable = history | {'observations': last, 'isolated': isolated}
        for key in ('rows', 'episodes', 'comparison', 'observations', 'isolated'):
            if json.loads(json.dumps(immutable[key], allow_nan=False)) != previous[key]:
                raise ValueError('approved Product R1 data changed: ' + key)
    histories = history['rows']
    extension_audit = {'research': coverage(histories, CHIPS),
                       'extension': coverage(extensions, (*CHIPS, 'close', 'open', 'turnover')),
                       'sessions': [{k: r.get(k) for k in ('date', 'price_status', 'observation', 'calendar',
                           'price_receipts', 'chip_receipts', 'margin_status')} for r in extensions],
                       'margin_isolation': margin_equation,
                       'blocked_price_receipts': blocked_price_receipts}
    history.update(extensions=extensions, chips=chips, extension_audit=extension_audit)
    history['lab'] = {'references': build_references(inputs, extensions, rules, summary['study_from']),
                      'calendar': build_calendar(live_sources, [*histories, *extensions], cutoff)}
    if r2 is not None:
        old_raw = private_path(r2).read_bytes()
        if digest(old_raw) != pin(r2_sha):
            raise ValueError('Product R2 baseline SHA256 mismatch')
        with archive(old_raw) as old:
            read_r2 = _nested_reader(old)
            old_audit = unique_json(read_r2('data-audit.json'))
            if old_audit['sources']['product_input_sha256'] != input_sha:
                raise ValueError('R1 source differs from the R2 baseline')
            marker = b'id="product-data">'
            html = read_r2('REBOUND-MAP-PRODUCT-R2.html')
            if html.count(marker) != 1:
                raise ValueError('R2 payload is ambiguous')
            baseline = unique_json(html.split(marker, 1)[1].split(b'</script>', 1)[0])
        legacy = history | {'market': market, 'isolated': isolated, 'observations': last,
                            'runtime': runtime_context, 'verification_html': verification}
        for key in ('rows', 'episodes', 'comparison', 'extensions', 'chips', 'extension_audit',
                    'observations', 'isolated', 'market', 'runtime', 'verification_html'):
            if json.loads(json.dumps(legacy[key], allow_nan=False)) != baseline[key]:
                raise ValueError('Product R2 baseline changed: ' + key)
        history['lab']['r2_sha256'] = r2_sha
    return history | {'market': market, 'isolated': isolated, 'observations': last,
                      'runtime': runtime_context, 'verification_html': verification,
                      'source': {'product_input_sha256': input_sha, 'runtime_sha256': sha, 'history_sha256': digest(historical),
                                 'frozen_sha256': digest(original)}}


def render(payload):
    escaped = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False).replace('<', '\\u003c')
    return ((ASSETS / 'template.html').read_text().replace('/*STYLES*/', (ASSETS / 'style.css').read_text())
            .replace('/*APP*/', '\n'.join((ASSETS / name).read_text() for name in ('app.js', 'simulation.cjs', 'lab.js', 'daily_view.js')))
            .replace('/*DATA*/', escaped))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('package', type=Path)
    cli.add_argument('sha256')
    cli.add_argument('output', type=Path)
    cli.add_argument('--audit', type=Path)
    cli.add_argument('--r2', required=True, type=Path)
    cli.add_argument('--r2-sha256', required=True)
    args = cli.parse_args()
    data = dataset(args.package, args.sha256, r2=args.r2, r2_sha=args.r2_sha256)
    with private_path(args.output).open('x', encoding='utf-8') as output:
        output.write(render(data))
    if args.audit:
        audit = {'dates': [data['summary'][k] for k in ('study_from', 'through')], 'sessions': len(data['rows']),
                 'cells': len(data['comparison']), 'sources': data['source'], 'extension': data['extension_audit'],
                 'lab': {'r2_sha256': data['lab']['r2_sha256'], 'references': len(data['lab']['references']),
                         'calendar': data['lab']['calendar']},
                 'trigger_dates': {k: [r['date'] for r in data['rows'] if r['states'][i] is True]
                                   for i, k in enumerate(data['labels'])}}
        with private_path(args.audit).open('x', encoding='utf-8') as file:
            json.dump(audit, file, ensure_ascii=False, indent=2)


if __name__ == '__main__':
    main()
