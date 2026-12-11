"""Manual offline R4-B initialization and append-only product release."""
import argparse
from contextlib import contextmanager
from fcntl import LOCK_EX, flock
from pathlib import Path
import re
import subprocess

import render
from daily_sources import Capture, events, market_rows, night
from daily_runtime import (_file, _immutable, _read_pointer, _switch, _verified_release, run)
from evidence_schema import unique_json
from forward_review import canonical
from lab import reference
from extensions import chip_metrics, coverage
from shadow_sources import pin, private_path
from pit_guard import as_utc

INVENTORY = ('R1', 'R2', 'R3', 'RUNTIME', 'RECOVERY')
MODE = 'SHADOW_OBSERVATION_ONLY'
MAX_PAGE = 8_000_000


def jsonfile(path):
    return unique_json(path.read_bytes())


def sealed(path, expected):
    raw = path.read_bytes()
    if render.digest(raw) != pin(expected):
        raise ValueError('digest mismatch: ' + path.name)
    return raw


def write_object(root, group, value):
    raw = canonical(value)
    sha = render.digest(raw)
    _immutable(root / group / sha, {'data.json':raw})
    return sha


def read_object(root, group, sha):
    return unique_json(sealed(root / group / pin(sha) / 'data.json', sha))


def inventory(root):
    result={}
    for line in (root/'input-sha256.txt').read_text().splitlines():
        checksum, name=line.split('  ',1)
        filename=Path(name)
        if filename.parent != Path('in'):
            raise ValueError('unexpected historical input location')
        kind=next((k for k in ('R1','R2','R3') if 'PRODUCT-'+k+'-' in name),None)
        if kind is None:
            kind='RUNTIME' if 'DAILY-RUNTIME' in name else 'RECOVERY' if 'SOURCE-RECOVERY' in name else None
        if kind is None or kind in result:
            raise ValueError('unexpected historical input name')
        result[kind]=(root/filename,pin(checksum))
    if set(result)!=set(INVENTORY):
        raise ValueError('five historical archives required')
    return result


def unpack_verified(package, sha, destination):
    raw = sealed(package,sha)
    with render.archive(raw) as z:
        mem=z.namelist()
        manifest={}
        sums=z.read('SHA256SUMS')
        for line in sums.decode().splitlines():
            checksum,name=line.split('  ',1)
            if name in manifest:
                raise ValueError('duplicate package member')
            manifest[name]=pin(checksum)
        if set(mem)!=set(manifest)|{'SHA256SUMS'} or len(mem)!=len(set(mem)):
            raise ValueError('package inventory mismatch')
        for name,expected in manifest.items():
            file=Path(name)
            if file.is_absolute() or '..' in file.parts or (z.getinfo(name).external_attr >> 16)&0o170000==0o120000:
                raise ValueError('unsafe package member')
            value=z.read(name)
            if render.digest(value)!=expected:
                raise ValueError('changed package member')
            dest=destination/file
            dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            if dest.exists() or dest.is_symlink():
                sealed(dest,expected)
            else:
                _file(dest,value)
        path=destination/'SHA256SUMS'
        if path.exists() or path.is_symlink():
            sealed(path,render.digest(sums))
        else:
            _file(path,sums)
    return manifest


@contextmanager
def store_lock(store):
    store.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (store/'.product-lock').open('ab') as lock:
        flock(lock,LOCK_EX)
        yield


def separate(store, evidence):
    if store==evidence or store.is_relative_to(evidence) or evidence.is_relative_to(store):
        raise ValueError('product store must be separate from capture evidence')


def initialize(store, package, package_sha, directory):
    store,package,directory=(private_path(p) for p in (store,package,directory))
    separate(store,directory)
    if package.is_relative_to(store):
        raise ValueError('original capture must be outside the store')
    with store_lock(store):
        manifest=unpack_verified(package,package_sha,directory)
        archives=inventory(directory)
        for path,sha in archives.values():
            sealed(path,sha)
        r1,r2,r3=(archives[k] for k in ('R1','R2','R3'))
        payload=render.dataset(*r1,r2=r2[0],r2_sha=r2[1])
        with render.archive(sealed(*r3)) as old:
            old_html=old.read('REBOUND-MAP-PRODUCT-R3.html')
        marker=b'id="product-data">'
        if old_html.count(marker)!=1:
            raise ValueError('invalid R3 payload')
        prior=unique_json(old_html.split(marker,1)[1].split(b'</script>',1)[0])
        if canonical(payload)!=canonical(prior):
            raise ValueError('accepted R3 data changed')
        seedpath=unique_json((directory/'simulation-only.json').read_bytes())['seed_path']
        seed=unique_json(sealed(directory/seedpath,manifest[seedpath]))
        if seed['as_of_date']!=payload['runtime']['research_date'] or seed['formal_samples']!=0:
            raise ValueError('incorrect research seed')
        archives_sha={k:sha for k,(_,sha) in archives.items()}
        for kind,(path,sha) in archives.items():
            _immutable(store/'originals'/sha,{'source.zip':sealed(path,sha)})
        _immutable(store/'originals'/package_sha,{'source.zip':sealed(package,package_sha)})
        base=write_object(store,'baseline-data',payload)
        warm=write_object(store,'seeds',seed)
        research=write_object(store,'research',{'schema':1,'mode':MODE,'research_date':seed['as_of_date'],
                    'baseline':base,'frozen_sha256':seed['frozen_sha256'],'seed':warm,'formal_samples':0,
                    'research_rows':len(payload['rows']),'cells':len(payload['comparison']),
                    'observation_pins':[x['sha256'] for x in payload['observations']]})
        return write_object(store,'baselines',{'schema':1,'mode':MODE,'capture_sha256':package_sha,
            'capture_manifest_sha256':render.digest((directory/'SHA256SUMS').read_bytes()),
            'archives':archives_sha,'baseline_data':base,'research_manifest':research,'seed':warm})


