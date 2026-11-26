"""Deterministic regressions for the approved spaces wake policy."""
import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
import _herdr_wake_policy as policy


def observation(status='idle', declared='running'):
    return {'space': 'lastro-rust', 'kind': 'codex', 'binding': 'session-a', 'status': status,
            'state': declared, 'step': 'step-a', 'screen': 'screen-a',
            'current': 'Consolidar a revisão', 'next': 'Ler os pareceres',
            'name': 'lastro-rust-exec', 'paused': False, 'review': None}


def advance(obs, times, state=None):
    state = {} if state is None else state
    result = None
    for now in times:
        result = policy.observe(obs, state, now=now, monotonic=now, boot='boot-a',
                                settings=policy.defaults())
    return result, state


def test_idle_requires_more_than_ten_minutes():
    obs = observation()
    result, state = advance(obs, [0, 300, 600])
    assert result['action'] == 'wait'
    result, state = advance(obs, [900], state)
    assert result['action'] == 'touch'


def test_codex_unknown_needs_three_unchanged_intervals():
    obs = observation('unknown')
    result, state = advance(obs, [0, 300, 600])
    assert result['action'] == 'wait'
    result, state = advance(obs, [900], state)
    assert result['action'] == 'touch'
    obs['screen'] = 'changed'
    result, state = advance(obs, [1200], state)
    assert result['action'] == 'wait'


def test_working_and_human_never_touch():
    for obs in (observation('working'), observation(declared='human')):
        result, _ = advance(obs, [0, 300, 600, 900])
        assert result['action'] != 'touch'
    assert result['action'] == 'human'


def test_review_waits_one_full_cycle():
    obs = observation()
    obs['review'] = {'id': 'lastro-rust-174', 'digest': 'material',
                     'paths': ['/project/.herdr/review/174/r1/verdict.md']}
    result, state = advance(obs, [0])
    assert result['action'] == 'wait'
    result, _ = advance(obs, [300], state)
    assert result['action'] == 'touch' and result['kind'] == 'review'


def test_reboot_and_gap_reset_idle_evidence():
    obs = observation()
    _, state = advance(obs, [0, 300, 600])
    result = policy.observe(obs, state, now=900, monotonic=0, boot='boot-b', settings=policy.defaults())
    assert result['action'] == 'wait'
    result, _ = advance(obs, [4000], state)
    assert result['action'] == 'wait'


def test_guardian_pause_and_invalid_source():
    obs = observation(); obs['paused'] = True
    assert advance(obs, [0, 300, 900])[0]['action'] == 'wait'
    obs = observation(); obs['error'] = 'source_invalid'
    assert advance(obs, [0, 300, 900])[0]['action'] == 'wait'


def test_step_timestamp_does_not_change_incident():
    a = observation(); b = copy.deepcopy(a); b['updated_at'] = 'new timestamp'
    assert advance(a, [0, 300, 600, 900])[0]['incident'] == advance(b, [0, 300, 600, 900])[0]['incident']

import json
from contextlib import contextmanager
import datetime as dt
import pytest
from _herdr_message_ledger import MessageError
from _herdr_wake_store import Store, atomic
from _herdr_wake_engine import cycle
from _herdr_wake_view import project
from _herdr_wake_sources import schedule_state, read_json


@pytest.fixture(autouse=True)
def fake_home(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))


class FakeRuntime:
    def __init__(self):
        self.prompts = []
        self.notifications = []
        self.allowed = True
        self.exclusive = True
        self.outcome = ('submitted', None)
        self.crash = False
        self.busy_lock = False

    def exclusivity(self, *args):
        return {'clear': self.exclusive, 'reasons': [], 'sources_checked': 1}

    @contextmanager
    def reservation(self, info):
        if self.busy_lock:
            raise MessageError('reservation_busy')
        yield

    def validate_declaration(self, obs, registry):
        return True

    def prepare(self, info):
        return self.allowed, 'guard_refused' if not self.allowed else None, info

    def submit(self, target, text):
        self.prompts.append((target, text))
        if self.crash:
            raise KeyboardInterrupt()
        return self.outcome

    def notify(self, title, text):
        self.notifications.append((title, text))
        return 'submitted'


def run_ticks(tmp_path, times, *, runtime=None, obs=None, emit=False, settings=None):
    runtime = runtime or FakeRuntime()
    store = Store(tmp_path / ('live' if emit else 'dry'))
    obs = obs or observation()
    obs['endpoint'] = {'name': 'lastro-rust-exec'}
    cfg = policy.defaults()
    cfg.update(emit_enabled=True, pilot_start=1)
    cfg.update(settings or {})
    result = None
    for now in times:
        result = cycle(store, runtime, [obs], {}, [], cfg, emit=emit,
                       now=now, monotonic=now, boot='boot-a')
    return result, store, runtime


