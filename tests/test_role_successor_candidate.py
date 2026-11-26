"""Candidate creation only: it never reads, writes or authorizes a real receipt."""
import copy
import hashlib
import json
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'bin'))
from _herdr_role_successor_candidate import candidate, CandidateRefused


def sample():
    session=dict(kind='id',source='herdr:codex',value='session-1')
    endpoint=dict(name='lab-cerebro',agent='codex',pane_id='w1:p1',terminal_id='term-1',
                  workspace_id='w1',cwd='/lab',agent_session=session)
    process=dict(pid=123,start='42',boot='boot-1',exe='/bin/codex')
    before=dict(endpoint,tab_id='w1:t1',process=process)
    record=dict(id='a5d5dd55-3c60-4cc8-a84c-9b4e69399e35',schema=1,phase='queued',
                config={},binding={},source={},target=endpoint,message='fd9b46bf-a85a-4ced-b555-591d057e38a4',
                started=dict(endpoint,tab_id='w1:t1'),
                process=dict(pid=123,starttime='42',boot_id='boot-1',executable='/bin/codex'))
    raw=json.dumps(record,sort_keys=True).encode()
    after=copy.deepcopy(before);after['name']='lab-sup'
    return raw,before,after


def test_candidate_preserves_predecessor_bytes_and_is_not_authority():
    raw,before,after=sample()
    result=candidate(raw,before,after,'lab-sup',scope='a'*64)
    assert result['predecessor_sha256']==hashlib.sha256(raw).hexdigest()
    assert result['authority']=='none_read_only' and result['effects']==[]
    assert result['target']['name']=='lab-sup'


@pytest.mark.parametrize('field',['pid','start','boot','exe'])
def test_process_replaced_after_receipt_refuses_candidate(field):
    raw,before,after=sample()
    before['process'][field]=99 if field=='pid' else '/other' if field=='exe' else 'other'
    after['process']=copy.deepcopy(before['process'])
    with pytest.raises(CandidateRefused,match='predecessor_process_unproven'):
        candidate(raw,before,after,'lab-sup',scope='a'*64)


def test_rename_with_changed_session_never_produces_candidate():
    raw,before,after=sample();after['agent_session']['value']='other'
    with pytest.raises(CandidateRefused,match='rename_unproven'):
        candidate(raw,before,after,'lab-sup',scope='a'*64)


def test_duplicate_receipt_keys_are_refused():
    raw,before,after=sample()
    malformed=raw[:-1]+b',"id":"a5d5dd55-3c60-4cc8-a84c-9b4e69399e35"}'
    with pytest.raises(CandidateRefused,match='duplicate_receipt_key'):
        candidate(malformed,before,after,'lab-sup',scope='a'*64)


def test_predecessor_from_another_pane_cannot_be_adopted():
    raw,before,after=sample()
    record=json.loads(raw);record['target']['pane_id']='w1:p2'
    with pytest.raises(CandidateRefused,match='predecessor_target_unproven'):
        candidate(json.dumps(record).encode(),before,after,'lab-sup',scope='a'*64)


def test_invalid_receipt_schema_is_refused():
    raw,before,after=sample();record=json.loads(raw);record['schema']=999
    with pytest.raises(CandidateRefused,match='invalid_predecessor'):
        candidate(json.dumps(record).encode(),before,after,'lab-sup',scope='a'*64)


def test_past_tab_move_does_not_break_same_physical_process():
    raw,before,after=sample()
    before['tab_id']='w1:t9';after['tab_id']='w1:t9'
    assert candidate(raw,before,after,'lab-sup',scope='a'*64)['authority']=='none_read_only'


def test_tab_move_during_rename_is_not_confirmed():
    raw,before,after=sample();after['tab_id']='w1:t9'
    with pytest.raises(CandidateRefused,match='rename_unproven'):
        candidate(raw,before,after,'lab-sup',scope='a'*64)


def test_receipt_larger_than_project_limit_is_refused():
    raw,before,after=sample();record=json.loads(raw);record['padding']='x'*33000
    with pytest.raises(CandidateRefused,match='invalid_predecessor'):
        candidate(json.dumps(record).encode(),before,after,'lab-sup',scope='a'*64)


def test_candidate_scope_is_explicit_and_does_not_claim_route_verification():
    raw,before,after=sample()
    result=candidate(raw,before,after,'lab-sup',scope='a'*64)
    assert result['scope']=='a'*64 and result['route_verification']=='not_observed'
    with pytest.raises(CandidateRefused,match='scope'):
        candidate(raw,before,after,'lab-sup',scope='bad')


def test_rehydrated_receipt_without_started_can_form_non_authoritative_candidate():
    raw,before,after=sample();record=json.loads(raw);del record['started']
    result=candidate(json.dumps(record).encode(),before,after,'lab-sup',scope='a'*64)
    assert result['predecessor_phase']=='queued' and result['authority']=='none_read_only'


@pytest.mark.parametrize('phase', ['prepared','split_intent','pane_created','start_intent',
                                    'started','seed_intent','seed_submitted','enqueue_intent','unknown'])
def test_uncertain_or_premature_predecessor_refuses(phase):
    raw,before,after=sample();record=json.loads(raw);record['phase']=phase
    with pytest.raises(CandidateRefused,match='predecessor_phase_unusable'):
        candidate(json.dumps(record).encode(),before,after,'lab-sup',scope='a'*64)


def test_target_ready_predecessor_phase_is_visible():
    raw,before,after=sample();record=json.loads(raw);record['phase']='target_ready'
    assert candidate(json.dumps(record).encode(),before,after,'lab-sup',scope='a'*64)['predecessor_phase']=='target_ready'


def test_queued_predecessor_without_message_id_is_not_treated_as_queued():
    raw,before,after=sample();record=json.loads(raw);del record['message']
    with pytest.raises(CandidateRefused,match='predecessor_message_unproven'):
        candidate(json.dumps(record).encode(),before,after,'lab-sup',scope='a'*64)