def compute_candidate(seed, records):
    seedrows=seed['sessions']
    seq=list(seedrows)
    k=seed['kd']['as_of']['k']
    d=seed['kd']['as_of']['d']
    simulations=[]
    for i, record in enumerate(records):
        ref=reference(seq[-1],seq,seq,seq)
        recent=seq[-8:]
        ref['kd']=[k,d,max(v['high'] for v in recent),min(v['low'] for v in recent)]
        numeric={field:record[field] for field in ('open','high','low','close','turnover')}|{
            'margin':record['margin_100m'],'txf':record['foreign_futures_net_short'],'cash':None}
        code="""const fs=require('node:fs'),lab=require(process.argv[1]);const [ref,row]=JSON.parse(fs.readFileSync(0));
        const calc=x=>{const result=lab.simulate(ref,x);return {result,levels:lab.levels(ref,result)};};
        console.log(JSON.stringify({complete:calc(row),close_only:calc({close:row.close})}));"""
        proc=subprocess.run(['node','-e',code,str(render.ASSETS/'simulation.cjs')],
                       input=canonical([ref,numeric]),capture_output=True,check=True,timeout=5)
        modes=unique_json(proc.stdout)
        result=modes['complete']['result']
        k,d=result['kd']
        seq.append(record)
        entry={'date':record['date'],'reference_date':seq[-2]['date'],'reference':ref,'modes':modes,
               'candidate_kd_count':seed['kd']['replayed_sessions']+i+1,
               'window':coverage(seq[-120:],('open','turnover','margin_100m','foreign_futures_net_short','foreign_net_100m')),
               'counts':{label:sum(v is value for v in result['states'].values())
                         for label,value in [('TRUE',True),('FALSE',False),('UNKNOWN',None)]},
               'turnover_quality':'UNVERIFIED','research_admitted':False,
               'turnover_window':[{'date':r['date'],'amount':r['turnover'],
                   'source':r.get('sources',{}).get('turnover')} for r in seq[-21:]]}
        simulations.append(entry)
    return simulations