def test_dry_run_has_no_external_effects_and_separate_mode(tmp_path):
    result, store, runtime = run_ticks(tmp_path, [0, 300, 600, 900, 1500, 2100])
    assert not runtime.prompts and not runtime.notifications
    assert result['rows'][0]['action'] == 'escalate'
    assert read_json(store.directory / 'escalations.json')['itens'][0]['simulation'] is True
    with pytest.raises(ValueError, match='mode_changed'):
        store.load('emit')


@pytest.mark.parametrize('guard', [1, 2, 3, 4])
def test_all_guard_refusals_have_zero_prompts(tmp_path, guard):
    rt = FakeRuntime(); rt.allowed = False
    result, _, rt = run_ticks(tmp_path, [0, 300, 600, 900], runtime=rt, emit=True)
    assert not rt.prompts and result['rows'][0]['action'] == 'wait'


def test_two_confirmed_touches_then_one_escalation(tmp_path):
    result, store, rt = run_ticks(tmp_path, [0, 300, 600, 900, 1200, 1500, 1800, 2100, 2400], emit=True)
    assert len(rt.prompts) == 2 and len(rt.notifications) == 1
    assert len(read_json(store.directory / 'escalations.json')['itens']) == 1


def test_night_escalates_only_to_panel(tmp_path):
    # 03:15 UTC is 00:15 in Sao Paulo, inside the proposed night window.
    start = dt.datetime(2026, 11, 12, 3, 0, tzinfo=dt.timezone.utc).timestamp()
    result, store, rt = run_ticks(tmp_path, [start+t for t in (0, 300, 600, 900, 1500, 2100)],
                                  emit=True, settings={'pilot_start': start})
    assert len(rt.prompts) == 2 and not rt.notifications
    assert len(read_json(store.directory / 'escalations.json')['itens']) == 1


def test_crash_after_intent_never_replays(tmp_path):
    rt = FakeRuntime(); rt.crash = True
    with pytest.raises(KeyboardInterrupt):
        run_ticks(tmp_path, [0, 300, 600, 900], runtime=rt, emit=True)
    rt.crash = False
    result, store, rt = run_ticks(tmp_path, [1200], runtime=rt, emit=True)
    assert len(rt.prompts) == 1
    assert result['rows'][0]['reason'] == 'submission_unknown'
    assert read_json(store.directory / 'escalations.json')['itens'][0]['reason'] == 'submission_unknown'


def test_active_competitor_and_busy_physical_lock_block(tmp_path):
    rt = FakeRuntime(); rt.exclusive = False
    result, _, rt = run_ticks(tmp_path, [0, 300, 600, 900], runtime=rt, emit=True)
    assert not rt.prompts
    rt.exclusive = True; rt.busy_lock = True
    result, _, rt = run_ticks(tmp_path, [1200], runtime=rt, emit=True)
    assert not rt.prompts


def test_human_item_immediate_and_resolved_on_state_change(tmp_path):
    obs = observation(declared='human')
    result, store, rt = run_ticks(tmp_path, [0], obs=obs, emit=True)
    assert not rt.prompts
    assert len(read_json(store.directory / 'escalations.json')['itens']) == 1
    obs['state'] = 'running'
    run_ticks(tmp_path, [300], obs=obs, runtime=rt, emit=True)
    assert not read_json(store.directory / 'escalations.json')['itens']


def test_panel_health_updates_without_running_cycle(tmp_path):
    _, store, _ = run_ticks(tmp_path, [1000])
    assert project(store.directory, now=1100, boot='boot-a')['healthy']
    value = project(store.directory, now=1901, boot='boot-a')
    assert not value['healthy'] and value['itens'][0]['id'] == 'wake-cycle-unavailable'
    assert not project(store.directory, now=1100, boot='new-boot')['healthy']


def test_store_refuses_concurrent_cycle_and_preserves_state(tmp_path):
    store = Store(tmp_path / 'state')
    with store.lock():
        with pytest.raises(BlockingIOError):
            with Store(store.directory).lock():
                pytest.fail('second cycle acquired lock')


def native_line(kind, ident, value):
    if kind == 'use':
        item = {'type': 'tool_use', 'id': ident, 'name': value, 'input': {}}
    else:
        item = {'type': 'tool_result', 'tool_use_id': ident, 'content': value}
    return json.dumps({'message': {'content': [item]}}) + '\n'


def test_native_cron_loop_active_and_deleted(tmp_path):
    p = tmp_path / 'session.jsonl'
    data = native_line('use', 'a', 'CronCreate') + native_line('result', 'a', 'Scheduled recurring job job1 (Every 10 minutes).')
    p.write_text(data)
    assert not schedule_state(p)['clear']
    p.write_text(data + native_line('use', 'b', 'CronDelete') + native_line('result', 'b', 'Cancelled job job1.'))
    assert schedule_state(p)['clear']


