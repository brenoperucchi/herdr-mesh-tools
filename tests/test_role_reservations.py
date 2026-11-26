"""Cooperative locks use temporary fixtures and do not send or rename agents."""
import copy
import sys
from pathlib import Path
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bin'))
import _herdr_dispatch as dispatch
from _herdr_role_reservations import reserve_plan
from _herdr_role_transition import plan_names
from _herdr_message_ledger import MessageError
from _herdr_message_runtime import Runtime


def plan():
    before=dict(name='lab-exec',agent='codex',pane_id='w1:p1',terminal_id='term-1',workspace_id='w1',
                tab_id='w1:t1',cwd='/lab',agent_session=dict(kind='id',source='herdr:codex',value='s'),
                process=dict(pid=42,start='1',boot='boot',exe='/bin/codex'))
    result=plan_names([before],['lab-sup'],{'lab-exec':'w1:p1'})
    result.update(scope='a'*64,route_verification='not_observed',authority='none_read_only')
    return result


def test_transition_conflicts_with_both_legacy_names(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    monkeypatch.setattr(dispatch,'DISPATCH_LOCK_WAIT_S',0.01)
    with reserve_plan(plan(),scope='a'*64) as receipt:
        assert receipt['lock_directory']==str(tmp_path/'herdr-dispatch-locks')
        assert receipt['rename_submitted'] is False and receipt['authority']=='none'
        for name in ('lab-exec','lab-sup'):
            with pytest.raises(dispatch.DispatchLockBusyError):
                with dispatch._dispatch_submission_locks({name:{'workspace_id':'w1'}}):pass


def test_contention_refuses_and_does_not_hold_partial_locks(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    with reserve_plan(plan(),scope='a'*64):
        with pytest.raises(MessageError,match='reservation_busy'):
            with reserve_plan(plan(),scope='a'*64):pass
    with reserve_plan(plan(),scope='a'*64):pass


def test_route_mismatch_refuses_before_reserving(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    with pytest.raises(ValueError,match='scope'):
        with reserve_plan(plan(),scope='b'*64):pass
    assert not list(tmp_path.iterdir())


def test_partial_set_is_released_when_later_name_is_busy(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    with dispatch._dispatch_submission_locks({'lab-sup':{'workspace_id':'w1'}}):
        with pytest.raises(MessageError,match='reservation_busy'):
            with reserve_plan(plan(),scope='a'*64):pass
        # The earlier lab-exec lock must not survive the failed reservation.
        with dispatch._dispatch_submission_locks({'lab-exec':{'workspace_id':'w1'}}):pass


def test_transition_conflicts_with_message_worker_reservation(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    runtime=Runtime(env={},route={'socket':'/tmp/fake-herdr.sock','config':'','session':''})
    with runtime.reservation({'workspace_id':'w1','name':'lab-exec','pane_id':'w1:p1'}):
        with pytest.raises(MessageError,match='reservation_busy'):
            with reserve_plan(plan(),scope='a'*64):pass


def test_physical_lock_blocks_different_names_for_same_pane(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    first=plan();before=copy.deepcopy(first['steps'][0]['before']);before['name']='other-exec'
    second=plan_names([before],['other-sup'],{'other-exec':'w1:p1'})
    second.update(scope='a'*64,route_verification='not_observed',authority='none_read_only')
    with reserve_plan(first,scope='a'*64):
        with pytest.raises(MessageError,match='reservation_busy'):
            with reserve_plan(second,scope='a'*64):pass


def test_same_pane_with_changed_terminal_still_conflicts(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    first=plan();before=copy.deepcopy(first['steps'][0]['before'])
    before.update(name='other-exec',terminal_id='other-term')
    second=plan_names([before],['other-sup'],{'other-exec':'w1:p1'})
    second.update(scope='a'*64,route_verification='not_observed',authority='none_read_only')
    with reserve_plan(first,scope='a'*64):
        with pytest.raises(MessageError,match='reservation_busy'):
            with reserve_plan(second,scope='a'*64):pass


def test_pane_lock_is_conservative_across_route_aliases(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    first=plan();before=copy.deepcopy(first['steps'][0]['before']);before['name']='other-exec'
    second=plan_names([before],['other-sup'],{'other-exec':'w1:p1'})
    second.update(scope='b'*64,route_verification='not_observed',authority='none_read_only')
    with reserve_plan(first,scope='a'*64):
        with pytest.raises(MessageError,match='reservation_busy'):
            with reserve_plan(second,scope='b'*64):pass


def test_worker_historical_name_still_blocks_same_pane(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    runtime=Runtime(env={},route={'socket':'/tmp/fake-herdr.sock','config':'','session':''})
    with runtime.reservation({'workspace_id':'w1','name':'historical-name','pane_id':'w1:p1'}):
        with pytest.raises(MessageError,match='reservation_busy'):
            with reserve_plan(plan(),scope='a'*64):pass


def test_dispatch_historical_name_still_blocks_same_pane(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    with dispatch._dispatch_submission_locks({'historical-name':{'workspace_id':'w1','pane_id':'w1:p1'}}):
        with pytest.raises(MessageError,match='reservation_busy'):
            with reserve_plan(plan(),scope='a'*64):pass


def test_dispatch_releases_name_when_physical_lock_is_busy(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    historical={'historical-name':{'workspace_id':'w1','pane_id':'w1:p1'}}
    with reserve_plan(plan(),scope='a'*64):
        with pytest.raises(dispatch.DispatchLockBusyError,match='reservation_busy'):
            with dispatch._dispatch_submission_locks(historical):pass
        # Name-only reservations are still usable: the failed attempt did not retain it.
        with dispatch._dispatch_submission_locks({'historical-name':{'workspace_id':'w1'}}):pass


def test_unhashable_pane_is_explicit_refusal(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    with pytest.raises(dispatch.DispatchLockBusyError):
        with dispatch._dispatch_submission_locks({'x':{'workspace_id':'w1','pane_id':['bad']}}):pass


def test_physical_lock_io_error_is_explicit(tmp_path,monkeypatch):
    import errno
    import _herdr_physical_lock as physical
    def fail(*args):raise OSError(errno.EIO,'broken lock')
    monkeypatch.setattr(physical.fcntl,'flock',fail)
    with pytest.raises(MessageError,match='reservation_unavailable'):
        with physical.physical_lock(tmp_path,'w1:p1'):pass


def test_unavailable_lock_directory_is_a_message_error(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    (tmp_path/'herdr-dispatch-locks').write_text('not a directory')
    runtime=Runtime(env={},route={'socket':'/tmp/fake-herdr.sock','config':'','session':''})
    with pytest.raises(MessageError,match='reservation_unavailable'):
        with runtime.reservation({'workspace_id':'w1','name':'lab-exec','pane_id':'w1:p1'}):pass


def test_error_in_reserved_body_is_not_misclassified(tmp_path,monkeypatch):
    monkeypatch.setattr(dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    runtime=Runtime(env={},route={'socket':'/tmp/fake-herdr.sock','config':'','session':''})
    with pytest.raises(OSError,match='body error'):
        with runtime.reservation({'workspace_id':'w1','name':'lab-exec','pane_id':'w1:p1'}):
            raise OSError('body error')
