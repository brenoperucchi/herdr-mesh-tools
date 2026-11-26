import copy
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
import _herdr_message_runtime as module
from _herdr_message_ledger import MessageError
from test_message_ledger import endpoint


@pytest.fixture
def rt():
    return module.Runtime(env={'HERDR_SOCKET_PATH': '/tmp/test-herdr-socket'})


def receipt(info):
    return json.dumps(dict(result=dict(type='agent_prompted', agent=info)))


def test_submit_only_supported_surface_no_wait_no_interrupt(rt, monkeypatch):
    run = Mock(return_value=subprocess.CompletedProcess([], 0, receipt(endpoint('b')), ''))
    monkeypatch.setattr(module.subprocess, 'run', run)
    assert rt.submit(endpoint('b'), 'hello') == ('submitted', None)
    argv = run.call_args.args[0]
    assert argv[1:] == ['agent', 'prompt', endpoint('b')['pane_id'], 'hello']
    assert not any(x in argv for x in ('--wait', '--allow-working', 'send-keys', 'ctrl+c', 'run'))


@pytest.mark.parametrize('value', ['', '{}', '{"result":{"type":"agent_info"}}'])
def test_no_valid_receipt_means_unknown(rt, monkeypatch, value):
    monkeypatch.setattr(module.subprocess, 'run', Mock(return_value=subprocess.CompletedProcess([], 0, value, '')))
    assert rt.submit(endpoint('b'), 'hello')[0] == 'unknown'


def test_timeout_after_possible_delivery_is_unknown(rt, monkeypatch):
    monkeypatch.setattr(module.subprocess, 'run', Mock(side_effect=subprocess.TimeoutExpired('herdr', 30)))
    assert rt.submit(endpoint('b'), 'hello')[0] == 'unknown'


def test_receipt_wrong_session_is_unknown(rt, monkeypatch):
    changed = endpoint('b')
    changed['agent_session']['value'] = 'new'
    monkeypatch.setattr(module.subprocess, 'run', Mock(return_value=subprocess.CompletedProcess([], 0, receipt(changed), '')))
    assert rt.submit(endpoint('b'), 'hello')[0] == 'unknown'


def test_prequeue_blocked_refusal_can_be_rechecked(rt, monkeypatch):
    error = json.dumps(dict(error=dict(code='agent_blocked')))
    monkeypatch.setattr(module.subprocess, 'run', Mock(return_value=subprocess.CompletedProcess([], 1, '', error)))
    assert rt.submit(endpoint('b'), 'hello') == ('deferred', 'agent_blocked')


def test_unknown_is_never_allowed_by_guard_even_if_code_zero(rt, monkeypatch):
    data = dict(codigo=0, pode_enviar=True, pane=endpoint('b')['pane_id'], status='unknown')
    monkeypatch.setattr(module.subprocess, 'run', Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(data), '')))
    assert rt.guard(endpoint('b')) == (False, 'guard_refused')


def test_changed_metadata_between_guard_and_send_refuses(rt, monkeypatch):
    before = {**endpoint('b'), 'agent_status': 'idle', 'state_change_seq': 1}
    after = {**before, 'state_change_seq': 2}
    monkeypatch.setattr(rt, 'get', Mock(side_effect=[before, after]))
    monkeypatch.setattr(rt, 'guard', Mock(return_value=(True, None)))
    monkeypatch.setattr(module.core, 'effective_status', lambda x: x['agent_status'])
    assert rt.prepare(endpoint('b'))[:2] == (False, 'preflight_changed')


def test_caller_uses_ancestry_not_focused_pane(rt, monkeypatch):
    chain = {10: 'start10', 9: 'start9'}
    monkeypatch.setattr(module,'process_observation',lambda pid:dict(start='start'+str(pid),ppid=9 if pid==10 else 1,exe='/native/codex',argv=['codex','resume','session-a']))
    monkeypatch.setattr(module, 'ancestors', lambda: chain)
    def read(*args):
        if args[:2] == ('agent', 'list'):
            return {'agents': [endpoint('wrong'), endpoint('a')]}
        pane = args[-1]
        match = pane == endpoint('a')['pane_id']
        return {'process_info': {'shell_pid': 9 if match else 99,
                                 'foreground_processes': [{'pid': 10 if match else 100}]}}
    monkeypatch.setattr(rt, 'read', read)
    monkeypatch.setattr(rt, 'get', lambda _: endpoint('a'))
    assert rt.caller() == endpoint('a')