def test_native_format_unknown_and_incomplete_are_not_clear(tmp_path):
    p = tmp_path / 'session.jsonl'
    p.write_text(native_line('use', 'a', 'CronCreate'))
    with pytest.raises(ValueError, match='pending'):
        schedule_state(p)
    p.write_text(native_line('use', 'a', 'CronNewFormat'))
    with pytest.raises(ValueError, match='format_unknown'):
        schedule_state(p)
    p.write_bytes(b'{')
    with pytest.raises(ValueError):
        schedule_state(p)


def test_immediate_manual_cycles_do_not_accelerate_idle(tmp_path):
    result, _, rt = run_ticks(tmp_path, [0, 1, 2, 3, 4, 5], emit=True)
    assert not rt.prompts and result['rows'][0]['action'] == 'wait'

from _herdr_wake_sources import latest_review, collect, load_policy
from _herdr_review_complement import manifest, digest as artifact_digest
from test_message_ledger import endpoint


@pytest.mark.parametrize('number', [174, 176, 177])
def test_replay_lastro_ready_reviews_use_verified_artifacts(tmp_path, number):
    root = tmp_path / 'project'
    folder = root / '.herdr/review' / f'lastro-rust-{number}'
    reviewers = {}
    for role in ('rev-1', 'rev-2'):
        name = 'lastro-rust-' + role
        directory = folder / name
        directory.mkdir(parents=True)
        (directory / 'request.md').write_text('synthetic frozen request')
        verdict = directory / 'verdict.md'; verdict.write_text('APPROVE\nação necessária: nenhuma')
        reviewers[name] = {'status': 'done', 'verdict_sha256': artifact_digest(verdict), 'verdict_bytes': verdict.stat().st_size}
    metadata = {'slug': 'lastro-rust', 'review_status': 'completa', 'reviewers': reviewers,
                'material_manifest': manifest(folder)}
    (folder / 'metrics.json').write_text(json.dumps(metadata))
    state = {'review_round': folder.name}
    ready = latest_review(root, 'lastro-rust', state)
    assert ready['id'] == folder.name and len(ready['paths']) == 2
    obs = observation(); obs['review'] = ready
    result, _, runtime = run_ticks(tmp_path, [0, 300], obs=obs, emit=True)
    assert len(runtime.prompts) == 1
    assert all(path in runtime.prompts[0][1] for path in ready['paths'])
    Path(ready['paths'][0]).write_text('changed')
    with pytest.raises(ValueError, match='artifact_unproven'):
        latest_review(root, 'lastro-rust', state)


def test_daily_brake_and_new_review_have_separate_incidents(tmp_path):
    result, store, rt = run_ticks(tmp_path, [0, 300, 600, 900], emit=True,
                                  settings={'daily_limit': 1})
    obs = observation(); obs['review'] = {'id': 'round2', 'digest': 'new', 'paths': ['/tmp/fixture']}
    result, _, rt = run_ticks(tmp_path, [1200, 1500], emit=True, runtime=rt, obs=obs,
                              settings={'daily_limit': 1})
    assert len(rt.prompts) == 1 and result['rows'][0]['reason'] == 'daily_brake'
    state = store.load('emit')
    assert {i['kind'] for i in state['incidents'].values()} == {'idle', 'review'}


def test_pilot_scope_and_expiry_never_emit(tmp_path):
    obs = observation(); obs['space'] = 'other'
    assert not run_ticks(tmp_path, [0, 300, 600, 900], obs=obs, emit=True)[2].prompts
    assert not run_ticks(tmp_path / 'expired', [200000, 200300, 200600, 200900], emit=True)[2].prompts


def test_state_change_at_final_guard_blocks_send(tmp_path):
    rt = FakeRuntime()
    rt.validate_declaration = lambda *args: False
    assert not run_ticks(tmp_path, [0, 300, 600, 900], runtime=rt, emit=True)[2].prompts


def test_unknown_receipt_is_retained_without_repeat(tmp_path):
    rt = FakeRuntime(); rt.outcome = ('unknown', 'timeout')
    result, store, rt = run_ticks(tmp_path, [0, 300, 600, 900, 1200, 1500], runtime=rt, emit=True)
    assert len(rt.prompts) == 1
    assert result['rows'][0]['reason'] == 'submission_unknown'


def test_process_cannot_acquire_lock_owned_by_other_process(tmp_path):
    import subprocess
    store = Store(tmp_path / 'state')
    script = ('import sys; from pathlib import Path; '
              'sys.path.insert(0, sys.argv[1]); from _herdr_wake_store import Store; '
              's=Store(sys.argv[2]); s.lock().__enter__()')
    with store.lock():
        result = subprocess.run([sys.executable, '-B', '-c', script, str(Path(__file__).resolve().parents[1] / 'bin'), str(store.directory)], capture_output=True)
    assert result.returncode != 0


def test_status_does_not_create_files_when_missing(tmp_path):
    folder = tmp_path / 'missing'
    result = project(folder, now=1000, boot='boot-a')
    assert not result['healthy'] and not folder.exists()


