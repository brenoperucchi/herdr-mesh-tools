"""Project brain opening uses fictitious HOME, Herdr, files and identities only."""
from pathlib import Path
import hashlib
import os
import pytest
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'bin'))
import _herdr_project_cerebro as role


@pytest.fixture
def source(tmp_path):
    path=tmp_path/'instructions.txt'
    path.write_text('PAPEL CÉREBRO POR PROJETO — versão 0.1\nSomente hidratação fictícia.\n')
    return path


def test_source_read_uses_current_file_version_hash_and_realpath(source):
    first=role.read_source(str(source))
    assert first['path']==str(source.resolve())
    assert first['version']=='0.1'
    assert first['sha256']==hashlib.sha256(source.read_bytes()).hexdigest()
    source.write_text('PAPEL CÉREBRO POR PROJETO — versão 0.2\nNova ficha fictícia.\n')
    second=role.read_source(str(source))
    assert second['version']=='0.2' and second['sha256']!=first['sha256']


def test_same_bytes_replaced_during_hydration_are_detected(source):
    before=role.read_source(str(source))
    replacement=source.with_name('replacement');replacement.write_bytes(source.read_bytes())
    os.replace(replacement,source)
    with pytest.raises(role.Refused,match='source_changed'):role.same_source(before)


@pytest.mark.parametrize('case',['missing','symlink','oversized','no_version','bad_utf8'])
def test_invalid_instruction_source_refuses(source,case):
    if case=='missing':source.unlink()
    elif case=='symlink':
        other=source.with_name('other');other.write_bytes(source.read_bytes())
        source.unlink();source.symlink_to(other)
    elif case=='oversized':source.write_bytes(b'x'*65537)
    elif case=='no_version':source.write_text('No version\n')
    else:source.write_bytes(b'\xff\xfe')
    with pytest.raises(role.Refused):role.read_source(str(source))


def test_plan_does_not_prove_actor_or_write_state(tmp_path, source):
    engine = role.Engine(None, tmp_path/'state')
    result = engine.plan(dict(project='lab', root=str(source.parent), space='lab',
                             executor='owner', supervisor='supervisor', name='lab-cerebro',
                             instructions=str(source), model='model', effort='medium'))
    assert result['code']=='plan_only'
    assert not (tmp_path/'state').exists()

import copy
from contextlib import nullcontext


class FakeBackend:
    scope = 'f'*64
    route = dict(socket='/fake/socket', config='', session='')
    def __init__(self, root):
        self.root = str(root)
        def info(name, pane):
            return dict(name=name, agent='codex', pane_id=pane, terminal_id='term-'+pane,
                        workspace_id='wLab', tab_id='tab', cwd=self.root,
                        agent_status='idle', agent_session=dict(kind='id',source='herdr:codex',value='session-'+name))
        self.members = [info('owner','p1'),info('supervisor','p2')]
        self.caller = copy.deepcopy(self.members[0]); self.effects=[]
        self.guard_code=0; self.delivery='queued'; self.raise_effect=None
    def actor(self): return role.endpoint(self.caller)
    def registry(self, slug):
        assert slug=='lab'
        return dict(root=self.root,owner='owner',owner_cwd=self.root,protected=['lab-rev-1','lab-rev-2','lab-scout'])
    def get(self, name):
        found=[m for m in self.members if name in (m['name'],m['pane_id'])]
        if len(found)!=1:raise role.Refused('target_missing_or_duplicate')
        return copy.deepcopy(found[0])
    def agents(self):return copy.deepcopy(self.members)
    def process(self, info, root):return dict(pid=100, starttime='123',boot_id='fakeboot',executable='/fake/codex',argv_sha256='0'*64)
    def guard(self, info):return (self.guard_code==0 and info['agent_status'] in ('idle','done'), 'guard_refused')
    def project_root(self, cwd):return self.root if Path(cwd).is_relative_to(self.root) else cwd
    def split(self, owner, anchor, root):
        self.split_anchor=copy.deepcopy(anchor)
        self.effects.append('split')
        if self.raise_effect=='split':raise TimeoutError('fake lost split receipt')
        return dict(pane_id='p3',terminal_id='term-p3',workspace_id='wLab',tab_id=anchor['tab_id'],cwd=root)
    def start(self, pane, cfg):
        self.effects.append('start')
        info=dict(pane,name=cfg['name'],agent='codex',agent_status='idle',
                  agent_session=dict(kind='id',source='herdr:codex',value='native-new'))
        self.members.append(info)
        if self.raise_effect=='start':raise TimeoutError('fake lost start receipt')
        return copy.deepcopy(info)
    def started(self, record):return self.get(record['config']['name'])
    def enqueue(self, record, wire):
        self.effects.append('enqueue');self.wire=wire
        if self.raise_effect=='enqueue':raise TimeoutError('fake lost queue receipt')
        return dict(code='queued',id='fake-message-'+record['id'])
    def message_status(self, record):return self.delivery