def test_missing_or_ambiguous_caller_fails_closed(rt, monkeypatch):
    monkeypatch.setattr(module, 'ancestors', lambda: {10: 'start10', 9: 'start9'})
    monkeypatch.setattr(rt, 'read', lambda *a: {'agents': []})
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_reservation_nonblocking_and_shared_with_dispatch(rt, monkeypatch, tmp_path):
    lock = tmp_path / 'existing.lock'
    with module.file_lock(lock):
        with pytest.raises(MessageError, match='reservation_busy'):
            with module.file_lock(lock):
                pytest.fail('must not acquire a second reservation')


@pytest.mark.parametrize('value,rc', [
    ('null', 0), ('[]', 1), ('"bad"', 1), ('{"error":"unavailable"}', 1),
    ('{"result":{"type":"agent_prompted","agent":null}}', 0),
    ('{"result":{"type":"agent_prompted","agent":[]}}', 0),
])
def test_malformed_json_shapes_are_unknown_not_exceptions(rt, monkeypatch, value, rc):
    result = subprocess.CompletedProcess([], rc, value if rc == 0 else '', value if rc else '')
    monkeypatch.setattr(module.subprocess, 'run', Mock(return_value=result))
    assert rt.submit(endpoint('b'), 'hello')[0] == 'unknown'


@pytest.mark.parametrize('value', ['null', '[]', '"bad"'])
def test_guard_malformed_shapes_refuse(rt, monkeypatch, value):
    monkeypatch.setattr(module.subprocess, 'run', Mock(return_value=subprocess.CompletedProcess([], 0, value, '')))
    assert rt.guard(endpoint('b')) == (False, 'guard_unreadable')


def test_reply_command_carries_complete_route_and_state(rt, tmp_path):
    import shlex
    args = shlex.split(rt.reply_command(tmp_path/'space in path', 'request-id'))
    assert args[args.index('--state-dir')+1] == str(tmp_path/'space in path')
    assert json.loads(args[args.index('--route')+1]) == rt.route
    assert args.index('--state-dir') < args.index('reply')


def test_runtime_reservation_matches_real_dispatcher_with_custom_tmpdir(rt, monkeypatch, tmp_path):
    monkeypatch.setattr(module.tempfile, 'gettempdir', lambda: str(tmp_path))
    info = endpoint('b')
    with module.core._dispatch_submission_locks({'b': info}):
        with pytest.raises(MessageError, match='reservation_busy'):
            with rt.reservation(info):
                pytest.fail('different lock path')
    with rt.reservation(info):
        other = endpoint('c')
        with module.core._dispatch_submission_locks({'c': other}):
            pass


@pytest.mark.parametrize('value', ['null', '[]', '{"result":[]}'])
def test_read_malformed_shapes_are_closed_errors(rt, monkeypatch, value):
    monkeypatch.setattr(module.subprocess, 'run', Mock(return_value=subprocess.CompletedProcess([], 0, value, '')))
    with pytest.raises(MessageError, match='herdr_read_failed'):
        rt.read('agent', 'list')


def test_reverse_dispatch_reservation_refuses_immediately(rt, monkeypatch, tmp_path):
    monkeypatch.setattr(module.tempfile, 'gettempdir', lambda: str(tmp_path))
    monkeypatch.setattr(module.core, 'DISPATCH_LOCK_WAIT_S', 0)
    with rt.reservation(endpoint('b')):
        with pytest.raises(module.core.DispatchLockBusyError):
            with module.core._dispatch_submission_locks({'b': endpoint('b')}):
                pytest.fail('different lock path')