def test_symlink_source_and_corrupted_state_refuse(tmp_path):
    outside = tmp_path / 'data'; outside.write_text('{}')
    alias = tmp_path / 'alias'; alias.symlink_to(outside)
    with pytest.raises(OSError):
        read_json(alias)
    store = Store(tmp_path / 'state')
    (store.directory / 'state.json').write_text('{')
    with pytest.raises(ValueError):
        store.load('emit')


def test_policy_defaults_are_proposed_and_disabled(tmp_path):
    cfg = load_policy(None)
    assert (cfg['night_start'], cfg['night_end'], cfg['daily_limit'], cfg['review_seconds']) == (23, 7, 6, 300)
    assert cfg['emit_enabled'] is False
    p = tmp_path / 'policy.json'; p.write_text('{"emit_enabled":"yes"}')
    with pytest.raises(ValueError):
        load_policy(p)


def test_collect_uses_registry_and_observes_a_fresh_declared_state(tmp_path):
    source = tmp_path / 'estado.json'
    source.write_text(json.dumps({'plan': 'p', 'phase': 'f', 'item': 'i', 'state': 'running',
                                  'current': 'Ler', 'next': 'Consolidar', 'updated_at': '2026-01-01T00:00:00Z'}))
    registry = tmp_path / 'coordenacao.json'
    registry.write_text(json.dumps({'coordenador': 'coordenador', 'spaces': [
        {'space': 'sample', 'estado': str(source), 'agentes': [['exec', 'a', None]]}]}))
    ep = endpoint('a'); ep.update(agent_status='idle')
    class Runtime(FakeRuntime):
        def read(self, *args):
            assert args == ('agent', 'list')
            return {'agents': [ep]}
        def read_screen(self, info):
            return 'empty prompt'
        def project_root(self, cwd):
            return str(tmp_path / 'project')
    values, _, _ = collect(registry, Runtime())
    assert len(values) == 1 and values[0]['state'] == 'running'
    assert 'error' not in values[0] and values[0]['state_digest']
    source.write_text('{')
    assert collect(registry, Runtime())[0][0]['error']