@pytest.fixture
def harness(tmp_path, source, monkeypatch):
    home=tmp_path/'home';home.mkdir();monkeypatch.setenv('HOME',str(home))
    backend=FakeBackend(source.parent)
    config=dict(project='lab',root=str(source.parent),space='lab',executor='owner',
                supervisor='supervisor',name='explicit-role',instructions=str(source),model='test-model',effort='medium')
    engine=role.Engine(backend,home/'state')
    return engine,backend,config


def confirm(engine, backend, config):
    record=engine._load(config['root'],config['space'])
    backend.caller=backend.get(config['name'])
    result=engine.ack(config['root'],config['space'],record['id'],record['source']['sha256'])
    assert result['code']=='hydration_recorded'
    backend.caller=backend.get('owner');backend.delivery='submitted'
    return record


def test_open_ack_and_repeat_do_not_duplicate_or_start_business_work(harness):
    engine, backend, config=harness
    queued=engine.open(config,apply=True)
    assert queued['code']=='queued' and not queued['confirmed']
    assert backend.effects==['split','start','enqueue']
    assert engine.check(config)['confirmed'] is False
    assert 'não crie nem retome goal' in backend.wire
    assert config['instructions'] in backend.wire
    record=confirm(engine,backend,config)
    assert engine.check(config)['confirmed'] is True
    assert engine.open(config,apply=True)['code']=='already_hydrated'
    assert backend.effects==['split','start','enqueue']
    for p in engine.state.rglob('*'):
        assert p.stat().st_mode & 0o077==0
    assert Path(record['ack']).stat().st_mode & 0o077==0


def test_current_source_update_requires_new_explicit_hydration_same_pane(harness,source):
    engine,backend,config=harness
    engine.open(config,apply=True);old=confirm(engine,backend,config)
    source.write_text('Ficha versão 0.2\nOutra instrução, sem nova autoridade.\n')
    assert engine.check(config)['source_is_current'] is False
    with pytest.raises(role.Refused,match='explicit_rehydrate'):engine.open(config,apply=True)
    queued=engine.open(config,apply=True,rehydrate=True)
    assert queued['code']=='queued' and queued['operation']!=old['id']
    assert backend.effects==['split','start','enqueue','enqueue']
    assert 'versão 0.2' in backend.wire


@pytest.mark.parametrize('effect',['split','start','enqueue'])
def test_lost_effect_receipt_is_unknown_and_cannot_be_replayed(harness,effect):
    engine,backend,config=harness;backend.raise_effect=effect
    with pytest.raises(role.OutcomeUnknown):engine.open(config,apply=True)
    effects=list(backend.effects)
    result=engine.open(config,apply=True)
    assert result['code']=='unknown' and result['retry'] is False
    assert backend.effects==effects
    alternate=dict(config,name='another-role',project='other')
    with pytest.raises(role.Refused,match='binding_diverged'):engine.open(alternate,apply=True)
    assert backend.effects==effects


def test_unproved_caller_refuses_before_any_state_creation(harness):
    engine,backend,config=harness
    def refuse():raise role.Refused('identity_unproven')
    backend.actor=refuse
    with pytest.raises(role.Refused,match='identity_unproven'):engine.open(config,apply=True)
    assert not engine.state.exists() and backend.effects==[]


def test_supervisor_name_is_not_authority(harness):
    engine,backend,config=harness;backend.caller=backend.get('supervisor')
    with pytest.raises(role.Refused,match='registered_coordinator'):engine.open(config,apply=True)
    assert not engine.state.exists() and backend.effects==[]


def test_unmanaged_existing_target_is_preserved(harness):
    engine,backend,config=harness
    info=backend.get('supervisor');info['name']=config['name'];backend.members.append(info)
    before=copy.deepcopy(backend.members)
    with pytest.raises(role.Refused,match='without_binding'):engine.open(config,apply=True)
    assert backend.members==before and backend.effects==[]


@pytest.mark.parametrize('code',[1,2,3,4])
def test_busy_draft_dialog_or_unreadable_never_enqueues(harness,code):
    engine,backend,config=harness;backend.guard_code=code
    with pytest.raises(role.Refused,match='guard_refused'):engine.open(config,apply=True)
    assert backend.effects==['split','start']


