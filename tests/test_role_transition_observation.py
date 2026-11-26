"""Pure tests for transition observations; no live pane or agent."""
import copy
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
import _herdr_role_transition as transition


def endpoint():
    return dict(name='old-exec', agent='codex', pane_id='w1:p1', terminal_id='term-1',
                workspace_id='w1', tab_id='w1:t1', cwd='/example',
                agent_session=dict(kind='id', source='herdr:codex', value='session-1'),
                process=dict(pid=123, start='42', boot='boot-1', exe='/example/codex'))


def test_new_name_and_same_observed_process_confirm_effect():
    old=endpoint();new=copy.deepcopy(old);new['name']='new-sup'
    assert transition.classify_rename(old, new, 'new-sup') == 'observed'


def test_old_name_after_uncertain_submission_never_authorizes_retry():
    old=endpoint()
    assert transition.classify_rename(old, copy.deepcopy(old), 'new-sup') == 'unknown'


@pytest.mark.parametrize('field', ['pane_id','terminal_id','workspace_id','tab_id','cwd','agent_session','process'])
def test_changed_or_missing_incarnation_is_unknown(field):
    old=endpoint();new=copy.deepcopy(old);new['name']='new-sup';new[field]=None
    assert transition.classify_rename(old, new, 'new-sup') == 'unknown'


def test_unrelated_name_is_not_interpreted_as_success():
    old=endpoint();new=copy.deepcopy(old);new['name']='unexpected'
    assert transition.classify_rename(old, new, 'new-sup') == 'unknown'


@pytest.mark.parametrize('field', ['pid', 'start', 'boot', 'exe'])
def test_process_replacement_is_not_name_continuity(field):
    old=endpoint();new=copy.deepcopy(old);new['name']='new-sup'
    new['process'][field] = 456 if field == 'pid' else '/different' if field == 'exe' else 'different'
    assert transition.classify_rename(old, new, 'new-sup') == 'unknown'


def test_session_replacement_is_not_name_continuity():
    old=endpoint();new=copy.deepcopy(old);new['name']='new-sup'
    new['agent_session']['value']='another-session'
    assert transition.classify_rename(old, new, 'new-sup') == 'unknown'


def test_dry_run_respects_release_before_name_reuse_without_mutation():
    a=endpoint();a['name']='coordenador-antigo';a['pane_id']='w1:p2';a['terminal_id']='term-2';a['process']['pid']=124;a['agent_session']['value']='session-2'
    b=endpoint();b['name']='cerebro-exec'
    c=endpoint();c.update(name='cerebro-planos',pane_id='w1:p3',terminal_id='term-3');c['process']['pid']=125;c['agent_session']['value']='session-3'
    before=[a,b,c];occupied={v['name']:v['pane_id'] for v in before};unchanged=copy.deepcopy(occupied)
    result=transition.plan_names(before, ['coordenador','cerebro-sup','cerebro-exec'], occupied)
    assert result['code']=='dry_run' and result['effects']==[]
    assert [x['old_name'] for x in result['steps']]==['coordenador-antigo','cerebro-exec','cerebro-planos']
    assert occupied==unchanged and before[1]['name']=='cerebro-exec'
    with pytest.raises(transition.PlanRefused,match='name_occupied'):
        transition.plan_names([c,b], ['cerebro-exec','cerebro-sup'], occupied)


def test_plan_refuses_ambiguous_or_unproven_identity():
    target=endpoint();occupied={target['name']:target['pane_id']}
    target['process']=None
    with pytest.raises(transition.PlanRefused,match='identity_unproven'):
        transition.plan_names([target], ['new-sup'], occupied)
    target=endpoint();occupied[target['name']]='other-pane'
    with pytest.raises(transition.PlanRefused,match='target_changed'):
        transition.plan_names([target], ['new-sup'], occupied)


def test_duplicate_session_is_never_accepted_as_two_participants():
    one=endpoint();two=endpoint()
    two.update(name='another-exec',pane_id='w1:p2',terminal_id='term-2')
    two['process']['pid']=124
    with pytest.raises(transition.PlanRefused,match='duplicate_incarnation'):
        transition.plan_names([one,two], ['one-sup','two-sup'],
                              {one['name']:one['pane_id'],two['name']:two['pane_id']})


def test_trace_requires_observation_before_next_effect_and_never_retries_unknown():
    old=endpoint();plan=transition.plan_names([old], ['new-sup'], {old['name']:old['pane_id']})
    pending=[dict(type='intent',step=0)]
    assert transition.reduce_trace(plan,pending)['state']=='awaiting_observation'
    uncertain=pending+[dict(type='observation',step=0,observed=copy.deepcopy(old))]
    assert transition.reduce_trace(plan,uncertain)['state']=='unknown'
    with pytest.raises(transition.PlanRefused,match='intent_while_unresolved'):
        transition.reduce_trace(plan,uncertain+[dict(type='intent',step=0)])
    seen=copy.deepcopy(old);seen['name']='new-sup'
    resolved=transition.reduce_trace(plan,uncertain+[dict(type='observation',step=0,observed=seen)])
    assert resolved['state']=='observed_complete' and resolved['effects']==[]


def test_trace_rejects_wrong_step_or_observation_without_intent():
    old=endpoint();plan=transition.plan_names([old], ['new-sup'], {old['name']:old['pane_id']})
    with pytest.raises(transition.PlanRefused,match='unexpected_observation'):
        transition.reduce_trace(plan,[dict(type='observation',step=0,observed=old)])
    with pytest.raises(transition.PlanRefused,match='unexpected_step'):
        transition.reduce_trace(plan,[dict(type='intent',step=1)])
