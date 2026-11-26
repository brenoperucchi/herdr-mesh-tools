"""Read-only transition-plan observation with a synthetic Herdr runtime."""
import copy
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
import _herdr_role_plan_reader as reader
from _herdr_role_transition import PlanRefused
from _herdr_message_ledger import MessageError


def agent():
    return dict(name='lab-exec', agent='codex', pane_id='w1:p1', terminal_id='term-1',
                workspace_id='w1', tab_id='w1:t1', cwd='/lab',
                agent_session=dict(kind='id', source='herdr:codex', value='session-1'))


class Runtime:
    scope = 'a'*64
    def __init__(self):
        self.info = agent()
        self.foreground = [dict(name='codex', pid=42, cwd='/lab', argv=['codex'])]
        self.calls = []
    def get(self, pane):
        self.calls.append(('get', pane))
        return copy.deepcopy(self.info)
    def read(self, *args):
        self.calls.append(args)
        if args == ('agent', 'list'): return {'agents': [copy.deepcopy(self.info)]}
        if args == ('pane', 'process-info', '--pane', 'w1:p1'):
            return {'process_info': {'pane_id': 'w1:p1', 'foreground_processes': copy.deepcopy(self.foreground)}}
        raise AssertionError(args)


def process(pid):
    assert pid == 42
    return dict(start='100', exe='/bin/codex', argv=['codex'])


def test_collect_is_read_only_and_does_not_grant_authority():
    runtime=Runtime()
    result=reader.collect(runtime, [dict(old_name='lab-exec', pane_id='w1:p1', new_name='lab-sup')],
                          observe_process=process, boot_reader=lambda:'boot')
    assert result['code']=='dry_run' and result['effects']==[]
    assert result['authority']=='none_read_only' and result['route_verification']=='not_observed'
    assert result['steps'][0]['before']['process']['pid']==42
    assert all(call[:2] in (('get','w1:p1'), ('agent','list'), ('pane','process-info')) for call in runtime.calls)


def test_wrong_expected_pane_refuses_before_process_read():
    runtime=Runtime()
    with pytest.raises(PlanRefused,match='target_changed'):
        reader.collect(runtime, [dict(old_name='lab-exec',pane_id='w1:p2',new_name='lab-sup')],
                       observe_process=process,boot_reader=lambda:'boot')
    assert not any(call[:2]==('pane','process-info') for call in runtime.calls)


def test_changed_process_is_not_a_valid_observation():
    runtime=Runtime(); observations=iter([process(42),dict(start='101',exe='/bin/codex',argv=['codex'])])
    with pytest.raises(PlanRefused,match='observation_changed'):
        reader.collect(runtime, [dict(old_name='lab-exec',pane_id='w1:p1',new_name='lab-sup')],
                       observe_process=lambda pid:next(observations),boot_reader=lambda:'boot')


def test_new_unnamed_duplicate_session_refuses_snapshot():
    runtime=Runtime(); original=runtime.read; count=0
    def read(*args):
        nonlocal count
        if args==('agent','list'):
            count+=1
            if count==2:
                duplicate=agent();duplicate.update(name=None,pane_id='w1:p2',terminal_id='term-2')
                return {'agents':[agent(),duplicate]}
        return original(*args)
    runtime.read=read
    with pytest.raises(MessageError,match='session_claimed_by_multiple_panes'):
        reader.collect(runtime, [dict(old_name='lab-exec',pane_id='w1:p1',new_name='lab-sup')],
                       observe_process=process,boot_reader=lambda:'boot')


def test_foreground_replaced_during_observation_is_refused():
    runtime=Runtime(); original=runtime.read; calls=0
    def read(*args):
        nonlocal calls
        if args[:2]==('pane','process-info'):
            calls+=1
            if calls==2:
                return {'process_info':{'pane_id':'w1:p1','foreground_processes':[dict(name='codex',pid=99,cwd='/lab',argv=['codex'])]}}
        return original(*args)
    runtime.read=read
    with pytest.raises(PlanRefused,match='observation_changed'):
        reader.collect(runtime, [dict(old_name='lab-exec',pane_id='w1:p1',new_name='lab-sup')],
                       observe_process=process,boot_reader=lambda:'boot')


def test_cli_requires_explicit_route_and_only_offers_preview(tmp_path):
    import subprocess
    script=Path(__file__).resolve().parents[1]/'bin/herdr-role-transition-plan'
    result=subprocess.run([sys.executable,str(script),'--help'],capture_output=True,text=True)
    assert result.returncode==0
    assert '--route' in result.stdout and '--step' in result.stdout
    refused=subprocess.run([sys.executable,str(script),'--step','lab-exec','w1:p1','lab-sup'],
                           capture_output=True,text=True,env={'HOME':str(tmp_path),'PATH':'/usr/bin:/bin'})
    assert refused.returncode!=0 and '--route' in refused.stderr


@pytest.mark.parametrize('field', ['terminal_id', 'agent_session', 'tab_id', 'cwd', 'agent'])
def test_final_registry_cannot_contradict_snapshot(field):
    runtime=Runtime(); original=runtime.read; count=0
    def read(*args):
        nonlocal count
        if args==('agent','list'):
            count+=1
            if count==2:
                changed=agent()
                changed[field]={'kind':'id','source':'herdr:codex','value':'other'} if field=='agent_session' else 'different'
                return {'agents':[changed]}
        return original(*args)
    runtime.read=read
    with pytest.raises((PlanRefused, MessageError)):
        reader.collect(runtime,[dict(old_name='lab-exec',pane_id='w1:p1',new_name='lab-sup')],
                       observe_process=process,boot_reader=lambda:'boot')


def test_process_change_after_first_target_collection_refuses():
    runtime=Runtime(); count=0
    def observe(pid):
        nonlocal count
        count+=1
        if count>2: return dict(start='101',exe='/bin/codex',argv=['codex'])
        return process(pid)
    with pytest.raises(PlanRefused,match='observation_changed'):
        reader.collect(runtime,[dict(old_name='lab-exec',pane_id='w1:p1',new_name='lab-sup')],
                       observe_process=observe,boot_reader=lambda:'boot')


def test_duplicate_pane_in_final_registry_is_refused():
    runtime=Runtime(); original=runtime.read; count=0
    def read(*args):
        nonlocal count
        if args==('agent','list'):
            count+=1
            if count==2:
                duplicate=agent();duplicate['name']=None
                return {'agents':[agent(),duplicate]}
        return original(*args)
    runtime.read=read
    with pytest.raises(PlanRefused,match='registry_ambiguous'):
        reader.collect(runtime,[dict(old_name='lab-exec',pane_id='w1:p1',new_name='lab-sup')],
                       observe_process=process,boot_reader=lambda:'boot')


def test_trace_accepts_read_only_plan_only_with_matching_scope():
    from _herdr_role_transition import reduce_trace
    runtime=Runtime()
    plan=reader.collect(runtime,[dict(old_name='lab-exec',pane_id='w1:p1',new_name='lab-sup')],
                        observe_process=process,boot_reader=lambda:'boot')
    assert reduce_trace(plan, [], scope=runtime.scope)['state']=='prepared'
    with pytest.raises(PlanRefused,match='scope'):
        reduce_trace(plan, [], scope='b'*64)
    with pytest.raises(PlanRefused,match='scope'):
        reduce_trace(plan, [])
    changed=copy.deepcopy(plan);changed['authority']='authorized'
    with pytest.raises(PlanRefused,match='scope'):
        reduce_trace(changed, [], scope=runtime.scope)