def test_target_session_replaced_refuses_ack_and_does_not_confirm(harness):
    engine,backend,config=harness;engine.open(config,apply=True)
    record=engine._load(config['root'],config['space'])
    backend.members[-1]['agent_session']['value']='another'
    backend.caller=backend.get(config['name'])
    with pytest.raises(role.Refused,match='ack_identity'):engine.ack(config['root'],config['space'],record['id'],record['source']['sha256'])
    backend.caller=backend.get('owner')
    with pytest.raises(role.Refused,match='target_changed'):engine.check(config)


def test_source_changed_after_start_never_enqueues(harness,source):
    engine,backend,config=harness;start=backend.start
    def changing(pane,cfg):
        result=start(pane,cfg);source.write_text('Ficha versão 0.2\nTrocada durante abertura.\n');return result
    backend.start=changing
    with pytest.raises(role.Refused,match='source_changed'):engine.open(config,apply=True)
    assert backend.effects==['split','start']


def test_ack_requires_actual_target_and_current_hash(harness):
    engine,backend,config=harness;engine.open(config,apply=True)
    record=engine._load(config['root'],config['space'])
    with pytest.raises(role.Refused,match='ack_identity'):engine.ack(config['root'],config['space'],record['id'],record['source']['sha256'])
    backend.caller=backend.get(config['name'])
    with pytest.raises(role.Refused,match='ack_source'):engine.ack(config['root'],config['space'],record['id'],'f'*64)
    assert not Path(record['ack']).exists()


def test_submitted_without_ack_and_ack_without_delivery_are_not_confirmation(harness):
    engine,backend,config=harness;engine.open(config,apply=True)
    backend.delivery='submitted';assert engine.check(config)['confirmed'] is False
    confirm(engine,backend,config);backend.delivery='unknown'
    assert engine.check(config)['confirmed'] is False


def test_private_state_symlink_refuses_without_overwriting(harness,tmp_path):
    engine,backend,config=harness
    victim=tmp_path/'victim';victim.mkdir();victim.chmod(0o700)
    engine.state.symlink_to(victim,target_is_directory=True)
    with pytest.raises(role.Refused,match='unsafe_state_parent'):engine.open(config,apply=True)
    assert not list(victim.iterdir()) and backend.effects==[]


def test_source_group_writable_refused(source):
    source.chmod(0o664)
    with pytest.raises(role.Refused,match='unsafe_instruction'):role.read_source(str(source))


def test_check_is_readonly_and_stale_source_is_not_current_confirmation(harness,source):
    engine,backend,config=harness;engine.open(config,apply=True);confirm(engine,backend,config)
    before={str(p):p.stat().st_mtime_ns for p in engine.state.rglob('*')}
    source.write_text('Ficha versão 0.2\nAtualizada.\n')
    result=engine.check(config)
    assert result['operation_confirmed'] is True and result['confirmed'] is False
    assert before=={str(p):p.stat().st_mtime_ns for p in engine.state.rglob('*')}


def test_sessionless_start_seed_only_once_then_bind_native_session(harness):
    engine,backend,config=harness;start=backend.start
    def sessionless(pane,cfg):
        start(pane,cfg);backend.members[-1].pop('agent_session');return copy.deepcopy(backend.members[-1])
    backend.start=sessionless
    def seed(record):backend.effects.append('seed')
    def started(record):return backend.get(config['name'])
    backend.seed=seed;backend.started=started
    first=engine.open(config,apply=True)
    assert first['code']=='started_unconfirmed'
    assert backend.effects==['split','start','seed']
    assert engine.open(config,apply=True)['code']=='started_unconfirmed'
    backend.members[-1]['agent_session']=dict(kind='id',source='herdr:codex',value='new-native')
    queued=engine.open(config,apply=True)
    assert queued['code']=='queued' and queued['operation']==first['operation']
    assert backend.effects==['split','start','seed','enqueue']
    confirm(engine,backend,config)
    assert engine.check(config)['confirmed'] is True


def test_seed_unknown_never_repeated(harness):
    engine,backend,config=harness;start=backend.start
    def sessionless(pane,cfg):
        start(pane,cfg);backend.members[-1].pop('agent_session');return copy.deepcopy(backend.members[-1])
    backend.start=sessionless
    def seed(record):backend.effects.append('seed');raise TimeoutError('fake seed timeout')
    backend.seed=seed
    with pytest.raises(role.OutcomeUnknown):engine.open(config,apply=True)
    assert engine.open(config,apply=True)['code']=='unknown'
    assert backend.effects==['split','start','seed']


def test_ack_may_race_with_enqueue_receipt_without_false_delivery_confirmation(harness):
    engine,backend,config=harness;enqueue=backend.enqueue
    def early_ack(record,wire):
        backend.caller=backend.get(config['name'])
        engine.ack(config['root'],config['space'],record['id'],record['source']['sha256'])
        backend.caller=backend.get('owner')
        return enqueue(record,wire)
    backend.enqueue=early_ack
    engine.open(config,apply=True)
    status=engine.check(config)
    assert status['ack_matches_operation'] is True and status['confirmed'] is False


