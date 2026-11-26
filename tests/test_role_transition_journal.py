"""A transition journal records observations but grants no authority or effects."""
import copy
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'bin'))
from _herdr_role_transition import PlanRefused, plan_names
from _herdr_role_transition_journal import Journal

SCOPE='a'*64

def plan():
    before=dict(name='lab-exec',agent='codex',pane_id='w1:p1',terminal_id='term',workspace_id='w1',
                tab_id='w1:t1',cwd='/lab',agent_session=dict(kind='id',source='herdr:codex',value='s1'),
                process=dict(pid=101,start='42',boot='boot',exe='/bin/codex'))
    result=plan_names([before],['lab-sup'],{'lab-exec':'w1:p1'})
    result.update(scope=SCOPE,route_verification='not_observed',authority='none_read_only')
    return result


def test_journal_intent_survives_reopen_and_refuses_retry(tmp_path):
    with Journal(tmp_path,SCOPE) as journal:
        journal.prepare('transition-1',plan())
        assert journal.append('transition-1',dict(type='intent',step=0))['state']=='awaiting_observation'
    with Journal(tmp_path,SCOPE) as journal:
        assert journal.state('transition-1')['state']=='awaiting_observation'
        with pytest.raises(PlanRefused,match='intent_while_unresolved'):
            journal.append('transition-1',dict(type='intent',step=0))
        assert journal.state('transition-1')['state']=='awaiting_observation'


def test_observation_can_resolve_uncertainty_without_second_intent(tmp_path):
    candidate=plan();old=candidate['steps'][0]['before'];new=copy.deepcopy(old);new['name']='lab-sup'
    with Journal(tmp_path,SCOPE) as journal:
        journal.prepare('transition-1',candidate)
        journal.append('transition-1',dict(type='intent',step=0))
        assert journal.append('transition-1',dict(type='observation',step=0,observed=old))['state']=='unknown'
        assert journal.append('transition-1',dict(type='observation',step=0,observed=new))['state']=='observed_complete'
        with pytest.raises(PlanRefused):journal.append('transition-1',dict(type='intent',step=0))


def test_prepare_is_idempotent_only_for_identical_immutable_plan(tmp_path):
    candidate=plan()
    with Journal(tmp_path,SCOPE) as journal:
        journal.prepare('transition-1',candidate)
        journal.prepare('transition-1',copy.deepcopy(candidate))
        altered=copy.deepcopy(candidate);altered['steps'][0]['new_name']='other-sup'
        with pytest.raises(PlanRefused,match='plan_conflict'):journal.prepare('transition-1',altered)
        assert journal.state('transition-1')['state']=='prepared'


def test_two_writers_cannot_admit_two_intents(tmp_path):
    with Journal(tmp_path,SCOPE) as first, Journal(tmp_path,SCOPE) as second:
        first.prepare('transition-1',plan())
        first.append('transition-1',dict(type='intent',step=0))
        with pytest.raises(PlanRefused,match='intent_while_unresolved'):
            second.append('transition-1',dict(type='intent',step=0))
        assert second.state('transition-1')['state']=='awaiting_observation'


def test_invalid_event_is_rolled_back(tmp_path):
    with Journal(tmp_path,SCOPE) as journal:
        journal.prepare('transition-1',plan())
        with pytest.raises(PlanRefused,match='unexpected_observation'):
            journal.append('transition-1',dict(type='observation',step=0,observed=plan()['steps'][0]['before']))
        assert journal.state('transition-1')['state']=='prepared'


def test_interruption_during_transaction_does_not_publish_partial_event(tmp_path):
    with Journal(tmp_path,SCOPE) as journal:
        journal.prepare('transition-1',plan())
        with pytest.raises(RuntimeError,match='interrupted'):
            with journal._transaction():
                journal.db.execute("UPDATE traces SET events='[1]' WHERE id='transition-1'")
                raise RuntimeError('interrupted')
        assert journal.state('transition-1') == {'state':'prepared','next_step':0,'effects':[]}


def test_private_directory_and_no_symlink_are_required(tmp_path):
    unsafe=tmp_path/'unsafe';unsafe.mkdir(mode=0o755)
    with pytest.raises(PlanRefused,match='unsafe_directory'): Journal(unsafe,SCOPE)
    link=tmp_path/'link';link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(PlanRefused,match='unsafe_directory'): Journal(link,SCOPE)


def test_invalid_plan_is_refused_without_writing_a_trace(tmp_path):
    with Journal(tmp_path,SCOPE) as journal:
        with pytest.raises(PlanRefused,match='invalid_plan'):
            journal.prepare('transition-1', ['not a plan'])
        with pytest.raises(PlanRefused,match='transition_not_found'):
            journal.state('transition-1')


def test_another_id_cannot_reopen_unresolved_same_participant(tmp_path):
    p=plan();before=p['steps'][0]['before']
    with Journal(tmp_path,SCOPE) as journal:
        journal.prepare('first',p)
        journal.append('first',dict(type='intent',step=0))
        journal.append('first',dict(type='observation',step=0,observed=before))
        with pytest.raises(PlanRefused,match='participant_in_transition'):
            journal.prepare('second',p)


def test_other_plan_same_pane_is_blocked_until_observed_complete(tmp_path):
    p=plan();old=p['steps'][0]['before'];changed=copy.deepcopy(old);changed['name']='lab-sup'
    next_plan=plan_names([changed],['lab-sup2'],{'lab-sup':'w1:p1'})
    next_plan.update(scope=SCOPE,route_verification='not_observed',authority='none_read_only')
    with Journal(tmp_path,SCOPE) as journal:
        journal.prepare('first',p)
        with pytest.raises(PlanRefused,match='participant_in_transition'):journal.prepare('second',next_plan)
        journal.append('first',dict(type='intent',step=0))
        journal.append('first',dict(type='observation',step=0,observed=changed))
        assert journal.prepare('second',next_plan)['state']=='prepared'


