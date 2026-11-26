"""Direct argv creation in a new tab, then move only its owned renderer pane."""
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import sys
import time
import uuid

from _herdr_message_ledger import same_endpoint
from _herdr_message_runtime import process_observation
from _herdr_project_cerebro import Refused,KnownRefusal,read_private
from _herdr_project_cerebro_runtime import observations_before_effect


class NativePanels:
    def __init__(self,backend):
        self.base=backend;self.runtime=backend.runtime;self.scope=backend.scope;self.peer=None

    def __getattr__(self,key):return getattr(self.base,key)

    def rpc(self,method,params):
        if method not in ('ping','layout.apply'):raise KnownRefusal('unsupported_panel_method')
        if method=='layout.apply':
            root=params.get('root',{})
            command=root.get('command')
            if (set(params)!= {'workspace_id','focus','root'} or params['focus'] is not False
                    or set(root)!= {'type','cwd','command','label'} or root['type']!='pane'
                    or not isinstance(command,list) or len(command)!=10
                    or command!=self.argv(command[4],command[6])):
                raise KnownRefusal('only_new_tab_fixed_argv_creation_allowed')
        route=self.runtime.route
        if route['session'] or route['config'] or not route['socket']:
            raise KnownRefusal('direct_argv_requires_explicit_socket_route')
        address=Path(route['socket'])
        if address.resolve(strict=True)!=address or address.lstat().st_uid!=os.getuid():
            raise KnownRefusal('unproven_socket_route')
        request_id='project-strip:'+str(uuid.uuid4())
        request=dict(id=request_id,method=method,params=params)
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as connection:
            connection.settimeout(10)
            connection.connect(str(address))
            pid,uid,_=struct.unpack('3i',connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
            if uid!=os.getuid() or self.peer is not None and self.peer!=pid:
                raise KnownRefusal('server_peer_changed_before_request')
            if method=='ping':self.peer=pid
            elif self.peer is None:raise KnownRefusal('server_not_preflighted')
            connection.sendall(json.dumps(request,separators=(',',':')).encode()+b'\n')
            with connection.makefile('rb') as stream:raw=stream.readline(262145)
        if len(raw)>262144:raise Refused('panel_response_oversized')
        value=json.loads(raw)
        if not isinstance(value,dict) or value.get('id')!=request_id or 'error' in value:
            raise Refused('native_panel_result_unconfirmed')
        return value['result']

    def observe_anchor(self,anchor):
        agent=self.base.get(anchor['name'])
        if not same_endpoint(anchor,agent) or agent.get('tab_id')!=anchor['tab_id']:
            raise KnownRefusal('panel_anchor_changed')
        current=self.runtime.read('pane','get',anchor['pane_id'])['pane']
        # pane.get has no registered name; never fill it from the caller.
        if (any(current.get(k)!=anchor.get(k) for k in
                ('pane_id','terminal_id','workspace_id','tab_id','agent','cwd'))
                or any((current.get('agent_session') or {}).get(k)!=(anchor.get('agent_session') or {}).get(k)
                       for k in ('kind','source','value'))):
            raise KnownRefusal('panel_anchor_changed')
        return current

    def geometry(self,anchor):
        current=self.observe_anchor(anchor)
        height=current.get('scroll',{}).get('viewport_rows')
        if type(height) is not int or height<16:raise KnownRefusal('height_insufficient_choose_explicit_optout')
        # 0.9.5 ratio is the first(top) fraction. Four useful rows plus chrome.
        ratio=max(.1,min(.9,1-6/(height+2)))
        predicted=(height+2)-round((height+2)*ratio)-2
        if not 4<=predicted<=6:raise KnownRefusal('compact_height_unavailable_choose_explicit_optout')
        return ratio,height

    def ensure_capability(self):
        with observations_before_effect():
            pong=self.rpc('ping',{})
            if pong.get('type')!='pong' or pong.get('version')!='0.9.5' or pong.get('protocol')!=22:
                raise KnownRefusal('native_argv_version_unvalidated')

    def panel_preflight(self,binding,config,selector):
        with observations_before_effect():
            self.ensure_capability()
            candidate=binding['owner'] if selector=='coordenador' else binding['anchor']
            info=self.base.get(candidate['name'])
            self.geometry(dict(info))

    def panel_anchor(self,parent,binding,selector):
        expected=parent['target'] if selector=='papel' else binding['owner']
        current=self.base.get(expected['name'])
        if not same_endpoint(expected,current):raise KnownRefusal('panel_anchor_changed')
        self.geometry(current)
        return dict(current)

    def argv(self,path,sha):
        return [str(Path(sys.executable).resolve()),'-I',str(Path(__file__).with_name('herdr-project-strip').resolve()),
                '--binding',str(path),'--binding-sha256',sha,'--status-file',str(Path(path).with_name('renderer-status.json')),'--launch-once']

    def panel_launch(self,binding_path,binding_sha,anchor,config):
        with observations_before_effect():
            owner=self.base.get(self.base.registry(config['space'])['owner'])
            if not same_endpoint(self.base.actor(),owner):raise KnownRefusal('panel_caller_changed')
            self.geometry(anchor)
            self.ensure_capability()
            before=self.runtime.read('pane','list','--workspace',anchor['workspace_id'])['panes']
            previous={p['pane_id'] for p in before}
            if hashlib.sha256(Path(binding_path).read_bytes()).hexdigest()!=binding_sha:
                raise KnownRefusal('binding_file_changed')
            command=self.argv(binding_path,binding_sha)
        # No tab_id: the documented 0.9.5 method creates a NEW tab. Never replace.
        response=self.rpc('layout.apply',dict(workspace_id=anchor['workspace_id'],focus=False,
            root=dict(type='pane',cwd=config['root'],command=command,label='Projeto: quatro linhas')))
        layout=response.get('layout',{})
        leaf=layout.get('root',{})
        if (response.get('type')!='layout_apply' or layout.get('workspace_id')!=anchor['workspace_id']
                or layout.get('tab_id')==anchor['tab_id'] or leaf.get('type')!='pane'
                or not isinstance(leaf.get('pane_id'),str) or leaf['pane_id'] in previous):
            raise Refused('new_renderer_receipt_unconfirmed')
        pane=self.runtime.read('pane','get',leaf['pane_id'])['pane']
        if (pane.get('agent') or pane.get('workspace_id')!=anchor['workspace_id']
                or pane.get('tab_id')!=layout['tab_id'] or not pane.get('terminal_id')):
            raise Refused('new_renderer_pane_unconfirmed')
        return {k:pane[k] for k in ('pane_id','terminal_id','workspace_id','tab_id')}

    def panel_observe(self,record):
        pane=self.runtime.read('pane','get',record['pane']['pane_id'])['pane']
        if pane.get('agent') or any(pane.get(k)!=record['pane'][k] for k in ('pane_id','terminal_id','workspace_id')):
            raise Refused('panel_identity_changed')
        if record['phase']=='attached':
            self.observe_anchor(record['anchor'])
            if pane.get('tab_id')!=record['anchor']['tab_id']:
                raise Refused('panel_layout_changed')
        data=self.runtime.read('pane','process-info','--pane',pane['pane_id'])['process_info']
        processes=data.get('foreground_processes')
        result=dict(pane=pane,process_observed=False,process=None,
                    viewport_rows=pane.get('scroll',{}).get('viewport_rows'),frame=None)
        if not processes:return result
        expected=self.argv(record['binding_path'],record['binding_sha256'])
        if len(processes)!=1 or processes[0].get('argv')!=expected:
            raise Refused('renderer_argv_diverged')
        process=processes[0];pid=process.get('pid')
        if type(pid) is not int or pid<=0 or data.get('shell_pid')!=pid:
            raise Refused('renderer_root_process_unproven')
        kernel=process_observation(pid)
        if (kernel['argv']!=expected or kernel['exe']!=expected[0]
                or os.path.realpath(f'/proc/{pid}/cwd')!=record['config']['root']
                or process_observation(pid)!=kernel):raise Refused('renderer_process_changed')
        pin=dict(pid=pid,start=kernel['start'],exe=kernel['exe'],argv_sha256=hashlib.sha256(json.dumps(expected).encode()).hexdigest(),
                 boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
        if record.get('renderer_process') is not None and record['renderer_process']!=pin:
            raise Refused('renderer_process_changed')
        result.update(process_observed=True,process=pin)
        claim_path=Path(record['binding_path']).with_name('renderer-started.json')
        claim_ok=False
        if claim_path.exists():
            claim=read_private(claim_path)
            if (claim.get('schema')!='herdr.project-strip-start/1' or claim.get('pid')!=pid
                    or claim.get('start')!=pin['start'] or claim.get('boot')!=pin['boot']
                    or claim.get('binding_sha256')!=record['binding_sha256']):
                raise Refused('renderer_launch_claim_diverged')
            claim_ok=True
        status_path=Path(record['binding_path']).with_name('renderer-status.json')
        if status_path.exists():
            frame=read_private(status_path)
            if (claim_ok and frame.get('schema')=='herdr.project-strip-frame/1' and frame.get('pid')==pid
                    and frame.get('start')==pin['start'] and frame.get('boot')==pin['boot']
                    and frame.get('binding_sha256')==record['binding_sha256']
                    and frame.get('state')=='running' and 0<=time.time()-frame.get('reported_at',0)<=3):
                result['frame']=frame
        return result

    def panel_move(self,record):
        with observations_before_effect():
            owner=self.base.get(self.base.registry(record['config']['space'])['owner'])
            if not same_endpoint(self.base.actor(),owner):raise KnownRefusal('panel_caller_changed')
            seen=self.panel_observe(record)
            if not seen['process_observed'] or seen['process']!=record['renderer_process']:
                raise KnownRefusal('renderer_not_confirmed_before_move')
            anchor=self.base.get(record['anchor']['name'])
            if not same_endpoint(anchor,record['anchor']) or anchor['tab_id']!=record['anchor']['tab_id']:
                raise KnownRefusal('panel_anchor_changed')
            ratio,_=self.geometry(anchor)
        self.runtime.read('pane','move',record['pane']['pane_id'],'--tab',anchor['tab_id'],
                          '--target-pane',anchor['pane_id'],'--split','down','--ratio',str(ratio),'--no-focus')
        pane=self.runtime.read('pane','get',record['pane']['pane_id'])['pane']
        top=self.runtime.read('pane','get',anchor['pane_id'])['pane']
        if (any(pane.get(k)!=record['pane'][k] for k in ('pane_id','terminal_id','workspace_id'))
                or pane.get('tab_id')!=anchor['tab_id'] or pane.get('agent')
                or type(pane.get('scroll',{}).get('viewport_rows')) is not int
                or not 4<=pane['scroll']['viewport_rows']<=6
                or top.get('scroll',{}).get('viewport_rows',0)<10):
            raise Refused('moved_panel_geometry_or_identity_unconfirmed')
        return {k:pane[k] for k in ('pane_id','terminal_id','workspace_id','tab_id')}