def test_duplicate_session_never_acknowledged(harness):
    engine,backend,config=harness;engine.open(config,apply=True)
    duplicate=copy.deepcopy(backend.members[-1]);duplicate['name']='intruder';duplicate['pane_id']='p9'
    backend.members.append(duplicate)
    backend.caller=backend.get(config['name']);record=engine._load(config['root'],config['space'])
    with pytest.raises(role.Refused,match='duplicate_target'):
        engine.ack(config['root'],config['space'],record['id'],record['source']['sha256'])


def test_existing_responsibilities_cannot_be_replaced(harness):
    engine,backend,config=harness
    for name in ('owner','supervisor','lab-rev-1','lab-rev-2','lab-scout'):
        with pytest.raises(role.Refused,match='existing_responsibility'):
            engine.open(dict(config,name=name),apply=True)
    assert backend.effects==[]


def test_runtime_reuses_canonical_send_with_frozen_target_and_no_goal(harness,monkeypatch):
    from _herdr_project_cerebro_runtime import Backend
    from types import SimpleNamespace
    engine,backend,config=harness;engine.open(config,apply=True)
    record=engine._load(config['root'],config['space'])
    native=Backend.__new__(Backend)
    native.scope, native.route=backend.scope, backend.route
    native.actor=backend.actor
    native.runtime=SimpleNamespace(caller=backend.actor,get=backend.get,
        guard=backend.guard,reservation=lambda info:nullcontext())
    native._ledger=lambda:nullcontext('fake-ledger')
    calls=[]
    def execute(args,db,pinned,caller):
        assert db=='fake-ledger' and args.notice is True and args.command=='send'
        assert args.key=='project-cerebro:'+record['id']
        assert same_endpoint_for_test(pinned.get(args.target),record['target'])
        assert Path(args.file).read_text()=='Hydration only'
        backend.members[-1]['terminal_id']='changed'
        with pytest.raises(Exception,match='target_changed'):pinned.get(args.target)
        calls.append(args)
        return dict(code='queued',id='queued-id')
    native.message=SimpleNamespace(execute=execute)
    assert native.enqueue(record,'Hydration only')['code']=='queued'
    assert len(calls)==1


def same_endpoint_for_test(a,b):return role.endpoint(a)==role.endpoint(b)


def test_runtime_seed_refuses_draft_before_any_prompt(harness,monkeypatch):
    from _herdr_project_cerebro_runtime import Backend
    from types import SimpleNamespace
    engine,backend,config=harness
    info=backend.get('supervisor');info.pop('agent_session')
    record=dict(created=__import__('time').time(),started=info,binding=dict(owner=backend.actor()))
    native=Backend.__new__(Backend)
    native.runtime=SimpleNamespace(reservation=lambda info:nullcontext(),
        read=lambda *args:pytest.fail('must not send prompt'))
    native.started=lambda record:info
    native.guard=lambda info:(False,'guard_refused')
    with pytest.raises(role.Refused,match='guard_refused'):native.seed(record)


def test_runtime_initial_process_requires_no_daemon(harness,monkeypatch):
    import _herdr_project_cerebro_runtime as runtime
    native=runtime.Backend.__new__(runtime.Backend)
    native.runtime=type('R',(),{'read':lambda *args:dict(process_info=dict(pane_id='p3',
        foreground_processes=[dict(name='codex',pid=123,argv=['codex'],cwd='/fake/root')]))})()
    monkeypatch.setattr(runtime,'process_observation',lambda pid:dict(start='42',argv=['codex']))
    with pytest.raises(role.Refused,match='direct_initial'):native.process(dict(pane_id='p3'),'/fake/root')


def test_lost_current_pointer_never_allows_new_target(harness):
    engine,backend,config=harness;engine.open(config,apply=True)
    (engine._directory(config)/'current.json').unlink()
    effects=list(backend.effects)
    with pytest.raises(role.Refused,match='state_lost'):
        engine.open(dict(config,name='other-role',project='other'),apply=True)
    assert backend.effects==effects


def test_supervisor_and_executor_restart_allow_explicit_rehydration(harness,source):
    engine,backend,config=harness;engine.open(config,apply=True);confirm(engine,backend,config)
    backend.members[1]['agent_session']['value']='new-supervisor-session'
    backend.members[0]['agent_session']['value']='new-owner-session'
    backend.caller=backend.get('owner')
    assert engine.check(config)['confirmed'] is True
    source.write_text('Ficha versão 0.2\nOutra versão.\n')
    assert engine.open(config,apply=True,rehydrate=True)['code']=='queued'
    assert backend.effects==['split','start','enqueue','enqueue']


