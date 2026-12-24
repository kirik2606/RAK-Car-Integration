#!/usr/bin/env python3
"""Offline, opt-in. The queue is a model, not a reconstruction of any provider.
Also replays seeded field disorder against the real Car adapters in the enclosing checkout.
Use --model-only for the abstract comparison or --car PATH for another checkout.
No network, credentials, vehicle commands, clock sleeps or third-party dependencies.
"""
import argparse, asyncio, hashlib, heapq, itertools, json, random, sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

def queue_case(seed, strict):
    """Fixed exogenous events shared between both policy arms."""
    r=random.Random(seed); q=[]; seq=itertools.count(); m=Counter()
    def event(t,kind,**args): heapq.heappush(q,(t,next(seq),kind,args))
    cars=('acc1/A','acc1/B','acc2/A')
    selected=cars[0]; epoch=0; allowed=True; online=True
    cooldown={}; cache={}; finished=False  # cache is the server-side provider ledger, not the phone's view
    def sendpkt(t,car,field,val,source,truth,route='push'):
        event(t,'packet',car=car,field=field,val=val,source=source,truth=truth,route=route)
    event(1,'command'); ack_delivery=r.uniform(1.1,12.4)
    if r.random()<.78:event(ack_delivery,'ack')
    event(2,'http_capture',delay=r.uniform(6,14))
    event(3,'switch',car=cars[1]); event(6,'switch',car=cars[0])
    event(7,'lost'); event(8,'restored')
    # A provider rejection belongs to the account that received it.
    event(3.2,'read429',car=cars[0])
    for t,car,why in ((3.3,cars[1],'widget-auto'),(3.5,cars[2],'widget-auto'),
                      (4,cars[0],'widget-tap'),(5,cars[2],'foreground'),
                      (8.5,cars[0],'foreground'),(15,cars[0],'pull')):
        event(t,'read',car=car,why=why)
    # Fresh old-looking value, fresh unrelated field, stale cache looking like success.
    sendpkt(2.5,cars[0],'engine',False,0.5,'pre-dispatch')
    sendpkt(3.1,cars[0],'volts',13.7,2.8,'unrelated')
    sendpkt(6.6,cars[0],'engine',True,-4,'pre-dispatch')
    sendpkt(9,cars[2],'engine',True,8,'other-account')
    event(15.1,'http_capture',delay=4)
    if r.random()<.52:event(17,'revoke')
    when=r.uniform(9.2,24); sendpkt(when,cars[0],'engine',True,when-.1,'eligible')
    sendpkt(when+.1,cars[0],'engine',True,when-.1,'eligible')
    event(21,'deadline')
    pending=False
    while q:
        t,_,kind,a=heapq.heappop(q)
        if kind=='switch': selected=a['car'];epoch+=1
        elif kind=='revoke':
            allowed=False;epoch+=1
            if strict and pending:pending=False;finished=True;m['revoked_before_confirmation']+=1
        elif kind=='command': pending=True;m['initial_dispatches']+=1
        elif kind=='ack':
            if not strict and pending:
                m['unsupported_success']+=1;finished=True;pending=False
        elif kind=='read429':
            cooldown[a['car'].split('/')[0] if strict else '*']=t+10
        elif kind=='read':
            acct=a['car'].split('/')[0]
            if t<cooldown.get(acct if strict else '*',0):
                if acct=='acc2':m['independent_reads_suppressed']+=1
            else:m['reads_admitted']+=1
        elif kind=='lost': online=False
        elif kind=='restored':
            online=True
            # Fault comparator deliberately retries uncertain send; not a claim about shipped code.
            if not strict and pending:m['duplicate_dispatches']+=1
        elif kind=='http_capture':
            event(t+a['delay'],'http_result',car=selected,generation=epoch)
        elif kind=='http_result':
            obsolete=(a['generation']!=epoch or a['car']!=selected or not allowed)
            if not obsolete or not strict:
                if obsolete:m['retired_responses_applied']+=1
                if not allowed:m['after_revoke_responses_applied']+=1
        elif kind=='packet':
            k=(a['car'],a['field']); old=cache.get(k)
            if old and a['source']<old[0]:
                if strict:continue
                m['field_clock_regressions']+=1
            cache[k]=(a['source'],a['val'])
            if pending and allowed and online and t<21 and a['car']==cars[0] and a['field']=='engine' and a['val'] is True:
                if a['source']>1:
                    if a['truth']!='eligible':raise AssertionError(a)
                    m['measured_success']+=1;finished=True;pending=False
        elif kind=='deadline' and not finished:
            m['not_confirmed_by_deadline']+=1;pending=False;finished=True
    return m