@pytest.mark.parametrize('code', [[], {}, None, 3, 'agent_blocked'])
def test_error_code_shape_is_checked_before_refusal_membership(rt, monkeypatch, code):
    payload = json.dumps({'error': {'code': code}})
    monkeypatch.setattr(module.subprocess, 'run', Mock(return_value=subprocess.CompletedProcess([], 1, '', payload)))
    assert rt.submit(endpoint('b'), 'hello')[0] == ('deferred' if code == 'agent_blocked' else 'unknown')


def test_missing_endpoint_error_is_read_from_real_stderr_shape(rt, monkeypatch):
    payload = json.dumps({'error': {'code': 'agent_not_found'}})
    monkeypatch.setattr(module.subprocess, 'run', Mock(return_value=subprocess.CompletedProcess([], 1, '', payload)))
    with pytest.raises(MessageError, match='endpoint_missing'):
        rt.get(endpoint('a')['pane_id'])
    assert rt.prepare(endpoint('a'))[:2] == (False, 'endpoint_changed')


@pytest.mark.parametrize('client',['a','b'])
def test_shared_app_server_cannot_attribute_client_tools_to_host(rt,monkeypatch,client):
    host=endpoint('host');claimed=endpoint(client)
    chain={20:'s20',30:'s30',40:'s40',50:'s50'}
    monkeypatch.setattr(module,'ancestors',lambda:dict(chain))
    observations={
      20:dict(start='s20',ppid=30,exe='/usr/bin/python3',argv=['python3']),
      30:dict(start='s30',ppid=40,exe='/native/codex',argv=['codex','app-server','--listen','unix:///fixture.sock','--managed-daemon']),
      40:dict(start='s40',ppid=50,exe='/native/codex',argv=['codex','resume','host-session']),
      50:dict(start='s50',ppid=1,exe='/bin/bash',argv=['bash'])}
    monkeypatch.setattr(module,'process_observation',lambda pid:observations[pid],raising=False)
    monkeypatch.setenv('HERDR_PANE_ID',claimed['pane_id'])
    monkeypatch.setenv('CODEX_THREAD_ID',claimed['agent_session']['value'])
    def read(*args):
        if args[:2]==('agent','list'):return {'agents':[host,claimed]}
        match=args[-1]==host['pane_id']
        return {'process_info':{'shell_pid':50 if match else 98,
                                'foreground_processes':[{'pid':40 if match else 99}]}}
    monkeypatch.setattr(rt,'read',read);monkeypatch.setattr(rt,'get',lambda _:host)
    with pytest.raises(MessageError,match='identity_unproven'):
        rt.caller()


def test_same_native_session_claimed_by_two_panes_is_not_caller_proof(rt,monkeypatch):
    a=endpoint('a');b=endpoint('b');b['agent_session']=dict(a['agent_session'])
    monkeypatch.setattr(module,'ancestors',lambda:{10:'s10',9:'s9'})
    monkeypatch.setattr(module,'process_observation',lambda pid:dict(start='s'+str(pid),ppid=9 if pid==10 else 1,
        exe='/native/codex',argv=['codex','resume','session-a']),raising=False)
    def read(*args):
        if args[:2]==('agent','list'):return {'agents':[a,b]}
        return {'process_info':{'shell_pid':9 if args[-1]==a['pane_id'] else 98,
                                'foreground_processes':[{'pid':10 if args[-1]==a['pane_id'] else 99}]}}
    monkeypatch.setattr(rt,'read',read);monkeypatch.setattr(rt,'get',lambda _:a)
    with pytest.raises(MessageError,match='identity_unproven'):rt.caller()