def test_known_refusal_before_enqueue_can_resume_without_restarting(harness):
    engine,backend,config=harness;enqueue=backend.enqueue
    def unavailable(record,wire):raise role.KnownRefusal('worker_unavailable')
    backend.enqueue=unavailable
    with pytest.raises(role.KnownRefusal,match='worker_unavailable'):engine.open(config,apply=True)
    backend.enqueue=enqueue
    assert engine.open(config,apply=True)['code']=='queued'
    assert backend.effects==['split','start','enqueue']


def test_executor_anchor_uses_its_tab_without_changing_authority(harness):
    engine,backend,config=harness
    executor=backend.get('supervisor');executor.update(name='worker',pane_id='pWorker',tab_id='worker-tab')
    backend.members.append(executor);config=dict(config,executor='worker')
    engine.open(config,apply=True)
    assert backend.split_anchor['name']=='worker' and backend.split_anchor['tab_id']=='worker-tab'
    assert backend.get(config['name'])['tab_id']=='worker-tab'
    assert backend.actor()['name']=='owner'


def test_registered_coordinator_subdirectory_is_distinct_from_root(harness,tmp_path):
    engine,backend,config=harness
    cwd=tmp_path/'agents'/'pedro';cwd.mkdir(parents=True)
    backend.members[0]['cwd']=str(cwd);backend.caller=backend.get('owner')
    registry=backend.registry
    backend.registry=lambda slug:dict(registry(slug),owner_cwd=str(cwd))
    assert engine.open(config,apply=True)['code']=='queued'
    assert backend.get(config['name'])['cwd']==config['root']
    assert backend.get('owner')['cwd']==str(cwd)


def test_executor_in_other_repository_refused(harness,tmp_path):
    engine,backend,config=harness
    worker=backend.get('supervisor');worker.update(name='worker',pane_id='other',cwd=str(tmp_path/'outside'))
    Path(worker['cwd']).mkdir();backend.members.append(worker)
    backend.project_root=lambda cwd:'/another/repository'
    with pytest.raises(role.Refused,match='executor_binding'):engine.open(dict(config,executor='worker'),apply=True)
    assert backend.effects==[]


def test_known_dialog_refusal_can_resume_after_user_clears_it(harness):
    engine,backend,config=harness;backend.guard_code=2
    with pytest.raises(role.KnownRefusal,match='guard_refused'):engine.open(config,apply=True)
    assert engine._load(config['root'],config['space'])['phase']=='started'
    backend.guard_code=0
    assert engine.open(config,apply=True)['code']=='queued'
    assert backend.effects==['split','start','enqueue']


def test_readonly_message_status_does_not_initialize_or_write_ledger(harness,monkeypatch):
    import _herdr_project_cerebro_runtime as runtime
    engine,backend,config=harness;engine.open(config,apply=True)
    directory=Path.home()/'.local/state/herdr-message'/backend.scope
    writer=runtime.Ledger(str(directory),backend.scope)
    record=engine._load(config['root'],config['space'])
    message=writer.send(backend.actor(),backend.get(config['name']),'fake','fake',
                        'project-cerebro:'+record['id'],requires_reply=False)
    record['message']=message['id']
    path=directory/'ledger.sqlite3'
    before=path.read_bytes();beforetime=path.stat().st_mtime_ns
    native=runtime.Backend.__new__(runtime.Backend);native.scope=backend.scope
    native.actor=backend.actor;native.registry=backend.registry;native.get=backend.get;native.project_root=backend.project_root
    import importlib.machinery, importlib.util
    loader=importlib.machinery.SourceFileLoader('readonly_message_test',str(Path(runtime.__file__).with_name('herdr-message')))
    native.message=importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name,loader));loader.exec_module(native.message)
    connect=runtime.sqlite3.connect;statements=[]
    def readonly_connect(database_url,**kwargs):
        assert database_url.endswith('?mode=ro') and kwargs.get('uri') is True
        db=connect(database_url,**kwargs);db.set_trace_callback(statements.append);return db
    monkeypatch.setattr(runtime.sqlite3,'connect',readonly_connect)
    monkeypatch.setattr(runtime.Ledger,'__init__',lambda *args:pytest.fail('no mutable Ledger initializer'))
    directory.chmod(0o500)
    try:assert native.message_status(record)=='queued'
    finally:directory.chmod(0o700)
    assert path.read_bytes()==before and path.stat().st_mtime_ns==beforetime
    assert not any('SELECT *' in s or 'body' in s.lower() for s in statements)
    assert not any(s.startswith(('INSERT','CREATE','UPDATE','BEGIN IMMEDIATE')) for s in statements)
    writer.db.close()