def assemble(payload, seed, rows, calculation, event, night_data, diagnostic, metadata):
    p={**payload,'extensions':[r for r in payload['extensions'] if r['date'] <= seed['as_of_date']],
       'chips':dict(payload['chips']), 'lab':dict(payload['lab'])}
    p['lab']['references']={k:v for k,v in p['lab']['references'].items() if k <= seed['as_of_date']}
    calendar=p['lab']['calendar']
    p['lab']['calendar']={**calendar,'as_of':event['as_of'],
        'entries':[r for r in calendar['entries'] if r['source_date']<event['as_of'][:10]]+event['entries'],
        'availability':[{**item,'status':
            'AVAILABLE' if any(e['category']==item['category'] and e['evidence']=='OFFICIAL_ORIGINAL'
                               for e in event['entries']) else item['status']}
            for item in calendar['availability']]}
    seq=list(seed['sessions'])
    for row,trial in zip(rows,calculation,strict=True):
        result=trial['modes']['complete']['result']
        isolated=row['date']==p['isolated']['target_date']
        candidate={**row,'segment':0,'chip_segment':0,'observation':'ISOLATED' if isolated else 'MARKET_ONLY',
             'price_status':'CANDIDATE_OHLC' if row['turnover'] is not None else 'CANDIDATE_PRICE_ONLY',
             'drawdown20':result['dd'],'day_return':result['change'],
             'margin_status':'QUARANTINED_ACCOUNTING_MISMATCH' if row['margin_quote'] and
                 row['margin_quote']['margin_identity_delta_thousand'] else 'AVAILABLE' if row['margin_100m'] is not None else 'MISSING_SOURCE',
             **{'ma'+k:v for k,v in result['ma'].items()}}
        p['extensions'].append(candidate)
        seq.append({**candidate})
        # The seed rows need a segment label only for descriptive chip windows.
        chipseq=[{**r,'segment':0} for r in seq]
        p['chips'][row['date']]={**{k:row[k] for k in ('margin_100m','foreign_futures_net_short','foreign_net_100m')},
            **chip_metrics(chipseq,len(chipseq)-1),'margin_status':candidate['margin_status']}
        p['lab']['references'][row['date']]=ref=reference(row,seq,seq,seq)
        k,d=result['kd']
        ref['kd']=[k,d,max(r['high'] for r in seq[-8:]),min(r['low'] for r in seq[-8:])]
    newest=rows[-1]
    p['market']={'date':newest['date'],'close':newest['close'],'amount':newest['turnover'],
         'day_return':calculation[-1]['modes']['complete']['result']['change'],
         'received':list(dict.fromkeys(x['received_at'] for x in newest['sources'].values()))}
    p['extension_audit']={**p['extension_audit'],'extension':coverage(p['extensions'],
        ('margin_100m','foreign_futures_net_short','foreign_net_100m','close','open','turnover'))}
    p['daily']={**metadata,'night':night_data,'event_days':event['days'],'event_missing':event['unknown'],
         'reasons':diagnostic['reasons'],'restricted_urls':diagnostic['restricted_urls'],'candidate':newest,'simulation':calculation[-1],
         'prior_market_date':payload['market']['date']}
    return p


def validate_display(html):
    if len(html)>MAX_PAGE or re.search(rb'(?i)"(?:cookie|set-cookie|header_pairs|authorization|started_at_utc)"\s*:|'
                                      rb'-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|/workspace/|/mnt/data/|(?:[A-Za-z]:\\\\Users\\\\)', html):
        raise ValueError('display artifact exceeds allowlist or contains private transport metadata')


def verify_capture(capture, expected):
    raw=sealed(capture/'SHA256SUMS',expected)
    entries={}
    for line in raw.decode().splitlines():
        checksum,name=line.split('  ',1)
        path=Path(name)
        if path.is_absolute() or '..' in path.parts or name in entries:
            raise ValueError('invalid capture manifest path')
        entries[name]=pin(checksum)
    needed={'source-index.json','calendar-60d.json','night-rows.json'}
    if not needed<=entries.keys():
        raise ValueError('capture manifest lacks required descriptors')
    for name,sha in entries.items():
        if name in needed or name.startswith(('raw/','versions/')):
            sealed(capture/name,sha)
    index=jsonfile(capture/'source-index.json')
    for row in index:
        if not re.fullmatch('[A-Za-z0-9]+',row['key']):
            raise ValueError('invalid manifested source key')
        stem='raw/'+row['key']
        if (entries.get(stem+'.body')!=row['body_sha256'] or
                entries.get(stem+'.json')!=row['receipt_sha256']):
            raise ValueError('raw capture is not linked to the pinned manifest')


