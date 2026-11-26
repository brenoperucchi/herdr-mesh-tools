"""Conservative, single-submission Codex goal admission; Claude stays envelope-only.

No goal clearing/resuming, no second Enter, no shared-daemon config inference.
A read-only check is not CAS: a concurrent Codex goal may open Replace goal;
that modal must never be confirmed automatically. Live WAL remains unknown.
"""
import os
from pathlib import Path

import _herdr_message_goals as goals
from _herdr_message_ledger import same_endpoint


def process_snapshot(pid):
    if type(pid) is not int or pid <= 0:
        raise ValueError('invalid pid')
    base=Path('/proc')/str(pid)
    if base.stat().st_uid != os.getuid():
        raise ValueError('foreign process')
    raw=(base/'stat').read_text()
    start=raw[raw.rfind(')')+2:].split()[19]
    argv=[v.decode('utf-8') for v in (base/'cmdline').read_bytes().split(b'\0') if v]
    env={}
    for pair in (base/'environ').read_bytes().split(b'\0'):
        key,sep,value=pair.partition(b'=')
        if sep and key in (b'HOME',b'CODEX_HOME'):
            env[key.decode()]=value.decode('utf-8')
    return dict(pid=pid,start=start,argv=argv,executable=os.path.realpath(base/'exe'),
                home=env.get('HOME'),codex_home=env.get('CODEX_HOME'))


def read_state(runtime,info):
    try:
        if info.get('agent')!='codex':
            raise ValueError('not codex')
        # The session must resolve to only this pane in the live registry.
        sid=info['agent_session']['value']
        agents=runtime.read('agent','list')['agents']
        matches=[a for a in agents if (a.get('agent_session') or {}).get('value')==sid]
        if len(matches)!=1 or not same_endpoint(matches[0],info):
            raise ValueError('ambiguous session')
        records=runtime.read('pane','process-info','--pane',info['pane_id'])['process_info']['foreground_processes']
        candidates=[r for r in records if type(r.get('pid')) is int and isinstance(r.get('argv'),list)
                    and '--no-daemon' in r['argv']]
        if len(candidates)!=1:
            raise ValueError('independent process not proven')
        record=candidates[0];before=process_snapshot(record['pid'])
        if (before['argv']!=record['argv'] or Path(before['executable']).name!='codex'
                or '--no-daemon' not in before['argv']
                or any(a in ('app-server','--remote') or a.startswith('--remote=') for a in before['argv'])):
            raise ValueError('unsupported process')
        root=before['codex_home']
        if not root:
            home=before['home']
            if not home or not Path(home).is_absolute():
                raise ValueError('home unknown')
            root=str(Path(home)/'.codex')
        if not Path(root).is_absolute():
            raise ValueError('relative config root')
        root=str(Path(root).resolve(strict=True))
        if not same_endpoint(runtime.get(info['pane_id']),info):
            raise ValueError('target changed')
        result=goals.read_goal('codex',root,sid,binding_verified=True)
        if process_snapshot(record['pid'])!=before or not same_endpoint(runtime.get(info['pane_id']),info):
            raise ValueError('source changed')
        return result
    except Exception:
        # Optional goal admission can only abstain on malformed/unavailable data.
        return {'status':'unknown','reason':'goal_binding_unproven'}


def prepare(message,info,wire,runtime):
    decision={'armed':False,'reason':'envelope_only'}
    if info.get('agent')!='codex' or message.get('kind')!='request' or not message.get('requires_reply'):
        return wire,decision
    state=read_state(runtime,info)
    if state.get('status')!='clear':
        return wire,{'armed':False,'reason':'goal_not_clear','state':state.get('status','unknown')}
    # A single prompt carries the full original envelope; no two-step delivery.
    objective=(f"Conclua o pedido {message['id']} dentro da autoridade concedida e registre "
               'o resultado ou bloqueio. Critério de término: o Reply-Command deste pedido '
               'devolveu reply_recorded. Preserve objetivos humanos.\n\n'+wire)
    return '/goal '+objective,{'armed':True,'reason':'codex_clear','state':'clear'}