def test_readonly_status_missing_database_never_creates_state(harness):
    from _herdr_project_cerebro_runtime import Backend
    engine,backend,config=harness
    native=Backend.__new__(Backend);native.scope=backend.scope;native.actor=backend.actor
    with pytest.raises(FileNotFoundError):
        with native._readonly_ledger():pytest.fail('missing database accepted')
    assert not (Path.home()/'.local').exists()


def test_runtime_split_refuses_changed_executor_tab_before_effect(harness):
    from _herdr_project_cerebro_runtime import Backend
    engine,backend,config=harness
    owner=backend.actor();anchor=dict(role.endpoint(backend.get('supervisor')),tab_id='old-tab')
    native=Backend.__new__(Backend);native.actor=backend.actor;native.get=backend.get
    with pytest.raises(role.KnownRefusal,match='executor_anchor_changed'):
        native.split(owner,anchor,config['root'])
    assert backend.effects==[]


def test_readonly_ledger_scope_mismatch_refuses(harness):
    import _herdr_project_cerebro_runtime as runtime
    engine,backend,config=harness
    directory=Path.home()/'.local/state/herdr-message'/backend.scope
    with runtime.Ledger(str(directory),backend.scope) as writer:
        writer.db.execute("UPDATE meta SET value='different-route' WHERE key='scope'")
        native=runtime.Backend.__new__(runtime.Backend);native.scope=backend.scope
        with pytest.raises(role.Refused,match='scope_or_schema'):
            with native._readonly_ledger():pytest.fail('wrong scope accepted')


def test_missing_wal_sidecars_refused_without_recreation(harness):
    import _herdr_project_cerebro_runtime as runtime
    engine,backend,config=harness
    directory=Path.home()/'.local/state/herdr-message'/backend.scope
    with runtime.Ledger(str(directory),backend.scope):pass
    before={p.name for p in directory.iterdir()}
    native=runtime.Backend.__new__(runtime.Backend);native.scope=backend.scope
    with pytest.raises(FileNotFoundError):
        with native._readonly_ledger():pytest.fail('missing sidecars accepted')
    assert {p.name for p in directory.iterdir()}==before


def test_session_pin_survives_refusal_before_enqueue(harness):
    engine,backend,config=harness;backend.guard_code=2
    with pytest.raises(role.KnownRefusal):engine.open(config,apply=True)
    backend.members[-1]['agent_session']['value']='different-session-same-process';backend.guard_code=0
    with pytest.raises(role.Refused,match='started_session_changed'):engine.open(config,apply=True)
    assert backend.effects==['split','start']


def test_first_native_session_is_pinned_even_when_guard_refuses(harness):
    engine,backend,config=harness;start=backend.start
    def sessionless(pane,cfg):
        start(pane,cfg);backend.members[-1].pop('agent_session');return copy.deepcopy(backend.members[-1])
    backend.start=sessionless;backend.seed=lambda record:backend.effects.append('seed')
    engine.open(config,apply=True)
    backend.members[-1]['agent_session']=dict(kind='id',source='herdr:codex',value='first-native')
    backend.guard_code=2
    with pytest.raises(role.KnownRefusal):engine.open(config,apply=True)
    backend.members[-1]['agent_session']['value']='second-native';backend.guard_code=0
    with pytest.raises(role.Refused,match='started_session_changed'):engine.open(config,apply=True)
    assert backend.effects==['split','start','seed']


def test_current_operation_id_is_validated_before_path_use(harness):
    engine,backend,config=harness;engine.open(config,apply=True)
    current=engine._directory(config)/'current.json';record=role.read_private(current)
    record['id']='../../outside';role.write_private(current,record)
    with pytest.raises(role.Refused,match='invalid_receipt'):engine.open(config,apply=True)


def test_launch_model_cannot_be_an_option(harness):
    engine,backend,config=harness
    with pytest.raises(role.Refused,match='binding_field'):
        engine.open(dict(config,model='--dangerously-bypass-approvals-and-sandbox'),apply=True)
    assert not engine.state.exists()