def test_normal_cli_tick_and_status_use_only_fake_runtime(tmp_path, monkeypatch, capsys):
    import importlib.util
    from importlib.machinery import SourceFileLoader
    path = Path(__file__).resolve().parents[1] / 'bin/herdr-spaces-wake'
    loader = SourceFileLoader('wake_cli_test', str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    cli = importlib.util.module_from_spec(spec); loader.exec_module(cli)
    rt = FakeRuntime()
    monkeypatch.setattr(cli, 'WakeRuntime', lambda **kwargs: rt)
    monkeypatch.setattr(cli, 'collect', lambda *args: ([observation()], {}, []))
    folder = str(tmp_path / 'cli-state')
    assert cli.main(['--state-dir', folder, 'tick']) == 0
    assert json.loads(capsys.readouterr().out)['mode'] == 'dry-run'
    assert cli.main(['--state-dir', folder, 'status']) == 0
    assert json.loads(capsys.readouterr().out)['healthy']
    assert not rt.prompts


def test_native_schedule_duplicate_records_do_not_revive_deleted_job(tmp_path):
    p = tmp_path / 'session.jsonl'
    creation = native_line('use', 'a', 'CronCreate') + native_line('result', 'a', 'Scheduled recurring job job1 (Every 10 minutes).')
    deletion = native_line('use', 'b', 'CronDelete') + native_line('result', 'b', 'Cancelled job job1.')
    p.write_text(creation + deletion + creation + deletion)
    assert schedule_state(p)['clear']


def test_jitter_does_not_reset_evidence():
    result, _ = advance(observation('unknown'), [2, 301.4, 602.8, 902.2, 1203.6])
    assert result['action'] == 'touch'


def test_new_stop_after_reaction_same_step(tmp_path):
    _, store, rt = run_ticks(tmp_path, [0, 300, 600, 900], emit=True)
    run_ticks(tmp_path, [1200], obs=observation('working'), runtime=rt, emit=True)
    run_ticks(tmp_path, [1500, 1800, 2100, 2400], runtime=rt, emit=True)
    assert len(rt.prompts) == 2


def test_human_reopens_after_running_and_does_not_alias_idle(tmp_path):
    _, store, rt = run_ticks(tmp_path, [0, 300, 600, 900], emit=True)
    run_ticks(tmp_path, [1200], obs=observation('working'), runtime=rt, emit=True)
    human = observation(declared='human')
    run_ticks(tmp_path, [1500], obs=human, runtime=rt, emit=True)
    assert read_json(store.directory / 'escalations.json')['itens']
    run_ticks(tmp_path, [1800], runtime=rt, emit=True)
    assert not read_json(store.directory / 'escalations.json')['itens']
    run_ticks(tmp_path, [2100], obs=human, runtime=rt, emit=True)
    assert read_json(store.directory / 'escalations.json')['itens']


def test_unknown_published_immediately_and_after_crash_invalid_source(tmp_path):
    rt = FakeRuntime(); rt.outcome = ('unknown', 'timeout')
    _, store, _ = run_ticks(tmp_path, [0, 300, 600, 900], runtime=rt, emit=True)
    assert read_json(store.directory / 'escalations.json')['itens']
    broken = observation(); broken['error'] = 'source_unavailable'
    run_ticks(tmp_path, [1200], runtime=rt, obs=broken, emit=True)
    assert read_json(store.directory / 'escalations.json')['itens']
    assert len(rt.prompts) == 1


def test_retry_uses_monotonic_and_recovers_wall_clock(tmp_path):
    _, store, rt = run_ticks(tmp_path, [0, 300, 600, 900], emit=True)
    cfg=policy.defaults(); cfg.update(emit_enabled=True,pilot_start=1)
    obs=observation(); obs['endpoint']={'name':'lastro-rust-exec'}
    cycle(store,rt,[obs],{},[],cfg,emit=True,now=10000,monotonic=1200,boot='boot-a')
    assert len(rt.prompts)==1
    result=cycle(store,rt,[obs],{},[],cfg,emit=True,now=5000,monotonic=1500,boot='boot-a')
    assert result['clock_reset'] and len(rt.prompts)==1


def test_one_shot_task_and_dynamic_loop_are_observed(tmp_path):
    p=tmp_path/'session.jsonl'
    p.write_text(native_line('use','a','CronCreate')+native_line('result','a','Scheduled one-shot task job1 (later). Session-only'))
    assert not schedule_state(p)['clear']
    p.write_text(native_line('use','b','ScheduleWakeup')+native_line('result','b','{"stop":false,"delaySeconds":620}'))
    assert not schedule_state(p)['clear']
    p.write_text(p.read_text()+json.dumps({'message':{'content':[{'type':'tool_use','name':'ScheduleWakeup','id':'c','input':{'stop':True}}]}})+'\n'+native_line('result','c','Stopped'))
    assert schedule_state(p)['clear']
    p.write_text('{"message":"text"}\n')
    with pytest.raises(ValueError): schedule_state(p)


def test_missing_review_metrics_does_not_block_idle(tmp_path):
    (tmp_path/'.herdr/review/sample-1').mkdir(parents=True)
    assert latest_review(tmp_path,'sample',{'updated_at':'2026-01-01T00:00:00Z'}) is None


def test_dry_run_does_not_take_live_reservation(tmp_path):
    rt=FakeRuntime(); rt.busy_lock=True
    result,_,_=run_ticks(tmp_path,[0,300,600,900],runtime=rt)
    assert result['rows'][0]['action']=='would_touch'


def test_runtime_reobserves_coordinator_and_checks_old_service(tmp_path, monkeypatch):
    from _herdr_wake_runtime import WakeRuntime
    import subprocess
    rt=WakeRuntime(); coord=endpoint('coordenador');coord['agent']='claude'
    coord['agent_session']['value']='11111111-2222-3333-4444-555555555555'
    registry={'coordenador':'coordenador'}
    cfg=policy.defaults();cfg['native_sessions']=[]
    session=coord['agent_session']['value']
    folder=tmp_path/'.claude/projects/project';folder.mkdir(parents=True)
    (folder/(session+'.jsonl')).write_text('')
    active={'service':False}
    def run(argv,**kw):
        unit=argv[3]
        return subprocess.CompletedProcess(argv,0,'LoadState=loaded\nActiveState='+('active' if unit.endswith('.service') and active['service'] else 'inactive')+'\n','')
    monkeypatch.setattr(subprocess,'run',run)
    assert rt.exclusivity(cfg,registry,[coord])['clear']
    active['service']=True
    assert not rt.exclusivity(cfg,registry,[coord])['clear']
    active['service']=False
    changed=copy.deepcopy(coord);changed['agent_session']['value']='different'
    rt.read=lambda *a:{'agents':[changed]}
    assert not rt.exclusivity(cfg,registry,[coord],{'name':'target'})['clear']


def test_decision_dedupe_is_explicit_and_retracts_own_alert(tmp_path):
    cfg=policy.defaults();store=Store(tmp_path/'state');rt=FakeRuntime()
    obs=observation(declared='human');obs['decision_id']='decision-a'
    def tick(ids,t):
        return cycle(store,rt,[obs],{'_decision_ids':ids},[],cfg,emit=False,now=t,monotonic=t,boot='b')
    tick([['lastro-rust','different']],0)
    assert read_json(store.directory/'escalations.json')['itens']
    tick([['lastro-rust','decision-a']],300)
    assert not read_json(store.directory/'escalations.json')['itens']


def test_final_review_source_rechecked(tmp_path,monkeypatch):
    from _herdr_wake_runtime import WakeRuntime
    import _herdr_wake_sources as sources
    state={'state':'running'};src=tmp_path/'estado.json';src.write_text(json.dumps(state))
    registry={'spaces':[]};reg=tmp_path/'registry.json';reg.write_text(json.dumps(registry))
    registry.update(_source_path=str(reg),_source_digest=policy.digest(registry))
    obs=observation();obs.update(state_path=str(src),state_digest=policy.digest(state),endpoint={'cwd':str(tmp_path)},review={'id':'r','digest':'a'})
    rt=WakeRuntime();rt.project_root=lambda cwd:cwd
    monkeypatch.setattr(sources,'latest_review',lambda *a:{'id':'r','digest':'changed'})
    assert not rt.validate_declaration(obs,registry)


def test_cli_concurrent_tick_is_not_service_failure(tmp_path,monkeypatch,capsys):
    import runpy
    cli=runpy.run_path(str(Path(__file__).resolve().parents[1]/'bin/herdr-spaces-wake'))
    main=cli['main'];main.__globals__['WakeRuntime']=lambda **kw:FakeRuntime()
    main.__globals__['collect']=lambda *a:([],{},[])
    folder=tmp_path/'state'
    with Store(folder).lock():
        assert main(['--state-dir',str(folder),'tick'])==0
    assert json.loads(capsys.readouterr().out)['code']=='cycle_already_running'


def test_unknown_reconcile_preserves_attempt_and_is_idempotent(tmp_path):
    from _herdr_wake_store import reconcile
    rt=FakeRuntime();rt.outcome=('unknown','timeout')
    _,store,_=run_ticks(tmp_path,[0,300,600,900],runtime=rt,emit=True)
    key=next(iter(store.load('emit')['incidents']))
    proof=tmp_path/'proof.json';proof.write_text('{"synthetic":true}')
    assert reconcile(store,key,'observed',proof,1200)['code']=='reconciled'
    assert reconcile(store,key,'observed',proof,1201)['code']=='already_reconciled'
    item=store.load('emit')['incidents'][key]
    assert item['resolved'] and item['attempts'][0]['outcome']=='unknown'
    assert item['reconciliation']['evidence_sha256']
    run_ticks(tmp_path,[1200],runtime=rt,emit=True)
    assert not read_json(store.directory/'escalations.json')['itens']
    assert len(rt.prompts)==1


def test_crash_unknown_exposed_after_reboot_with_broken_source(tmp_path):
    rt=FakeRuntime();rt.crash=True
    with pytest.raises(KeyboardInterrupt):
        run_ticks(tmp_path,[0,300,600,900],runtime=rt,emit=True)
    rt.crash=False
    store=Store(tmp_path/'live');bad=observation();bad['error']='source_invalid'
    cycle(store,rt,[bad],{},[],policy.defaults(),emit=True,now=1200,monotonic=10,boot='new')
    alerts=read_json(store.directory/'escalations.json')['itens']
    assert len(alerts)==1 and alerts[0]['reason']=='submission_unknown'
    assert len(rt.prompts)==1


def test_review_reaction_allows_later_generic_idle(tmp_path):
    obs=observation();obs['review']={'id':'r','digest':'d','paths':['/fixture']}
    _,_,rt=run_ticks(tmp_path,[0,300],obs=obs,emit=True)
    obs['status']='working'
    run_ticks(tmp_path,[600],obs=obs,runtime=rt,emit=True)
    obs['status']='idle'
    result,_,_=run_ticks(tmp_path,[900,1200,1500,1800],obs=obs,runtime=rt,emit=True)
    assert len(rt.prompts)==2 and result['rows'][0]['kind']=='idle'


def test_episode_survives_transient_source_error(tmp_path):
    _,_,rt=run_ticks(tmp_path,[0,300,600,900],emit=True)
    run_ticks(tmp_path,[1200],obs=observation('working'),runtime=rt,emit=True)
    run_ticks(tmp_path,[1500,1800,2100,2400],runtime=rt,emit=True)
    bad=observation();bad['error']='delegated_working'
    run_ticks(tmp_path,[2700],obs=bad,runtime=rt,emit=True)
    result,_,_=run_ticks(tmp_path,[3000,3300,3600,3900],runtime=rt,emit=True)
    assert result['rows'][0]['reason'] != 'reaction_already_observed'
    assert len(rt.prompts)==3


def test_prompt_echo_does_not_open_new_incident(tmp_path):
    obs=observation();rt=FakeRuntime()
    run_ticks(tmp_path,[0,300,600,900],obs=obs,runtime=rt,emit=True)
    obs['screen']='own prompt and API error'
    run_ticks(tmp_path,[1200,1500,1800,2100],obs=obs,runtime=rt,emit=True)
    obs['screen']='second prompt and API error'
    result,_,_=run_ticks(tmp_path,[2400,2700,3000,3300],obs=obs,runtime=rt,emit=True)
    assert len(rt.prompts)==2 and len(rt.notifications)==1
    assert result['rows'][0]['action']=='escalate'


def test_closed_coordinator_with_pinned_clean_source(tmp_path,monkeypatch):
    from _herdr_wake_runtime import WakeRuntime
    import subprocess
    p=tmp_path/'session.jsonl';p.write_text('')
    cfg=policy.defaults();cfg['native_sessions']=[str(p)]
    rt=WakeRuntime();rt.read=lambda *a:{'agents':[]}
    monkeypatch.setattr(subprocess,'run',lambda argv,**kw:subprocess.CompletedProcess(argv,0,'LoadState=not-found\nActiveState=inactive\n',''))
    assert rt.exclusivity(cfg,{'coordenador':'coordenador'},[],{'name':'target'})['clear']
    cfg['native_sessions']=[]
    assert not rt.exclusivity(cfg,{'coordenador':'coordenador'},[],{'name':'target'})['clear']


def test_unknown_with_changed_screen_never_replays(tmp_path):
    rt=FakeRuntime();rt.outcome=('unknown','timeout')
    run_ticks(tmp_path,[0,300,600,900],runtime=rt,emit=True)
    obs=observation();obs['screen']='echo'
    run_ticks(tmp_path,[1200,1500,1800,2100],runtime=rt,obs=obs,emit=True)
    assert len(rt.prompts)==1


def test_unknown_admission_missing_ready_requires_bound_screen_and_guard(tmp_path):
    from _herdr_wake_runtime import WakeRuntime
    rt=WakeRuntime();ep=endpoint('target');ep.update(agent_status='unknown');ep.pop('interactive_ready',None)
    rt.get=lambda pane:copy.deepcopy(ep)
    rt.guard_unknown=lambda observed:(True,None)
    rt.read_screen=lambda observed:'Ask Codex to do anything'
    obs=observation('unknown');obs.update(endpoint=ep,screen=policy.digest(rt.read_screen(ep)))
    assert rt.prepare_candidate(obs)[0]
    rt.read_screen=lambda observed:'changed screen'
    assert not rt.prepare_candidate(obs)[0]
    rt.read_screen=lambda observed:'Ask Codex to do anything'
    rt.guard_unknown=lambda observed:(False,'draft')
    assert not rt.prepare_candidate(obs)[0]


def test_reconciled_unknown_is_not_pruned_into_replay(tmp_path):
    from _herdr_wake_store import reconcile
    rt=FakeRuntime();rt.outcome=('unknown','timeout')
    _,store,_=run_ticks(tmp_path,[0,300,600,900],runtime=rt,emit=True)
    key=next(iter(store.load('emit')['incidents']));proof=tmp_path/'proof.json';proof.write_text('{}')
    reconcile(store,key,'observed',proof,1200)
    run_ticks(tmp_path,[8*86400,8*86400+300,8*86400+600,8*86400+900],runtime=rt,emit=True,settings={'pilot_start':8*86400})
    assert len(rt.prompts)==1 and key in store.load('emit')['incidents']


def test_real_wake_admission_in_cycle_with_io_fakes(tmp_path, monkeypatch):
    from _herdr_wake_runtime import WakeRuntime
    rt=WakeRuntime();ep=endpoint('lastro-rust-exec');ep.update(agent_status='unknown');ep.pop('interactive_ready',None)
    rt.get=lambda pane:copy.deepcopy(ep)
    import subprocess
    monkeypatch.setattr(subprocess, 'run', lambda argv, **kw: subprocess.CompletedProcess(argv, 0, json.dumps({'codigo':0,'pode_enviar':True,'pane':ep['pane_id'],'status':'unknown'}), ''))
    rt.read_screen=lambda observed:'Ask Codex to do anything'
    rt.exclusivity=lambda *a:{'clear':True,'reasons':[]}
    rt.validate_declaration=lambda *a:True
    @contextmanager
    def reserve(*a):yield
    rt.reservation=reserve
    prompts=[]
    rt.submit=lambda *a:(prompts.append(a) or ('submitted',None))
    obs=observation('unknown');obs.update(endpoint=ep,screen=policy.digest(rt.read_screen(ep)))
    cfg=policy.defaults();cfg.update(emit_enabled=True,pilot_start=1)
    store=Store(tmp_path/'state')
    for t in (0,300,600,900):cycle(store,rt,[obs],{},[],cfg,emit=True,now=t,monotonic=t,boot='b')
    assert len(prompts)==1


def test_step_change_consumes_review_and_allows_idle(tmp_path):
    obs=observation();obs['review']={'id':'r','digest':'d','paths':['/fixture']}
    _,store,rt=run_ticks(tmp_path,[0,300],obs=obs,emit=True)
    obs['step']='new-step'
    result,_,_=run_ticks(tmp_path,[600,900,1200,1500],obs=obs,runtime=rt,emit=True)
    assert len(rt.prompts)==2 and result['rows'][0]['kind']=='idle'
    assert store.load('emit')['consumed_reviews']


def test_unknown_guard_accepts_only_zero_for_matching_pane(tmp_path,monkeypatch):
    from _herdr_wake_runtime import WakeRuntime
    import subprocess
    rt=WakeRuntime();info=endpoint('target')
    data={'codigo':0,'pode_enviar':True,'pane':info['pane_id'],'status':'unknown'}
    monkeypatch.setattr(subprocess,'run',lambda argv,**kw:subprocess.CompletedProcess(argv,0,json.dumps(data),''))
    assert rt.guard_unknown(info)[0]
    data['codigo']=3
    assert not rt.guard_unknown(info)[0]
    data.update(codigo=0,pane='other')
    assert not rt.guard_unknown(info)[0]


def test_human_wait_resolves_old_escalation_but_preserves_unknown(tmp_path):
    _,store,rt=run_ticks(tmp_path,[0,300,600,900,1500,2100],emit=True)
    assert read_json(store.directory/'escalations.json')['itens'][0]['reason']=='two_touches_without_reaction'
    run_ticks(tmp_path,[2400],obs=observation(declared='human'),runtime=rt,emit=True)
    alerts=read_json(store.directory/'escalations.json')['itens']
    assert len(alerts)==1 and alerts[0]['reason']=='human_wait'


def test_review_reconciliation_consumes_event(tmp_path):
    from _herdr_wake_store import reconcile
    rt=FakeRuntime();rt.outcome=('unknown','timeout')
    obs=observation();obs['review']={'id':'r','digest':'d','paths':['/fixture']}
    _,store,_=run_ticks(tmp_path,[0,300],obs=obs,runtime=rt,emit=True)
    key=next(iter(store.load('emit')['incidents']));proof=tmp_path/'proof.json';proof.write_text('{}')
    reconcile(store,key,'observed',proof,400)
    rt.outcome=('submitted',None)
    result,_,_=run_ticks(tmp_path,[600,900,1200],obs=obs,runtime=rt,emit=True)
    assert result['rows'][0]['kind']=='idle' and len(rt.prompts)==2
    assert store.load('emit')['incidents'][key]['attempts'][0]['outcome']=='unknown'


def test_retention_prunes_only_obsolete_episode_and_unlinked_review(tmp_path):
    store=Store(tmp_path/'dry');s=store.load('dry-run')
    s.update(episodes={'old':{'value':1,'last_seen':0,'binding':'old','step':'old','space':'other'}},
             consumed_reviews=['obsolete'],consumed_review_meta={'obsolete':{'space':'lastro-rust','binding':'session-a'}})
    store.save(s)
    obs=observation();obs['review']={'id':'new','digest':'new','paths':['/fixture']}
    run_ticks(tmp_path,[8*86400],obs=obs)
    result=store.load('dry-run')
    assert 'old' not in result['episodes'] and 'obsolete' not in result['consumed_reviews']


def test_idle_review_cannot_be_promoted_to_unknown_at_admission(tmp_path,monkeypatch):
    from _herdr_wake_runtime import WakeRuntime
    import subprocess
    rt=WakeRuntime();ep=endpoint('lastro-rust-exec');ep.update(agent_status='unknown');ep.pop('interactive_ready',None)
    rt.get=lambda pane:copy.deepcopy(ep)
    rt.read_screen=lambda observed:'Ask Codex to do anything'
    rt.exclusivity=lambda *a:{'clear':True,'reasons':[]}
    rt.validate_declaration=lambda *a:True
    @contextmanager
    def reserve(*a):yield
    rt.reservation=reserve
    monkeypatch.setattr(subprocess,'run',lambda argv,**kw:subprocess.CompletedProcess(argv,0,json.dumps({'codigo':0,'pode_enviar':True,'pane':ep['pane_id'],'status':'unknown'}),''))
    prompts=[];rt.submit=lambda *a:(prompts.append(a) or ('submitted',None))
    obs=observation('idle');obs.update(endpoint=ep,screen=policy.digest(rt.read_screen(ep)),review={'id':'r','digest':'d','paths':['/fixture']})
    cfg=policy.defaults();cfg.update(emit_enabled=True,pilot_start=1)
    store=Store(tmp_path/'state')
    for t in (0,300):cycle(store,rt,[obs],{},[],cfg,emit=True,now=t,monotonic=t,boot='b')
    assert not prompts
    obs['status']='unknown'
    for t in (600,900,1200):cycle(store,rt,[obs],{},[],cfg,emit=True,now=t,monotonic=t,boot='b')
    assert not prompts
    cycle(store,rt,[obs],{},[],cfg,emit=True,now=1500,monotonic=1500,boot='b')
    assert len(prompts)==1
