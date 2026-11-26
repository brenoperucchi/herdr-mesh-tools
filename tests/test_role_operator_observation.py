"""An observed operator is not a grant to perform a transition."""
import copy
import sys
from pathlib import Path
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bin'))
from _herdr_role_operator_observation import observe_operator, OperatorRefused


def info():
    return dict(name='lab-exec',agent='codex',pane_id='w1:p1',terminal_id='term-1',workspace_id='w1',
                cwd='/lab',agent_session=dict(kind='id',source='herdr:codex',value='session'))


class Runtime:
    scope='a'*64
    def __init__(self):self.current=info()
    def caller(self):return copy.deepcopy(self.current)
    def get(self,pane):return copy.deepcopy(self.current)


def registry():
    return dict(scope='a'*64,observation='unobserved',spaces={'lab':dict(root='/lab',
                executor=dict(name='lab-exec',preferred_kind='codex'))})


def test_proven_operator_observation_is_not_delegation():
    result=observe_operator(Runtime(),registry(),'lab')
    assert result['operator']['pane_id']=='w1:p1'
    assert result['delegation']=='unproven' and result['effects']==[]


def test_scope_or_registered_role_mismatch_refuses():
    catalog=registry();catalog['scope']='b'*64
    with pytest.raises(OperatorRefused,match='scope'):observe_operator(Runtime(),catalog,'lab')
    catalog=registry();catalog['spaces']['lab']['executor']['name']='other-exec'
    with pytest.raises(OperatorRefused,match='operator'):observe_operator(Runtime(),catalog,'lab')


def test_replaced_caller_endpoint_is_refused():
    runtime=Runtime()
    runtime.get=lambda pane:dict(info(),terminal_id='replacement')
    with pytest.raises(OperatorRefused,match='changed'):observe_operator(runtime,registry(),'lab')


def test_unproven_caller_is_never_replaced_by_registration():
    from _herdr_message_ledger import MessageError
    runtime=Runtime()
    def refuse():raise MessageError('identity_unproven')
    runtime.caller=refuse
    with pytest.raises(OperatorRefused,match='operator_unproven'):
        observe_operator(runtime,registry(),'lab')


def test_caller_changes_between_observations_is_refused():
    runtime=Runtime(); observations=iter([info(),dict(info(),pane_id='w1:p2')])
    runtime.caller=lambda:next(observations)
    with pytest.raises(OperatorRefused,match='operator_changed'):
        observe_operator(runtime,registry(),'lab')


def test_malformed_scope_is_not_promoted_to_observation():
    runtime=Runtime();runtime.scope='bad';catalog=registry();catalog['scope']='bad'
    with pytest.raises(OperatorRefused,match='scope'):
        observe_operator(runtime,catalog,'lab')