def test_completed_identical_plan_cannot_be_replayed_under_new_id(tmp_path):
    p=plan();new=copy.deepcopy(p['steps'][0]['before']);new['name']='lab-sup'
    with Journal(tmp_path,SCOPE) as journal:
        journal.prepare('first',p)
        journal.append('first',dict(type='intent',step=0))
        journal.append('first',dict(type='observation',step=0,observed=new))
        with pytest.raises(PlanRefused,match='plan_already_recorded'):
            journal.prepare('second',p)


def test_wrong_scope_is_refused_on_open_and_prepare(tmp_path):
    with Journal(tmp_path,SCOPE) as journal:
        journal.prepare('first',plan())
        wrong=copy.deepcopy(plan());wrong['scope']='b'*64
        with pytest.raises(PlanRefused,match='scope'):journal.prepare('second',wrong)
    with pytest.raises(PlanRefused,match='scope'):
        Journal(tmp_path,'b'*64)


def test_corrupt_sqlite_and_blob_plan_are_reported(tmp_path):
    corrupt=tmp_path/'bad';corrupt.mkdir(mode=0o700)
    (corrupt/'transitions.sqlite3').write_bytes(b'not sqlite')
    (corrupt/'transitions.sqlite3').chmod(0o600)
    with pytest.raises(PlanRefused,match='journal_unavailable'): Journal(corrupt,SCOPE)
    with Journal(tmp_path,SCOPE) as journal:
        journal.prepare('first',plan())
        journal.db.execute("UPDATE traces SET plan=x'01' WHERE id='first'")
        with pytest.raises(PlanRefused,match='trace_invalid'):journal.state('first')


def test_locked_database_is_explicit_refusal_without_new_intent(tmp_path):
    with Journal(tmp_path,SCOPE) as first, Journal(tmp_path,SCOPE) as second:
        first.prepare('first',plan())
        second.db.execute('PRAGMA busy_timeout=1')
        with first._transaction():
            with pytest.raises(PlanRefused,match='journal_unavailable'):
                second.append('first',dict(type='intent',step=0))
        assert first.state('first')['state']=='prepared'


def test_existing_unversioned_database_is_not_silently_adopted(tmp_path):
    import sqlite3
    path=tmp_path/'transitions.sqlite3'
    db=sqlite3.connect(path);db.execute('CREATE TABLE foreign_table(value TEXT)');db.commit();db.close();path.chmod(0o600)
    with pytest.raises(PlanRefused,match='schema'):
        Journal(tmp_path,SCOPE)
    db=sqlite3.connect(path)
    try: assert db.execute("SELECT name FROM sqlite_master WHERE name='meta'").fetchone() is None
    finally: db.close()


def test_missing_claims_for_unknown_trace_block_new_prepare(tmp_path):
    p=plan();before=p['steps'][0]['before']
    with Journal(tmp_path,SCOPE) as journal:
        journal.prepare('first',p)
        journal.append('first',dict(type='intent',step=0))
        journal.append('first',dict(type='observation',step=0,observed=before))
        journal.db.execute('DELETE FROM claims WHERE trace_id=?', ('first',))
        changed=copy.deepcopy(before);changed['name']='lab-sup'
        other=plan_names([changed],['lab-sup2'],{'lab-sup':'w1:p1'})
        other.update(scope=SCOPE,route_verification='not_observed',authority='none_read_only')
        with pytest.raises(PlanRefused,match='claims_corrupt'):
            journal.prepare('second',other)


def test_state_reads_trace_and_claims_in_one_transaction(tmp_path):
    p=plan();new=copy.deepcopy(p['steps'][0]['before']);new['name']='lab-sup'
    with Journal(tmp_path,SCOPE) as reader, Journal(tmp_path,SCOPE) as writer:
        reader.prepare('first',p)
        reader.append('first',dict(type='intent',step=0))
        writer.db.execute('PRAGMA busy_timeout=1')
        events=[]
        class Cursor:
            def __init__(self,cursor): self.cursor=cursor
            def fetchone(self):
                row=self.cursor.fetchone()
                try: writer.append('first',dict(type='observation',step=0,observed=new));events.append('committed')
                except PlanRefused: events.append('busy')
                return row
            def __getattr__(self,name):return getattr(self.cursor,name)
        class DB:
            def __init__(self,db):self.db=db
            def execute(self,sql,*args):
                cursor=self.db.execute(sql,*args)
                return Cursor(cursor) if sql.startswith('SELECT plan,digest,events') else cursor
            def __getattr__(self,name):return getattr(self.db,name)
        reader.db=DB(reader.db)
        assert reader.state('first')['state']=='awaiting_observation'
        assert events==['busy']
        assert writer.append('first',dict(type='observation',step=0,observed=new))['state']=='observed_complete'


def test_committed_intent_survives_abrupt_process_exit(tmp_path):
    import subprocess
    code = '''import importlib.util,sys,os
from pathlib import Path
spec=importlib.util.spec_from_file_location("isolated_fixture",sys.argv[1])
f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)
j=f.Journal(Path(sys.argv[2]),f.SCOPE)
j.prepare("first",f.plan())
j.append("first",dict(type="intent",step=0))
os._exit(0)
'''
    result=subprocess.run([sys.executable,'-c',code,__file__,str(tmp_path)],capture_output=True,timeout=15)
    assert result.returncode==0, result.stderr.decode(errors='replace')
    with Journal(tmp_path,SCOPE) as journal:
        assert journal.state('first')['state']=='awaiting_observation'
