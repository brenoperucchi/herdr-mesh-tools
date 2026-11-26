"""A Codex goal is admitted only with a bound, clear native state."""
import copy
import importlib
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import mock
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bin'))


def module():
    return importlib.import_module('_herdr_message_goal_delivery')


@pytest.mark.parametrize('kind', ['claude','opencode'])
def test_never_arms_other_clis(kind):
    m=module()
    with mock.patch.object(m,'read_state',side_effect=AssertionError('must not inspect')):
        wire, decision=m.prepare({'kind':'request','requires_reply':True,'id':'req'},
                                 {'agent':kind},'envelope',object())
    assert wire=='envelope' and decision['armed'] is False


@pytest.mark.parametrize('status',['unknown','protected','unexpected'])
def test_unclear_state_keeps_envelope(status):
    m=module()
    with mock.patch.object(m,'read_state',return_value={'status':status}):
        wire, decision=m.prepare({'kind':'request','requires_reply':True,'id':'req'},
                                 {'agent':'codex'},'envelope',object())
    assert wire=='envelope' and decision['armed'] is False


def test_clear_codex_state_single_prompt_contains_full_contract():
    m=module(); body='[de a para b]\nReply-Command: exact --route x\nreply_recorded para req'
    with mock.patch.object(m,'read_state',return_value={'status':'clear','reason':'complete'}):
        wire, decision=m.prepare({'kind':'request','requires_reply':True,'id':'req'},
                                 {'agent':'codex'},body,object())
    assert wire.startswith('/goal ') and body in wire
    assert 'reply_recorded' in wire and 'req' in wire
    assert decision['armed'] is True
    assert '/goal clear' not in wire and '/goal resume' not in wire


@pytest.mark.parametrize('kind,required',[('notice',False),('reply',False),('reminder',False),('request',False)])
def test_non_request_never_arms(kind,required):
    m=module()
    with mock.patch.object(m,'read_state',side_effect=AssertionError('must not inspect')):
        wire, decision=m.prepare({'kind':kind,'requires_reply':required},
                                 {'agent':'codex'},'envelope',object())
    assert wire=='envelope' and decision['armed'] is False


@pytest.fixture
def bound(tmp_path,monkeypatch):
    m=module();root=tmp_path/'codex';root.mkdir()
    info={'agent':'codex','name':'destination','pane_id':'w:p1','workspace_id':'w',
          'terminal_id':'term','cwd':str(tmp_path),'agent_session':{'value':'session','kind':'id','source':'herdr:codex'}}
    process=dict(pid=42,start='100',argv=['/native/codex','--no-daemon'],
                 executable='/native/codex',home=str(tmp_path),codex_home=str(root))
    def read_runtime(*a):
        if a==('agent','list'):return {'agents':[copy.deepcopy(info)]}
        return {'process_info':{'foreground_processes':[{'pid':42,'argv':process['argv']}]}}
    runtime=SimpleNamespace(read=read_runtime,get=lambda p:copy.deepcopy(info))
    monkeypatch.setattr(m,'process_snapshot',lambda pid:copy.deepcopy(process))
    calls=[]
    def read(kind,path,sid,**kw):
        calls.append((kind,path,sid,kw));return {'status':'clear'}
    monkeypatch.setattr(m.goals,'read_goal',read)
    return m,info,process,runtime,calls,root


def test_bound_root_and_session_read_twice_before_permission(bound):
    m,info,process,runtime,calls,root=bound
    assert m.read_state(runtime,info)['status']=='clear'
    assert calls==[('codex',str(root), 'session',{'binding_verified':True})]


def test_shared_daemon_is_unknown_without_goal_inspection(bound):
    m,info,process,runtime,calls,root=bound
    process['argv']=['/native/codex']
    assert m.read_state(runtime,info)['status']=='unknown' and not calls


def test_changed_native_process_is_unknown(bound,monkeypatch):
    m,info,process,runtime,calls,root=bound
    count=[0]
    def changing(pid):
        count[0]+=1
        return {**process,'start':str(count[0])}
    monkeypatch.setattr(m,'process_snapshot',changing)
    assert m.read_state(runtime,info)['status']=='unknown'


def test_changed_target_is_unknown(bound):
    m,info,process,runtime,calls,root=bound
    original=copy.deepcopy(info)
    runtime.get=lambda p:{**original,'terminal_id':'replacement'}
    assert m.read_state(runtime,info)['status']=='unknown' and not calls


@pytest.mark.parametrize('selection',[1,2])
@pytest.mark.parametrize('cursor',['›','>'])
def test_replace_goal_modal_refuses_even_with_empty_compose(monkeypatch,selection,cursor):
    import subprocess
    import _herdr_dispatch as core
    m=module()
    screen=('Replace goal?\nNew objective: fixture\n'
            f"{cursor if selection==1 else ' '} 1. Replace current goal  Set the new objective and start it now\n"
            f"{cursor if selection==2 else ' '} 2. Cancel  Keep the current goal\nenter select · esc back\n"
            + '\n'.join(['fixture output']*12)+'\n› Ask Codex to do anything')
    monkeypatch.setattr(core.subprocess,'run',lambda *a,**k:subprocess.CompletedProcess(a,0,screen,''))
    assert core.classify_composition('fixture-pane')[0]=='dialogo'
    from test_herdr_can_send import _load
    guard=_load()
    monkeypatch.setattr(core,'effective_status',lambda info:'idle')
    assert guard.decidir({'pane_id':'fixture-pane'})[0]==2