def test_real_metadata_adapter_accepts_fresh_registered_owner_without_impersonation(harness,source):
    import _herdr_project_cerebro_runtime as runtime
    engine,backend,config=harness;engine.open(config,apply=True);record=confirm(engine,backend,config)
    directory=Path.home()/'.local/state/herdr-message'/backend.scope
    with runtime.Ledger(str(directory),backend.scope) as writer:
        message=writer.send(record['binding']['owner'],record['target'],'hydration','private fake body',
                            'project-cerebro:'+record['id'],requires_reply=False)
        writer.db.execute("UPDATE messages SET transport='submitted' WHERE id=?",(message['id'],))
        record['message']=message['id']
        folder=engine._directory(config)
        role.write_private(folder/'current.json',record)
        role.write_private(folder/('op-'+record['id']+'.json'),record)
        native=runtime.Backend.__new__(runtime.Backend);native.scope=backend.scope
        native.actor=backend.actor;native.registry=backend.registry;native.get=backend.get;native.project_root=backend.project_root
        backend.message_status=native.message_status
        historical=writer.get(message['id'])['sender']
        backend.members[0]['agent_session']['value']='fresh-owner-session';backend.caller=backend.get('owner')
        assert engine.check(config)['confirmed'] is True
        assert writer.get(message['id'])['sender']==historical
        wrong=writer.send(historical,record['target'],'other','other body','other-key',requires_reply=False)
        with pytest.raises(role.Refused,match='does_not_match'):
            native.message_status(dict(record,message=wrong['id']))
        backend.caller=backend.get('supervisor')
        with pytest.raises(role.Refused,match='registered_coordinator'):native.message_status(record)
        backend.caller=backend.get('owner')
        source.write_text('Ficha versão 0.2\nAtualizada.\n')
        assert engine.open(config,apply=True,rehydrate=True)['code']=='queued'
        assert backend.effects==['split','start','enqueue','enqueue']
        assert writer.get(message['id'])['sender']==historical


@pytest.mark.parametrize('method',['split','start','seed'])
def test_native_precheck_failure_is_known_without_effect(harness,method):
    from _herdr_project_cerebro_runtime import Backend
    from _herdr_message_ledger import MessageError
    from types import SimpleNamespace
    engine,backend,config=harness
    native=Backend.__new__(Backend)
    def failing(*args):raise MessageError('herdr_read_failed')
    native.runtime=SimpleNamespace(read=lambda *args:pytest.fail('must not perform input'),reservation=lambda info:nullcontext())
    if method=='split':
        native.actor=failing
        args=(backend.actor(),dict(backend.actor(),tab_id='tab'),config['root'])
    elif method=='start':native.agents=failing;args=({},config)
    else:
        native.started=failing
        args=(dict(created=__import__('time').time(),started={}),)
    with pytest.raises(role.KnownRefusal,match='before_effect'):getattr(native,method)(*args)


@pytest.mark.parametrize('stage',['split','start','enqueue'])
def test_crash_before_receipt_cleanup_remains_unknown_without_replay(harness,stage):
    engine,backend,config=harness
    class SimulatedCrash(BaseException):pass
    def crash(*args):raise SimulatedCrash()
    setattr(backend,stage,crash)
    with pytest.raises(SimulatedCrash):engine.open(config,apply=True)
    effects=list(backend.effects)
    result=engine.open(config,apply=True)
    assert result['code']=='unknown' and result['retry'] is False
    assert backend.effects==effects


def prepare_seeded_sessionless(engine,backend,config):
    start=backend.start
    def sessionless(pane,cfg):
        start(pane,cfg);backend.members[-1].pop('agent_session');return copy.deepcopy(backend.members[-1])
    backend.start=sessionless;backend.seed=lambda record:backend.effects.append('seed')
    engine.open(config,apply=True)
    backend.members[-1]['agent_session']=dict(kind='id',source='herdr:codex',value='first-native')


def test_first_session_pin_survives_caller_observation_failure(harness):
    from _herdr_message_ledger import MessageError
    engine,backend,config=harness;prepare_seeded_sessionless(engine,backend,config)
    actor=backend.actor;started=backend.started;observed=[False]
    def seeing(record):observed[0]=True;return started(record)
    def failing_actor():
        if observed[0]:raise MessageError('herdr_read_failed')
        return actor()
    backend.started=seeing;backend.actor=failing_actor
    with pytest.raises(role.KnownRefusal,match='herdr_read_failed') as caught:engine.open(config,apply=True)
    assert isinstance(caught.value.__cause__,MessageError)
    assert caught.value.safe_phase=='seed_submitted'
    backend.actor=actor;backend.started=started
    backend.members[-1]['agent_session']['value']='second-native'
    with pytest.raises(role.Refused,match='started_session_changed'):engine.open(config,apply=True)
    assert backend.effects==['split','start','seed']


@pytest.mark.parametrize('failure',[OSError,BaseException])
def test_pin_commit_interruption_never_rolls_back_historical_session(harness,monkeypatch,failure):
    engine,backend,config=harness;prepare_seeded_sessionless(engine,backend,config)
    current=engine._directory(config)/'current.json';write=role.write_private
    def interrupted(path,value):
        if path==current and value.get('started',{}).get('agent_session',{}).get('value')=='first-native':
            raise failure('interruption before current publication')
        return write(path,value)
    monkeypatch.setattr(role,'write_private',interrupted)
    with pytest.raises(failure):engine.open(config,apply=True)
    monkeypatch.setattr(role,'write_private',write)
    current_value=role.read_private(current)
    history=engine._directory(config)/('op-'+current_value['id']+'.json')
    before=history.read_bytes()
    assert role.read_private(history)['started']['agent_session']['value']=='first-native'
    backend.members[-1]['agent_session']['value']='second-native'
    with pytest.raises(role.Refused,match='commit_incomplete'):engine.open(config,apply=True)
    assert history.read_bytes()==before and backend.effects==['split','start','seed']