def update(store, baseline_pin, capture, plan_path, plan_pin, expected_previous, *, hook=None, capture_pin=None):
    store,capture,plan_path=(private_path(p) for p in (store,capture,plan_path))
    separate(store,capture)
    plan=unique_json(sealed(plan_path,plan_pin))
    if plan['mode']!='ISOLATED_ONLY' or plan['previous_release'] is not None:
        raise ValueError('product updates accept isolated Daily Runtime plans only')
    with store_lock(store):
        base=read_object(store,'baselines',baseline_pin)
        verify_capture(capture,capture_pin or base['capture_manifest_sha256'])
        payload=read_object(store,'baseline-data',base['baseline_data'])
        seed=read_object(store,'seeds',base['seed'])
        research=read_object(store,'research',base['research_manifest'])
        current=_read_pointer(store)
        current_meta=jsonfile(_verified_release(store,current)/'display.json') if current else None
        if current_meta and (current_meta['baseline']!=baseline_pin or
                             current_meta['research_manifest']!=base['research_manifest']):
            raise ValueError('existing product uses another immutable research baseline')
        diagnostic_path=run(capture,plan_path,plan_pin,store/'runtime-evidence')
        diagnostic=jsonfile(diagnostic_path/'result.json')
        if diagnostic['research_date']!=research['research_date'] or diagnostic['formal_samples']!=0:
            raise ValueError('research manifest cannot change in this product runtime')
        cap=Capture(capture,as_utc(plan['as_of_utc']))
        cap.verify()
        # This receipt archive is private. The release only receives projected fields.
        for tag,item in cap.index.items():
            raw,receipt,_=cap.read(tag,allow_later=True)
            _immutable(store/'receipts'/item['receipt_sha256'],{'response.body':raw,'receipt.json':receipt})
        rows=market_rows(cap,plan,{'date':seed['as_of_date']})
        calculations=compute_candidate(seed,rows)
        calendar=events(cap, rows)
        event_pin=write_object(store,'events',calendar)
        night_data=night(cap)
        prior=[]
        if (store/'markets').exists():
            for folder in (store/'markets').iterdir():
                if folder.name.startswith('.'):
                    continue
                value=read_object(store,'markets',folder.name)
                if value['baseline']==baseline_pin and as_utc(value['as_of']) < cap.cutoff:
                    prior.append((as_utc(value['as_of']),folder.name))
        market={'schema':1,'mode':MODE,'baseline':baseline_pin,'market_date':rows[-1]['date'],
                'as_of':cap.cutoff.isoformat(),'plan_sha256':plan_pin,'supersedes':max(prior)[1] if prior else None,
                'qualification':'CANDIDATE_MARKET_ONLY','diagnostic':diagnostic_path.name,
                'research_admitted':False,'rows':rows,'calculations':calculations}
        market_pin=write_object(store,'markets',market)
        meta={'baseline':baseline_pin,'market_manifest':market_pin,'research_manifest':base['research_manifest'],
              'event_manifest':event_pin,'research_date':research['research_date'],'market_date':market['market_date'],
              'updated_at':market['as_of'],'qualification':market['qualification']}
        product=assemble(payload,seed,rows,calculations,calendar,night_data,diagnostic,meta)
        html=render.render(product).encode()
        validate_display(html)
        files={'index.html':html,'market_manifest.json':canonical(market),'research_manifest.json':canonical(research),
               'event_manifest.json':canonical(calendar),'display.json':canonical(meta)}
        raw=canonical({k:render.digest(v) for k,v in files.items()})
        key=render.digest(raw)
        release=store/'generations'/key
        if current==key or (release.exists() and current_meta and as_utc(current_meta['updated_at']) > cap.cutoff):
            _verified_release(store,key)
            return key
        if current!=expected_previous:
            raise ValueError('product generation changed; compare-and-swap refused')
        if current_meta and as_utc(current_meta['updated_at']) >= cap.cutoff:
            raise ValueError('stale edition; last usable product preserved')
        if hook:
            hook('before_write')
        _immutable(release,{**files,'manifest.json':raw})
        _verified_release(store,key)
        if hook:
            hook('before_switch')
        _switch(store,key)
        return key


def rollback(store, expected, target):
    store=private_path(store)
    with store_lock(store):
        if expected!=_read_pointer(store):
            raise ValueError('product generation changed; rollback refused')
        previous,selected=(_verified_release(store,key) for key in (expected,target))
        a,b=(jsonfile(p/'display.json') for p in (previous,selected))
        if a['research_manifest']!=b['research_manifest'] or a['baseline']!=b['baseline']:
            raise ValueError('rollback cannot change research or baseline')
        _switch(store,target)


def stage_display(store, release, destination):
    """Copy only the single approved display asset to a fresh private candidate directory."""
    store,destination=map(private_path,(store,destination))
    separate(store,destination)
    with store_lock(store):
        verified=_verified_release(store,release)
        html=(verified/'index.html').read_bytes()
        validate_display(html)
        _immutable(destination,{'index.html':html})
    return render.digest(html)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    init=sub.add_parser('init')
    init.add_argument('store',type=Path)
    init.add_argument('zip',type=Path)
    init.add_argument('sha256')
    init.add_argument('capture',type=Path)
    day=sub.add_parser('update')
    day.add_argument('store',type=Path)
    day.add_argument('baseline')
    day.add_argument('capture',type=Path)
    day.add_argument('plan',type=Path)
    day.add_argument('sha256')
    day.add_argument('--previous')
    day.add_argument('--capture-manifest-sha256')
    rb=sub.add_parser('rollback')
    rb.add_argument('store',type=Path)
    rb.add_argument('expected')
    rb.add_argument('target')
    stage=sub.add_parser('stage-display')
    stage.add_argument('store',type=Path)
    stage.add_argument('release')
    stage.add_argument('destination',type=Path)
    a=parser.parse_args()
    if a.command=='init':
        print(initialize(a.store,a.zip,a.sha256,a.capture))
    elif a.command=='update':
        print(update(a.store,a.baseline,a.capture,a.plan,a.sha256,a.previous,
                     capture_pin=a.capture_manifest_sha256))
    elif a.command=='stage-display':
        print(stage_display(a.store,a.release,a.destination))
    else:
        rollback(a.store,a.expected,a.target)


if __name__=='__main__':
    main()