@pytest.fixture
def direct_caller(rt,monkeypatch):
    chain={20:'s20',10:'s10',9:'s9'}
    observations={
        20:dict(start='s20',ppid=10,exe='/usr/bin/python3',argv=['python3']),
        10:dict(start='s10',ppid=9,exe='/native/codex',argv=['codex','--no-daemon']),
        9:dict(start='s9',ppid=1,exe='/bin/bash',argv=['bash'])}
    info=endpoint('a');proc={'shell_pid':9,'foreground_processes':[{'pid':10}]}
    monkeypatch.setattr(module,'ancestors',lambda:dict(chain))
    monkeypatch.setattr(module,'process_observation',lambda pid:copy.deepcopy(observations[pid]))
    def read(*args):
        if args[:2]==('agent','list'):return {'agents':[copy.deepcopy(info)]}
        return {'process_info':copy.deepcopy(proc)}
    monkeypatch.setattr(rt,'read',read);monkeypatch.setattr(rt,'get',lambda _:copy.deepcopy(info))
    return rt,chain,observations,info,proc


def test_direct_tool_child_with_code_mode_host_remains_supported(direct_caller):
    rt,chain,observations,info,proc=direct_caller
    observations[20].update(exe='/native/codex-code-mode-host',argv=['codex-code-mode-host'])
    assert rt.caller()==info


@pytest.mark.parametrize('field',['start','ppid','exe','argv'])
def test_process_reuse_exec_or_reparenting_during_proof_refuses(direct_caller,monkeypatch,field):
    rt,chain,observations,info,proc=direct_caller;reads={}
    def snapshot(pid):
        reads[pid]=reads.get(pid,0)+1
        result=copy.deepcopy(observations[pid])
        if pid==10 and reads[pid]>1:
            result[field]={'start':'new-start','ppid':1,'exe':'/different/program','argv':['replacement']}[field]
        return result
    monkeypatch.setattr(module,'process_observation',snapshot)
    with pytest.raises(MessageError,match='identity_unproven'):rt.caller()


@pytest.mark.parametrize('field',['terminal_id','pane_id','cwd','agent_session'])
def test_reboot_terminal_or_session_change_invalidates_caller(direct_caller,monkeypatch,field):
    rt,chain,observations,info,proc=direct_caller;changed=copy.deepcopy(info)
    changed[field]={'kind':'id','source':'herdr:codex','value':'replacement-session'} if field=='agent_session' else 'replacement'
    monkeypatch.setattr(rt,'get',Mock(side_effect=[info,changed]))
    with pytest.raises(MessageError,match='identity_unproven'):rt.caller()


def test_foreground_must_be_direct_child_of_announced_shell(direct_caller):
    rt,chain,observations,info,proc=direct_caller
    chain.update({8:'s8'});proc['shell_pid']=8
    observations[9]['ppid']=8
    observations[8]=dict(start='s8',ppid=1,exe='/bin/bash',argv=['bash'])
    with pytest.raises(MessageError,match='indirect_foreground'):rt.caller()


def test_stdio_or_private_flag_does_not_grant_app_server_exception(direct_caller):
    rt,chain,observations,info,proc=direct_caller
    observations[20].update(exe='/native/codex',argv=['codex','app-server','--listen','stdio://'])
    with pytest.raises(MessageError,match='brokered_execution'):rt.caller()


def test_relevant_candidate_refusal_cannot_leave_another_candidate_accepted(direct_caller,monkeypatch):
    rt,chain,observations,info,proc=direct_caller
    chain.update({8:'s8',7:'s7'});observations[9]['ppid']=8
    observations[8]=dict(start='s8',ppid=7,exe='/native/codex',argv=['codex','app-server'])
    observations[7]=dict(start='s7',ppid=1,exe='/bin/bash',argv=['bash'])
    other=endpoint('other')
    def read(*args):
        if args[:2]==('agent','list'):return {'agents':[info,other]}
        return {'process_info':proc if args[-1]==info['pane_id'] else {'shell_pid':7,'foreground_processes':[{'pid':8}]}}
    monkeypatch.setattr(rt,'read',read);monkeypatch.setattr(rt,'get',lambda p:info if p==info['pane_id'] else other)
    with pytest.raises(MessageError,match='brokered_execution'):rt.caller()


