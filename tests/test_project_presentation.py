"""Composite role/panel opening uses fake agents and fictitious HOME only."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bin'))
import _herdr_project_cerebro as role
import _herdr_project_presentation as presentation
from test_project_cerebro import FakeBackend


class FakePanels(FakeBackend):
    def __init__(self,root):
        super().__init__(root);self.panels={};self.capable=True;self.fail=None;self.alive=True
    def panel_preflight(self,binding,config,selector):
        if not self.capable:raise role.KnownRefusal('native_launch_unavailable')
    def panel_anchor(self,parent,binding,selector):
        name=parent['config']['name'] if selector=='papel' else binding['owner']['name']
        return dict(self.get(name),viewport_rows=50)
    def panel_launch(self,binding_path,binding_sha,anchor,config):
        self.effects.append('panel_launch')
        if self.fail=='panel_launch':raise TimeoutError('unknown launch')
        pane=dict(pane_id='p4',terminal_id='term-panel',workspace_id='wLab',tab_id='temp-tab')
        self.panels['p4']=dict(pane);return pane
    def panel_observe(self,record):
        pane=self.panels[record['pane']['pane_id']]
        if pane['terminal_id']!=record['pane']['terminal_id']:raise role.Refused('panel_identity_changed')
        return dict(process_observed=self.alive,process=dict(pid=200,start='42',boot='fakeboot') if self.alive else None,
                    pane=copy.deepcopy(pane),viewport_rows=4,frame=None)
    def panel_move(self,record):
        self.effects.append('panel_move')
        if self.fail=='panel_move':raise TimeoutError('unknown move')
        self.panels['p4']['tab_id']=record['anchor']['tab_id']
        return dict(self.panels['p4'])


@pytest.fixture
def setup(tmp_path,monkeypatch):
    home=tmp_path/'home';home.mkdir();monkeypatch.setenv('HOME',str(home))
    source=tmp_path/'instructions.txt';source.write_text('Ficha versão 0.1\nSomente fixture.\n')
    backend=FakePanels(tmp_path)
    config=dict(project='lab',root=str(tmp_path),space='lab',executor='owner',supervisor='supervisor',
                name='lab-cerebro',instructions=str(source),model='test-model',effort='medium')
    engine=role.Engine(backend,home/'role-state')
    composite=presentation.Composite(engine,backend,home/'panel-state')
    options=dict(anchor='papel',origin='coordenador',without=False,reason=None)
    return composite,engine,backend,config,options


def test_composite_first_open_and_repeat_do_not_duplicate(setup):
    composite,engine,backend,config,options=setup
    first=composite.open(config,options,apply=True)
    assert first['agent_hydrated'] is False and first['panel_opened'] is True
    assert backend.effects==['split','start','enqueue','panel_launch','panel_move']
    assert first['data_unknown'] is True and first['ready'] is False
    composite.open(config,options,apply=True)
    assert backend.effects==['split','start','enqueue','panel_launch','panel_move']


def test_legacy_parent_never_gets_a_panel_implicitly(setup):
    composite,engine,backend,config,options=setup
    engine.open(config,apply=True)
    record=engine._current_record(engine._directory(config));before=(engine._directory(config)/'current.json').read_bytes()
    with pytest.raises(role.Refused,match='existing_parent_not_adopted'):composite.open(config,options,apply=True)
    assert (engine._directory(config)/'current.json').read_bytes()==before
    assert backend.effects==['split','start','enqueue']


def test_optout_explicit_and_records_without_creating_a_panel(setup):
    composite,engine,backend,config,options=setup
    result=composite.open(config,dict(anchor=None,origin=None,without=True,reason='Altura insuficiente'),apply=True)
    assert result['panel_status']=='without_panel' and result['ready'] is False
    assert backend.effects==['split','start','enqueue']


@pytest.mark.parametrize('effect',['panel_launch','panel_move'])
def test_partial_panel_effect_unknown_never_replays(setup,effect):
    composite,engine,backend,config,options=setup;backend.fail=effect
    with pytest.raises(role.OutcomeUnknown):composite.open(config,options,apply=True)
    effects=list(backend.effects)
    assert composite.open(config,options,apply=True)['code']=='unknown'
    assert backend.effects==effects


def test_no_capability_refuses_before_parent_creation(setup):
    composite,engine,backend,config,options=setup;backend.capable=False
    with pytest.raises(role.KnownRefusal,match='launch_unavailable'):composite.open(config,options,apply=True)
    assert backend.effects==[] and not engine.state.exists()


def test_panel_terminal_replaced_never_adopted(setup):
    composite,engine,backend,config,options=setup;composite.open(config,options,apply=True)
    backend.panels['p4']['terminal_id']='other-terminal'
    with pytest.raises(role.Refused,match='panel_identity_changed'):composite.open(config,options,apply=True)
    assert backend.effects==['split','start','enqueue','panel_launch','panel_move']


def test_stopped_renderer_not_restarted(setup):
    composite,engine,backend,config,options=setup;composite.open(config,options,apply=True)
    backend.alive=False;result=composite.open(config,options,apply=True)
    assert result['process_observed'] is False and result['ready'] is False
    assert backend.effects==['split','start','enqueue','panel_launch','panel_move']


def test_dryrun_no_records_or_panes(setup):
    composite,engine,backend,config,options=setup
    assert composite.open(config,options)['code']=='presentation_plan'
    assert not composite.state.exists() and not engine.state.exists() and backend.effects==[]


def test_rejected_migration_does_not_break_legacy_repeat(setup):
    composite,engine,backend,config,options=setup;first=engine.open(config,apply=True)
    with pytest.raises(role.Refused,match='existing_parent_not_adopted'):composite.open(config,options,apply=True)
    result=composite.open(config,apply=True)
    assert result['operation']==first['operation'] and result['panel_status']=='legacy_unmanaged'
    assert backend.effects==['split','start','enqueue']


def test_racing_legacy_creator_is_not_adopted(setup):
    composite,engine,backend,config,options=setup
    preflight=backend.panel_preflight
    def race(*args):preflight(*args);engine.open(config,apply=True)
    backend.panel_preflight=race
    with pytest.raises(role.Refused,match='existing_parent_not_adopted'):composite.open(config,options,apply=True)
    assert composite.load(composite.directory(config)/'current.json')['phase']=='parent_rejected'
    assert composite.open(config,apply=True)['panel_status']=='legacy_unmanaged'
    assert backend.effects==['split','start','enqueue']


def test_sessionless_first_open_returns_without_waiting_or_second_parent_call(setup):
    composite,engine,backend,config,options=setup;start=backend.start
    def sessionless(pane,cfg):
        start(pane,cfg);backend.members[-1].pop('agent_session');return copy.deepcopy(backend.members[-1])
    def seed(record):
        backend.effects.append('seed');backend.members[-1]['agent_status']='working'
    backend.start=sessionless;backend.seed=seed
    result=composite.open(config,options,apply=True)
    assert result['panel_status']=='parent_pending' and result['ready'] is False
    assert backend.effects==['split','start','seed']


def test_no_caller_proof_creates_no_parent_or_panel_state(setup):
    composite,engine,backend,config,options=setup
    def unproven():raise role.Refused('identity_unproven')
    backend.actor=unproven
    with pytest.raises(role.Refused,match='identity_unproven'):composite.open(config,options,apply=True)
    assert not composite.state.exists() and not engine.state.exists() and backend.effects==[]


def test_native_launch_is_new_tab_argv_not_shell_input(setup,monkeypatch,tmp_path):
    from _herdr_project_presentation_runtime import NativePanels
    from types import SimpleNamespace
    composite,engine,backend,config,options=setup
    owner=backend.get('owner');pane=dict(pane_id='p4',terminal_id='t4',workspace_id='wLab',tab_id='new-tab',agent=None)
    calls=[]
    def read(*args):
        if args[:2]==('pane','get'):
            return dict(pane=dict(owner,scroll=dict(viewport_rows=50)) if args[2]==owner['pane_id'] else pane)
        if args[:2]==('pane','list'):return dict(panes=backend.agents())
        pytest.fail('unexpected CLI '+str(args))
    backend.runtime=SimpleNamespace(read=read,route=dict(socket='/fake/socket',config='',session=''))
    native=NativePanels(backend)
    def rpc(method,params):
        calls.append((method,params))
        if method=='ping':return dict(type='pong',version='0.9.5',protocol=22)
        assert method=='layout.apply'
        assert set(params)=={'workspace_id','focus','root'} and params['focus'] is False
        assert params['root']['type']=='pane' and isinstance(params['root']['command'],list)
        return dict(type='layout_apply',layout=dict(workspace_id='wLab',tab_id='new-tab',root=dict(type='pane',pane_id='p4')))
    monkeypatch.setattr(native,'rpc',rpc)
    binding=tmp_path/'binding.json';binding.write_text('{}');sha=hashlib.sha256(binding.read_bytes()).hexdigest()
    created=native.panel_launch(str(binding),sha,owner,config)
    assert created['pane_id']=='p4'
    command=calls[-1][1]['root']['command']
    assert command[1]=='-I' and '--binding-sha256' in command
    assert not any(value in command for value in ('send-text','send-keys','/goal','run','close'))


def test_native_rpc_unsupported_route_never_opens_socket(setup,monkeypatch):
    import _herdr_project_presentation_runtime as runtime
    from types import SimpleNamespace
    composite,engine,backend,config,options=setup
    backend.runtime=SimpleNamespace(route=dict(socket='/fake/socket',config='',session='other'))
    native=runtime.NativePanels(backend)
    monkeypatch.setattr(runtime.socket,'socket',lambda *args:pytest.fail('must not connect'))
    with pytest.raises(role.KnownRefusal,match='explicit_socket'):native.rpc('ping',{})
    with pytest.raises(role.KnownRefusal,match='unsupported_panel_method'):native.rpc('pane.send_input',{})


def test_native_observer_matches_real_isolated_renderer_process(setup,monkeypatch,tmp_path):
    import fcntl,select,struct,subprocess,termios,time
    from types import SimpleNamespace
    from _herdr_project_presentation_runtime import NativePanels
    composite,engine,backend,config,options=setup
    spec=dict(schema='herdr.project-strip-binding/1',binding_id='b'*64,
        project=dict(id='lab',root=str(tmp_path),space='lab'),origin=dict(name='owner',kind='codex',session_ref='a'*64),
        source=str(tmp_path/'no-source.json'))
    path=tmp_path/'binding.json';path.write_text(json.dumps(spec));sha=hashlib.sha256(path.read_bytes()).hexdigest()
    native=NativePanels.__new__(NativePanels);native.base=backend
    command=native.argv(str(path),sha)
    master,slave=os.openpty();fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',4,100,0,0))
    proc=subprocess.Popen(command,cwd=tmp_path,stdin=slave,stdout=slave,stderr=slave,start_new_session=True)
    pane=dict(pane_id='p4',terminal_id='t4',workspace_id='wLab',tab_id='tab',agent=None,scroll=dict(viewport_rows=4))
    anchor=backend.get('owner');anchor_pane=dict(anchor,scroll=dict(viewport_rows=50));anchor_pane.pop('name')
    def read(*args):
        if args[:2]==('pane','get'):return dict(pane=anchor_pane if args[2]==anchor['pane_id'] else pane)
        if args[:2]==('pane','process-info'):
            return dict(process_info=dict(shell_pid=proc.pid,foreground_processes=[dict(pid=proc.pid,argv=command,cwd=str(tmp_path))]))
        pytest.fail('unexpected Herdr read')
    native.runtime=SimpleNamespace(read=read)
    record=dict(phase='attached',pane=pane,anchor=anchor,config=config,binding_path=str(path),binding_sha256=sha)
    try:
        assert select.select([master],[],[],3)[0];os.read(master,8192)
        status=tmp_path/'renderer-status.json';deadline=time.monotonic()+3
        while not status.exists() and time.monotonic()<deadline:time.sleep(.01)
        observed=native.panel_observe(record)
        assert observed['process_observed'] is True and observed['process']['pid']==proc.pid
        assert observed['frame']['pid']==proc.pid and observed['frame']['data_unknown'] is True
        record['renderer_process']=dict(observed['process'],start='different')
        with pytest.raises(role.Refused,match='renderer_process_changed'):native.panel_observe(record)
        os.write(master,b'q');assert proc.wait(timeout=3)==0
    finally:
        if proc.poll() is None:proc.kill();proc.wait(timeout=3)
        os.close(master);os.close(slave)


def test_rehydration_keeps_same_panel_and_projection_binding(setup):
    from test_project_cerebro import confirm
    composite,engine,backend,config,options=setup;composite.open(config,options,apply=True)
    confirm(engine,backend,config)
    before=composite.load(composite.directory(config)/'current.json')
    Path(config['instructions']).write_text('Ficha versão 0.2\nAtualização autorizada de instruções.\n')
    composite.open(config,options,apply=True,rehydrate=True)
    after=composite.load(composite.directory(config)/'current.json')
    assert before['binding']==after['binding'] and before['pane']==after['pane']
    assert before['parent_original_operation']==after['parent_original_operation']
    assert before['parent_latest_operation']!=after['parent_latest_operation']
    assert backend.effects==['split','start','enqueue','panel_launch','panel_move','enqueue']


def test_origin_change_refuses_before_rehydration_input(setup):
    from test_project_cerebro import confirm
    composite,engine,backend,config,options=setup;composite.open(config,options,apply=True);confirm(engine,backend,config)
    before=(engine._directory(config)/'current.json').read_bytes()
    backend.members[0]['agent_session']['value']='new-owner-session';backend.caller=backend.get('owner')
    Path(config['instructions']).write_text('Ficha versão 0.2\nAtualizada.\n')
    with pytest.raises(role.Refused,match='source_contract_changed'):composite.open(config,options,apply=True,rehydrate=True)
    assert (engine._directory(config)/'current.json').read_bytes()==before
    assert backend.effects==['split','start','enqueue','panel_launch','panel_move']


def test_role_participant_can_check_but_not_open_composite(setup):
    composite,engine,backend,config,options=setup;composite.open(config,options,apply=True)
    backend.caller=backend.get(config['name'])
    assert composite.check(config)['panel_opened'] is True
    with pytest.raises(role.Refused,match='registered_coordinator'):composite.open(config,options,apply=True)
    assert backend.effects==['split','start','enqueue','panel_launch','panel_move']


def test_parent_session_changed_after_queue_refuses_before_panel_effect(setup):
    composite,engine,backend,config,options=setup;enqueue=backend.enqueue
    def changed(record,wire):
        result=enqueue(record,wire);backend.members[-1]['agent_session']['value']='different-parent-session';return result
    backend.enqueue=changed
    with pytest.raises(role.Refused,match='target_changed'):composite.open(config,options,apply=True)
    assert backend.effects==['split','start','enqueue']


def test_ack_source_and_display_proof_are_all_needed_and_working_is_not_dehydration(setup):
    import datetime as dt
    from test_project_cerebro import confirm
    from _herdr_project_strip import snapshot
    composite,engine,backend,config,options=setup;composite.open(config,options,apply=True);confirm(engine,backend,config)
    record=composite.load(composite.directory(config)/'current.json');spec=record['binding']
    now=dt.datetime.now(dt.timezone.utc)
    doc=dict(schema='herdr.project-strip/1',binding_id=spec['binding_id'],project=spec['project'],origin=spec['origin'],revision=1,
        evidence=dict(observed_at=now.isoformat(),valid_until=(now+dt.timedelta(seconds=60)).isoformat(),reference='fixture'),
        plan=dict(id='p',version='v1',label='Plano fictício'),phase='Testes',item='Validação',state='running',current='Executando',
        next=dict(action='Conferir resultado',owner='owner',actor_kind='agent'))
    path=Path(spec['source']);path.parent.mkdir(parents=True);path.write_text(json.dumps(doc))
    first=composite.check(config)
    assert first['agent_hydrated'] is True and first['source_readable'] is True and first['ready'] is False
    observe=backend.panel_observe
    def with_frame(record):
        value=observe(record);value['frame']=dict(valid=True,data_unknown=False,source_sha256=snapshot(spec)['source_sha256'],rows=4,columns=100);return value
    backend.panel_observe=with_frame
    assert composite.check(config)['ready'] is True
    original_check=engine.check
    engine.check=lambda cfg: dict(original_check(cfg), participants_unverified=['supervisor'])
    assert composite.check(config)['ready'] is False
    engine.check=original_check
    backend.members[-1]['agent_status']='working'
    active=composite.check(config)
    assert active['agent_hydrated'] is True and active['agent_settled'] is False and active['ready'] is True
    doc['origin']=dict(doc['origin'],session_ref='0'*64);path.write_text(json.dumps(doc))
    wrong=composite.check(config)
    assert wrong['ready'] is False and wrong['data_unknown'] is True


def test_native_rpc_never_accepts_existing_tab_replacement(setup,monkeypatch):
    import _herdr_project_presentation_runtime as runtime
    from types import SimpleNamespace
    composite,engine,backend,config,options=setup
    backend.runtime=SimpleNamespace(route=dict(socket='/fake/socket',config='',session=''))
    native=runtime.NativePanels(backend)
    monkeypatch.setattr(runtime.socket,'socket',lambda *args:pytest.fail('must not connect'))
    with pytest.raises(role.KnownRefusal,match='only_new_tab'):
        native.rpc('layout.apply',dict(tab_id='existing-tab',focus=False,root=dict(type='pane')))


def test_lost_panel_receipt_not_reported_as_unmanaged_or_recreated(setup):
    composite,engine,backend,config,options=setup;composite.open(config,options,apply=True)
    (composite.directory(config)/'current.json').unlink()
    assert composite.check(config)['panel_status']=='unknown_receipt_missing'
    with pytest.raises(role.Refused,match='panel_state_lost'):composite.open(config,apply=True)
    assert backend.effects==['split','start','enqueue','panel_launch','panel_move']


@pytest.mark.parametrize('refusal',['guard','enqueue','split'])
def test_proved_parent_refusal_remains_resumable(setup,refusal):
    composite,engine,backend,config,options=setup
    if refusal=='guard':backend.guard_code=2
    else:
        method=getattr(backend,refusal)
        def refuse(*args):raise role.KnownRefusal('fixture_before_effect')
        setattr(backend,refusal,refuse)
    with pytest.raises(role.KnownRefusal):composite.open(config,options,apply=True)
    record=composite.load(composite.directory(config)/'current.json')
    assert record['phase'] in ('prepared','parent_pending')
    backend.guard_code=0
    if refusal!='guard':setattr(backend,refusal,method)
    composite.open(config,options,apply=True)
    assert backend.effects==['split','start','enqueue','panel_launch','panel_move']


def test_attached_anchor_moved_refuses_before_process_observation(setup):
    from types import SimpleNamespace
    from _herdr_project_presentation_runtime import NativePanels
    composite,engine,backend,config,options=setup
    old=dict(backend.get('owner'));new=dict(old,tab_id='another-tab')
    pane=dict(pane_id='panel',terminal_id='t-panel',workspace_id='wLab',tab_id=old['tab_id'],agent=None)
    def read(*args):
        if args[:2]==('pane','get'):return dict(pane=new if args[2]==old['pane_id'] else pane)
        pytest.fail('process read before anchor validation')
    backend.runtime=SimpleNamespace(read=read)
    native=NativePanels(backend)
    with pytest.raises(role.Refused,match='panel_anchor_changed'):
        native.panel_observe(dict(phase='attached',pane=pane,anchor=old))


def test_geometry_accepts_real_pane_shape_without_agent_name(setup):
    from types import SimpleNamespace
    from _herdr_project_presentation_runtime import NativePanels
    composite,engine,backend,config,options=setup
    owner=backend.get('owner');pane=dict(owner,scroll=dict(viewport_rows=50));pane.pop('name')
    backend.runtime=SimpleNamespace(read=lambda *args:dict(pane=pane))
    ratio,height=NativePanels(backend).geometry(owner)
    assert height==50 and 0<ratio<1


def test_rehydrate_known_refusal_resumes_same_new_parent_without_new_panel(setup):
    from test_project_cerebro import confirm
    composite,engine,backend,config,options=setup
    composite.open(config,options,apply=True);confirm(engine,backend,config)
    previous=composite.load(composite.directory(config)/'current.json')
    Path(config['instructions']).write_text('Ficha versão 0.2\nAtualização.\n')
    original=backend.enqueue
    def refuse(*args):raise role.KnownRefusal('fixture_worker_unavailable')
    backend.enqueue=refuse
    with pytest.raises(role.KnownRefusal):composite.open(config,options,apply=True,rehydrate=True)
    parent=engine._current_record(engine._directory(config))
    pending=composite.load(composite.directory(config)/'current.json')
    assert pending['phase']=='parent_update_pending' and pending['parent_latest_operation']==parent['id']
    assert parent['id']!=previous['parent_latest_operation']
    backend.enqueue=original;composite.open(config,options,apply=True,rehydrate=True)
    updated=composite.load(composite.directory(config)/'current.json')
    assert updated['pane']==previous['pane'] and updated['phase']=='attached'
    assert updated['parent_latest_operation']==parent['id']
    assert backend.effects==['split','start','enqueue','panel_launch','panel_move','enqueue']


def test_crash_after_parent_update_keeps_intent_without_replay(setup):
    from test_project_cerebro import confirm
    composite,engine,backend,config,options=setup
    composite.open(config,options,apply=True);confirm(engine,backend,config)
    Path(config['instructions']).write_text('Ficha versão 0.2\nAtualização.\n')
    original=engine.open
    def crash(*args,**kwargs):
        original(*args,**kwargs);raise SystemExit('simulated loss of return')
    engine.open=crash
    with pytest.raises(SystemExit):composite.open(config,options,apply=True,rehydrate=True)
    assert composite.load(composite.directory(config)/'current.json')['phase']=='parent_update_intent'
    effects=list(backend.effects);engine.open=original
    assert composite.open(config,options,apply=True,rehydrate=True)['code']=='unknown'
    assert backend.effects==effects


def test_known_refusal_without_parent_operation_proof_cannot_adopt_current(setup):
    composite,engine,backend,config,options=setup;original=engine.open
    def unbound(*args,**kwargs):
        original(*args,**kwargs)
        raise role.KnownRefusal('unbound_exception_after_return')
    engine.open=unbound
    with pytest.raises(role.OutcomeUnknown):composite.open(config,options,apply=True)
    effects=list(backend.effects);engine.open=original
    assert composite.open(config,options,apply=True)['code']=='unknown'
    assert backend.effects==effects


def test_cli_check_routes_lost_child_journal_to_unknown(setup,monkeypatch,capsys):
    import runpy
    composite,engine,backend,config,options=setup;composite.open(config,options,apply=True)
    (composite.directory(config)/'current.json').unlink()
    cli=runpy.run_path(str(Path(__file__).resolve().parents[1]/'bin/herdr-project-cerebro'))
    main=cli['main']
    monkeypatch.setitem(main.__globals__,'Backend',lambda route:backend)
    monkeypatch.setitem(main.__globals__,'Engine',lambda *args:engine)
    monkeypatch.setitem(main.__globals__,'NativePanels',lambda backend:backend)
    monkeypatch.setitem(main.__globals__,'Composite',lambda *args:composite)
    assert main(['--route','{}','check','--root',config['root'],'--space',config['space']])==0
    assert json.loads(capsys.readouterr().out)['panel_status']=='unknown_receipt_missing'


@pytest.mark.parametrize('stage',['actor','started','refresh','fresh_after_split'])
def test_parent_read_refusal_is_typed_and_resumable(setup,stage):
    from _herdr_message_ledger import MessageError
    composite,engine,backend,config,options=setup
    original_open=engine.open
    def fail_read(*args,**kwargs):
        if stage in ('actor','fresh_after_split'):
            obj=backend;name='actor';target=1 if stage=='actor' else 3
        elif stage=='started':obj=backend;name='started';target=1
        else:obj=engine;name='_refresh';target=1
        original=getattr(obj,name);count=0
        def once(*args,**kwargs):
            nonlocal count
            count+=1
            if count==target:raise MessageError('fixture_read_unavailable')
            return original(*args,**kwargs)
        setattr(obj,name,once)
        try:return original_open(*args,**kwargs)
        finally:setattr(obj,name,original)
    engine.open=fail_read
    with pytest.raises(role.KnownRefusal):composite.open(config,options,apply=True)
    phase=composite.load(composite.directory(config)/'current.json')['phase']
    assert phase in ('prepared','parent_pending')
    engine.open=original_open;composite.open(config,options,apply=True)
    assert backend.effects==['split','start','enqueue','panel_launch','panel_move']


@pytest.mark.parametrize('stage',['actor','queued_refresh','new_refresh'])
def test_rehydration_read_refusal_preserves_known_parent_and_panel(setup,stage):
    from _herdr_message_ledger import MessageError
    from test_project_cerebro import confirm
    composite,engine,backend,config,options=setup
    composite.open(config,options,apply=True);confirm(engine,backend,config)
    before=composite.load(composite.directory(config)/'current.json')
    Path(config['instructions']).write_text('Ficha versão 0.2\nAtualizada.\n')
    original_open=engine.open
    def fail_read(*args,**kwargs):
        obj,name=(backend,'actor') if stage=='actor' else (engine,'_refresh')
        original=getattr(obj,name);failed=False
        def once(*args,**kwargs):
            nonlocal failed
            match=stage!='new_refresh' or args[0]['phase']=='target_ready'
            if not failed and match:
                failed=True;raise MessageError('fixture_read_unavailable')
            return original(*args,**kwargs)
        setattr(obj,name,once)
        try:return original_open(*args,**kwargs)
        finally:setattr(obj,name,original)
    engine.open=fail_read
    with pytest.raises(role.KnownRefusal):composite.open(config,options,apply=True,rehydrate=True)
    pending=composite.load(composite.directory(config)/'current.json')
    assert pending['phase'] in ('attached','parent_update_pending') and pending['pane']==before['pane']
    engine.open=original_open;composite.open(config,options,apply=True,rehydrate=True)
    after=composite.load(composite.directory(config)/'current.json')
    assert after['phase']=='attached' and after['pane']==before['pane']
    assert backend.effects==['split','start','enqueue','panel_launch','panel_move','enqueue']
