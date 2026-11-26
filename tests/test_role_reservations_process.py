"""Cross-process contention against the same cooperative lock files."""
import importlib.util
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import pytest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('role_lock_fixture',ROOT/'tests/test_role_reservations.py')
fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)


@pytest.mark.parametrize('worker_name',['lab-exec','historical-name'])
def test_worker_lock_conflicts_across_processes(tmp_path,monkeypatch,worker_name):
    monkeypatch.setattr(fixture.dispatch.tempfile,'gettempdir',lambda:str(tmp_path))
    code='''import json,sys
sys.path.insert(0,sys.argv[1])
from _herdr_role_reservations import reserve_plan
with reserve_plan(json.loads(sys.argv[2]),scope="a"*64):
 print("ready",flush=True)
 sys.stdin.readline()
'''
    env=dict(os.environ,TMPDIR=str(tmp_path))
    child=subprocess.Popen([sys.executable,'-c',code,str(ROOT/'bin'),json.dumps(fixture.plan())],
                           env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    try:
        ready,_,_=select.select([child.stdout],[],[],10)
        assert ready and child.stdout.readline().strip()=='ready'
        runtime=fixture.Runtime(env={},route={'socket':'/tmp/fake-herdr.sock','config':'','session':''})
        with pytest.raises(fixture.MessageError,match='reservation_busy'):
            with runtime.reservation({'workspace_id':'w1','name':worker_name,'pane_id':'w1:p1'}):pass
    finally:
        if child.poll() is None:
            child.stdin.write('\n');child.stdin.flush()
        _,stderr=child.communicate(timeout=10)
    assert child.returncode==0, stderr