def test_two_shared_clients_are_refused_concurrently(rt,monkeypatch):
    import concurrent.futures
    host=endpoint('host');chain={20:'s20',10:'s10',9:'s9'}
    monkeypatch.setattr(module,'ancestors',lambda:dict(chain))
    observations={20:dict(start='s20',ppid=10,exe='/native/codex',argv=['codex','app-server','--managed-daemon']),
                  10:dict(start='s10',ppid=9,exe='/native/codex',argv=['codex']),
                  9:dict(start='s9',ppid=1,exe='/bin/bash',argv=['bash'])}
    monkeypatch.setattr(module,'process_observation',lambda pid:observations[pid])
    monkeypatch.setattr(rt,'read',lambda *a:{'agents':[host]} if a[:2]==('agent','list') else {'process_info':{'shell_pid':9,'foreground_processes':[{'pid':10}]}})
    monkeypatch.setattr(rt,'get',lambda _:host)
    def request(_):
        try:rt.caller()
        except MessageError as e:return str(e)
        pytest.fail('shared client was accepted')
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        assert all('brokered_execution' in x for x in pool.map(request,['client-a','client-b']))


def test_kernel_process_reader_is_bounded_and_detects_pid_sample(tmp_path,monkeypatch):
    root=tmp_path/'proc';d=root/'10';d.mkdir(parents=True)
    (d/'stat').write_text('10 (codex) '+' '.join(['S','9',*(['0']*17),'123']))
    (d/'cmdline').write_bytes(b'codex\0resume\0fixture\0')
    (d/'exe').symlink_to('/native/codex')
    monkeypatch.setattr(module,'PROC_ROOT',root)
    result=module.process_observation(10)
    assert result==dict(start='123',ppid=9,exe='/native/codex',argv=['codex','resume','fixture'])
    (d/'cmdline').write_bytes(b'x'*65537)
    with pytest.raises(MessageError,match='identity_unproven'):module.process_observation(10)


@pytest.mark.parametrize('failure',['malformed_foreground','missing_foreground','unreadable_pane','malformed_agent','malformed_final_list'])
def test_incomplete_observation_cannot_make_another_caller_look_unique(direct_caller,monkeypatch,failure):
    rt,chain,observations,info,proc=direct_caller
    other=endpoint('other');lists=[0]
    chain.update({8:'s8',7:'s7'});observations[9]['ppid']=8
    observations[8]=dict(start='s8',ppid=7,exe='/native/codex',argv=['codex','app-server'])
    observations[7]=dict(start='s7',ppid=1,exe='/bin/bash',argv=['bash'])
    def read(*args):
        if args[:2]==('agent','list'):
            lists[0]+=1
            if failure=='malformed_agent':return {'agents':[info,None]}
            if failure=='malformed_final_list':return {'agents':[info] if lists[0]==1 else [info,None]}
            return {'agents':[info,other]}
        if args[-1]==info['pane_id']:return {'process_info':copy.deepcopy(proc)}
        if failure=='unreadable_pane':raise MessageError('herdr_read_failed')
        if failure=='missing_foreground':return {'process_info':{'shell_pid':7}}
        return {'process_info':{'shell_pid':7,'foreground_processes':[{'pid':8},{'pid':None}]}}
    monkeypatch.setattr(rt,'read',read)
    monkeypatch.setattr(rt,'get',lambda p:copy.deepcopy(info if p==info['pane_id'] else other))
    with pytest.raises(MessageError,match='identity_unproven|herdr_read_failed'):rt.caller()


def test_valid_observation_proving_other_pane_is_unrelated_still_allows_direct(direct_caller,monkeypatch):
    rt,chain,observations,info,proc=direct_caller;other=endpoint('other')
    def read(*args):
        if args[:2]==('agent','list'):return {'agents':[info,other]}
        return {'process_info':copy.deepcopy(proc) if args[-1]==info['pane_id'] else
                {'shell_pid':900,'foreground_processes':[{'pid':901}]}}
    monkeypatch.setattr(rt,'read',read)
    assert rt.caller()==info