def test_create_only_and_expected_operation_refuse_adoption_under_lock(harness):
    engine,backend,config=harness
    first=engine.open(config,apply=True)
    effects=list(backend.effects)
    with pytest.raises(role.Refused,match='existing_parent_not_adopted'):
        engine.open(config,apply=True,create_only=True)
    with pytest.raises(role.Refused,match='expected_parent_operation_changed'):
        engine.open(config,apply=True,expected_operation='00000000-0000-4000-8000-000000000001')
    assert backend.effects==effects
    assert engine.open(config,apply=True,expected_operation=first['operation'])['operation']==first['operation']


@pytest.mark.parametrize('role_index', [0, 1])
def test_reassigned_participant_name_never_inherits_existing_receipt(harness, role_index):
    import copy
    engine,backend,config=harness
    engine.open(config,apply=True);confirm(engine,backend,config)
    replaced=copy.deepcopy(backend.members[role_index])
    replaced['pane_id']='p-other';replaced['terminal_id']='term-other'
    replaced['agent_session']['value']='different-session'
    backend.members[role_index]=replaced
    if role_index==0:backend.caller=copy.deepcopy(replaced)
    with pytest.raises(role.Refused, match='receipt_not_owned|reassigned'):
        engine.check(config)
    effects=list(backend.effects)
    with pytest.raises(role.Refused):engine.open(config,apply=True)
    assert backend.effects==effects
    record=engine._current_record(engine._directory(config))
    backend.caller=backend.get(config['name'])
    with pytest.raises(role.Refused, match='reassigned'):
        engine.ack(config['root'],config['space'],record['id'],record['source']['sha256'])


@pytest.mark.parametrize('role_index,missing', [(0, 'owner'), (1, 'supervisor')])
def test_target_ack_records_unverified_absent_participant_without_implicit_authority(harness, role_index, missing):
    engine,backend,config=harness;engine.open(config,apply=True)
    record=engine._current_record(engine._directory(config))
    backend.caller=backend.get(config['name'])
    backend.members.pop(role_index)
    result=engine.ack(config['root'],config['space'],record['id'],record['source']['sha256'])
    assert result['code']=='hydration_recorded' and missing in result['participants_unverified']
    backend.delivery='submitted'
    status=engine.check(config)
    assert missing in status['participants_unverified']
    assert status['ack_matches_operation'] is True and status['confirmed'] is False
    assert status['operation_confirmed'] is False


def test_duplicate_participant_name_is_not_accepted_as_absence(harness):
    import copy
    engine,backend,config=harness;engine.open(config,apply=True)
    record=engine._current_record(engine._directory(config))
    duplicate=copy.deepcopy(backend.members[1]);duplicate['pane_id']='duplicate-pane'
    backend.members.append(duplicate);backend.caller=backend.get(config['name'])
    with pytest.raises(role.Refused, match='reassigned'):
        engine.ack(config['root'],config['space'],record['id'],record['source']['sha256'])


def test_target_ack_marks_unreadable_participant_without_weakening_target_proof(harness):
    from _herdr_message_ledger import MessageError
    engine,backend,config=harness;engine.open(config,apply=True)
    record=engine._current_record(engine._directory(config))
    backend.caller=backend.get(config['name']);get=backend.get
    def unreadable(name):
        if name == 'supervisor':raise MessageError('herdr_read_failed')
        return get(name)
    backend.get=unreadable
    result=engine.ack(config['root'],config['space'],record['id'],record['source']['sha256'])
    assert result['participants_unverified']==['supervisor']
    backend.delivery='submitted'
    status=engine.check(config)
    assert status['ack_matches_operation'] is True and status['operation_confirmed'] is False


def test_changed_auxiliary_kind_requires_new_continuity_before_confirmation(harness):
    engine,backend,config=harness;engine.open(config,apply=True)
    record=engine._current_record(engine._directory(config));backend.caller=backend.get(config['name'])
    backend.members[1]['agent']='claude'
    outcome=engine.ack(config['root'],config['space'],record['id'],record['source']['sha256'])
    assert outcome['participants_unverified']==['supervisor']
    backend.delivery='submitted'
    status=engine.check(config)
    assert status['ack_matches_operation'] is True and status['confirmed'] is False