async def source_replay(root,seed,n):
    sys.dont_write_bytecode=True
    root=Path(root).resolve()
    tracked=(
        'tests/test_providers.py',
        'custom_components/rak_car/provider_clients.py',
        'custom_components/rak_car/provider_model.py',
        'custom_components/rak_car/provider_auth.py',
    )
    source_hashes={rel:hashlib.sha256((root/rel).read_bytes()).hexdigest() for rel in tracked}
    sys.path.insert(0,str(root/'tests'))
    from test_providers import clients as C
    # Controlled server timestamps older than wall; no local datetime is used as data truth.
    wall=1700000000; r=random.Random(seed); m=Counter(); events=[]
    ids=(12,13)
    for i in range(n):
        car=ids[i%2]; t=wall+2*i+1
        for seq in range(1+int(r.random()<.30)):
            events.append((t+r.uniform(.1,22),len(events),car,t,i))
    events.sort()
    # Oracle is computed from all deliveries so far, not from adapter internals.
    truth={}; star=C.StarlineClient(None,{'provider':'starline','_account':'fixture'},lambda *_:None)
    pand=C.PandoraClient(None,{'provider':'pandora','_account':'fixture'},lambda *_:None)
    zont=C.ZontClient(None,{'provider':'zont','_account':'fixture'},lambda *_:None)
    for receipt,_,car,stamp,i in events:
        prior=truth.get(car)
        if prior and stamp<=prior[0]:m['reordered_or_replayed']+=1
        truth[car]=max((stamp,i),prior or (0,-1))
        bits=bool((i//2)%2); voltage=round(11+(i%17)/10,1)
        async def mock(method,path,**kwargs):
            if path=='widget/v3/devices':return {'devices':[{'id':k,'online':True} for k in ids]}
            if path=='devices':return {'devices':[{'id':k,'devtype':'ZTC-700','io':{}} for k in ids]}
            if path=='load_data':return {'responses':[{'device_id':car,'ok':True,'ztc_state':{'voltage':[[stamp,voltage]]}}]}
            raise AssertionError(path)
        zont._request=mock
        with patch.object(C,'time',return_value=receipt):
            raw={'ts_activity':stamp,'car_state':{'ts':stamp,'ign':bits}}
            fields,fresh=star._star_merge(str(car),raw,C.starline_status(raw['car_state']))
            k,rec=star.record(str(car),'Synthetic','fixture',fields,set(),str(car))
            star._publish_one(k,rec,fresh=fresh)
            src=SimpleNamespace(state=SimpleNamespace(last_updated={'voltage':stamp}))
            pand._publish_one(pand.device_key(car),({}, {'accum_voltage':voltage},set(),src),fresh={'accum_voltage'})
            recs=await zont.refresh()
            zont.publish(recs,fresh=zont.fresh_paths)
        for kcar,(_,ix) in truth.items():
            v=round(11+(ix%17)/10,1); b=bool((ix//2)%2)
            for name,obj,field,want in [('starline',star,'engine_running',b),('pandora',pand,'accum_voltage',v),('zont',zont,'accum_voltage',v)]:
                got=obj.device_states.get(obj.device_key(kcar),{}).get(field)
                if got!=want:raise AssertionError((name,kcar,i,got,want))
                m[name+'_field_assertions']+=1
        m['synthetic_deliveries']+=1
    # Same-second contradictory *distinct* samples: real production comparison, no truth claim.
    key=pand.device_key(99); clock=wall-1; flipped=[]
    for arrival,bit in enumerate((False,True,False),start=120):
        with patch.object(C,'time',return_value=wall),patch.object(C,'monotonic',return_value=arrival):
            src=SimpleNamespace(state=SimpleNamespace(last_updated={'bit_state':clock}))
            pand._publish_one(key,({}, {'engine_running':bit},set(),src),fresh={'engine_running'})
            flipped.append([pand.device_states[key]['engine_running'],int(pand.field_measured_at[key]['engine_running'].timestamp()),pand.field_observed_monotonic[key]['engine_running']])
    return {'metrics':dict(m),'pandora_conflicting_same_second':flipped,
            'source_files_sha256':source_hashes}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--car', type=Path, help='Use this local Car repository instead of the enclosing checkout')
    mode.add_argument('--model-only', action='store_true', help='Skip the real-adapter replay explicitly')
    parser.add_argument('--seed', type=int, default=241226)
    parser.add_argument('--runs', type=int, default=256, help='Number of paired DES traces')
    parser.add_argument('--samples', type=int, default=128, help='Number of original adapter samples, before replay')
    args = parser.parse_args()
    if min(args.runs,args.samples)<1:
        parser.error('counts must be positive')
    root = args.car or next(
        (parent for parent in Path(__file__).resolve().parents
         if (parent/'tests/test_providers.py').is_file()
         and (parent/'custom_components/rak_car/provider_clients.py').is_file()),
        None,
    )
    if not args.model_only and (root is None or not root.is_dir()
                               or not (root/'tests/test_providers.py').is_file()):
        parser.error('No compatible Car checkout found: use --car PATH or --model-only explicitly')
    out = {'seed':args.seed, 'paired_traces':args.runs,
           'origin_samples':args.samples, 'adapter_replay_requested':not args.model_only}
    counterexamples=('unsupported_success','field_clock_regressions',
                     'after_revoke_responses_applied','independent_reads_suppressed',
                     'duplicate_dispatches','retired_responses_applied')
    for strict,name in ((True,'reference_policy'),(False,'deliberately_faulty_comparator')):
        totals=Counter()
        for i in range(args.runs):
            totals.update(queue_case(args.seed+i,strict))
        # Emit exact zeros too: no ambiguous absent metric in saved results.
        for key in (*counterexamples,'measured_success','not_confirmed_by_deadline',
                    'revoked_before_confirmation'):
            totals[key] += 0
        out[name]=dict(sorted(totals.items()))
        if strict and any(totals[k] for k in counterexamples):
            raise AssertionError(totals)
        if totals['initial_dispatches']!=args.runs:
            raise AssertionError(totals)
        if totals['measured_success']+totals['not_confirmed_by_deadline']+totals['revoked_before_confirmation']+totals['unsupported_success']!=args.runs:
            raise AssertionError(totals)
        if args.runs>=256 and not strict and not all(totals[k] for k in counterexamples):
            raise AssertionError(('fault comparator did not exercise all intended failure modes',totals))
    if not args.model_only:
        out['actual_car_adapter_replay']=asyncio.run(source_replay(root,args.seed,args.samples))
    else:
        out['actual_car_adapter_replay']='NOT RUN (model-only)'
    print(json.dumps(out,indent=2,sort_keys=True))

if __name__=='__main__':
    main()
