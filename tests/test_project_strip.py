"""Local projection/rendering tests; no Herdr or real agent is started."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bin'))
import _herdr_project_strip as strip


@pytest.fixture
def binding(tmp_path):
    return dict(schema='herdr.project-strip-binding/1',binding_id='b'*64,project=dict(id='lab',root=str(tmp_path),space='lab'),
                origin=dict(name='owner',kind='codex',session_ref='a'*64),source=str(tmp_path/'state.json'))


@pytest.fixture
def projection(binding):
    return dict(schema='herdr.project-strip/1',binding_id=binding['binding_id'],project=binding['project'],origin=binding['origin'],
                revision=1,evidence=dict(observed_at='2026-11-06T12:00:00+00:00',valid_until='2026-11-06T12:01:00+00:00',reference='fixture'),
                plan=dict(id='plan-1',version='v1',label='Plano local'),phase='Fase 1',item='Teste local',state='running',
                current='Executando testes',next=dict(action='Conferir resultado',owner='owner',actor_kind='agent'))


def test_projection_current_and_stale_are_distinct(binding,projection):
    source=Path(binding['source']);source.write_text(json.dumps(projection))
    current=strip.snapshot(binding,now=dt.datetime(2026,11,6,12,0,20,tzinfo=dt.timezone.utc))
    assert current['valid'] is True and current['tone']=='green'
    stale=strip.snapshot(binding,now=dt.datetime(2026,11,6,12,2,tzinfo=dt.timezone.utc))
    assert stale['valid'] is False and stale['tone']=='yellow' and stale['reason']=='stale'


NOW=dt.datetime(2026,11,6,12,0,20,tzinfo=dt.timezone.utc)


def write_projection(binding,projection):
    path=Path(binding['source']);path.write_text(json.dumps(projection));return path


def test_missing_or_bad_source_never_reuses_previous_green(binding,projection):
    path=write_projection(binding,projection)
    assert strip.snapshot(binding,now=NOW)['tone']=='green'
    path.unlink();missing=strip.snapshot(binding,now=NOW)
    assert missing['valid'] is False and missing['tone']=='yellow'
    path.write_bytes(b'{partial json')
    assert strip.snapshot(binding,now=NOW)['valid'] is False


@pytest.mark.parametrize('field',['project','origin'])
def test_cross_project_and_origin_refused(binding,projection,field):
    projection[field]=dict(projection[field]);projection[field][next(iter(projection[field]))]='another'
    write_projection(binding,projection)
    assert strip.snapshot(binding,now=NOW)['reason']=='origin_or_project_diverged'


def test_binding_source_outside_project_or_symlink_refused(binding,tmp_path):
    with pytest.raises(strip.Invalid):strip.validate_binding(dict(binding,source=str(tmp_path.parent/'other-project.json')))
    actual=tmp_path/'real';actual.write_text('{}');link=tmp_path/'link';link.symlink_to(actual)
    with pytest.raises(strip.Invalid):strip.validate_binding(dict(binding,source=str(link)))


def test_read_atomic_replacement_on_next_tick_and_revision_regression(binding,projection):
    path=write_projection(binding,projection)
    first=strip.snapshot(binding,now=NOW)
    replacement=path.with_name('next');projection['revision']=2;projection['current']='Novo checkpoint'
    replacement.write_text(json.dumps(projection));os.replace(replacement,path)
    second=strip.snapshot(binding,now=NOW,previous_revision=first['revision'])
    assert second['valid'] is True and second['source_sha256']!=first['source_sha256']
    projection['revision']=1;path.write_text(json.dumps(projection))
    assert strip.snapshot(binding,now=NOW,previous_revision=2)['reason']=='revision_regressed'


def test_read_time_does_not_refresh_expired_evidence(binding,projection):
    path=write_projection(binding,projection);os.utime(path,None)
    assert strip.snapshot(binding,now=NOW+dt.timedelta(hours=1))['reason']=='stale'


def test_escape_and_bidi_are_text_only_and_width_is_bounded(binding,projection):
    projection['current']='\033]52;c;secret\a\n\033[31m\u202eTexto界界'
    write_projection(binding,projection)
    result=strip.snapshot(binding,now=NOW)
    plain=strip.frame(result,80,4,ansi=False)
    assert '\033' not in plain and '\a' not in plain and '\u202e' not in plain
    assert len(plain.splitlines())==4
    assert all(strip.cells(line)<=79 for line in plain.splitlines())


@pytest.mark.parametrize('state,kind,tone',[('running','agent','green'),('approved','agent','green'),
    ('waiting','agent','yellow'),('unknown','unknown','yellow'),('human_required','human_owner','red'),
    ('human_required','agent','yellow')])
def test_red_only_for_explicit_human_action(binding,projection,state,kind,tone):
    projection['state']=state;projection['next']['actor_kind']=kind
    write_projection(binding,projection)
    assert strip.snapshot(binding,now=NOW)['tone']==tone


def test_resize_smaller_does_not_write_rows_outside_terminal(binding,projection):
    write_projection(binding,projection);result=strip.snapshot(binding,now=NOW)
    for height in (0,1,2,3,4,10):
        plain=strip.frame(result,22,height,ansi=False)
        assert len(plain.splitlines())<=height
        assert all(strip.cells(line)<=21 for line in plain.splitlines())


@pytest.mark.parametrize('content',['{"schema":1,"schema":2}','{"x":NaN}', '['+'0,'*5000+'0]','\xff'])
def test_unsafe_json_unknown(binding,content):
    Path(binding['source']).write_bytes(content.encode('latin1'))
    assert strip.snapshot(binding,now=NOW)['valid'] is False


def test_q_exits_only_local_renderer_and_restores_terminal(binding,tmp_path):
    import fcntl,struct,subprocess,termios,time,select
    spec=tmp_path/'binding.json';spec.write_text(json.dumps(binding))
    sha=hashlib.sha256(spec.read_bytes()).hexdigest()
    master,slave=os.openpty()
    fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',4,100,0,0))
    old=termios.tcgetattr(slave)
    command=[sys.executable,str(Path(__file__).resolve().parents[1]/'bin/herdr-project-strip'),
             '--binding',str(spec),'--binding-sha256',sha]
    proc=subprocess.Popen(command,stdin=slave,stdout=slave,stderr=slave,start_new_session=True)
    try:
        assert select.select([master],[],[],3)[0]
        os.read(master,8192);os.write(master,b'q')
        assert proc.wait(timeout=3)==0
        assert termios.tcgetattr(slave)==old
    finally:
        if proc.poll() is None:proc.kill();proc.wait(timeout=3)
        os.close(master);os.close(slave)


def test_renderer_reader_rejects_same_revision_changed_payload_and_clock_rollback(binding,projection):
    path=write_projection(binding,projection);reader=strip.Reader(binding)
    assert reader.read(now=NOW)['valid'] is True
    projection['current']='Outro estado sem aumentar revisão';path.write_text(json.dumps(projection))
    assert reader.read(now=NOW+dt.timedelta(seconds=1))['reason']=='revision_reused'
    projection['revision']=2;path.write_text(json.dumps(projection))
    assert reader.read(now=NOW+dt.timedelta(seconds=2))['valid'] is True
    assert reader.read(now=NOW)['reason']=='clock_regressed'
    assert reader.read(now=NOW+dt.timedelta(seconds=3))['reason']=='clock_regressed'


def test_source_replaced_by_symlink_after_start_shows_unknown(binding,projection):
    path=write_projection(binding,projection);reader=strip.Reader(binding)
    assert reader.read(now=NOW)['valid'] is True
    other=path.with_name('other');os.replace(path,other);path.symlink_to(other)
    result=reader.read(now=NOW+dt.timedelta(seconds=1))
    assert result['valid'] is False and result['tone']=='yellow'


def test_graphemes_are_not_split_when_clipping():
    if strip.WIDTH_POLICY!='unicode-graphemes-v1':pytest.skip('optional Unicode dependencies absent')
    for value in ('Cafe\u0301','界界','👩\u200d💻','🇧🇷'):
        shown=strip.clip(value,2)
        assert strip.cells(shown)<=2
        if value in ('👩\u200d💻','🇧🇷'):assert shown==value


def test_private_frame_receipt_stops_with_q(binding,tmp_path,monkeypatch):
    import fcntl,struct,subprocess,termios,time,select
    monkeypatch.setenv('HOME',str(tmp_path))
    spec=tmp_path/'binding.json';spec.write_text(json.dumps(binding));status=tmp_path/'renderer-status.json'
    sha=hashlib.sha256(spec.read_bytes()).hexdigest()
    master,slave=os.openpty();fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',4,100,0,0))
    proc=subprocess.Popen([sys.executable,str(Path(__file__).resolve().parents[1]/'bin/herdr-project-strip'),
          '--binding',str(spec),'--binding-sha256',sha,'--status-file',str(status)],stdin=slave,stdout=slave,stderr=slave,start_new_session=True)
    try:
        assert select.select([master],[],[],3)[0]
        os.read(master,8192);os.write(master,b'q');assert proc.wait(timeout=3)==0
        frame=json.loads(status.read_text())
        assert frame['state']=='stopped' and frame['binding_sha256']==sha and frame['pid']==proc.pid
        assert status.stat().st_mode&0o077==0
    finally:
        if proc.poll() is None:proc.kill();proc.wait(timeout=3)
        os.close(master);os.close(slave)


def test_excessive_json_depth_becomes_unknown_not_renderer_failure(binding):
    Path(binding['source']).write_text('{"x":'+'['*3500+'0'+']'*3500+'}')
    assert strip.snapshot(binding,now=NOW)['valid'] is False


def test_pty_resize_reports_unknown_when_four_lines_no_longer_fit(binding,projection,tmp_path,monkeypatch):
    import fcntl,struct,subprocess,termios,time,select,signal
    monkeypatch.setenv('HOME',str(tmp_path))
    now=dt.datetime.now(dt.timezone.utc)
    projection['evidence']['observed_at']=now.isoformat()
    projection['evidence']['valid_until']=(now+dt.timedelta(seconds=60)).isoformat()
    write_projection(binding,projection)
    spec=tmp_path/'binding.json';spec.write_text(json.dumps(binding));status=tmp_path/'renderer-status.json'
    sha=hashlib.sha256(spec.read_bytes()).hexdigest();master,slave=os.openpty()
    fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',4,100,0,0))
    proc=subprocess.Popen([sys.executable,str(Path(__file__).resolve().parents[1]/'bin/herdr-project-strip'),
        '--binding',str(spec),'--binding-sha256',sha,'--status-file',str(status)],stdin=slave,stdout=slave,stderr=slave,start_new_session=True)
    def status_rows(rows):
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            if status.exists():
                value=json.loads(status.read_text())
                if value['rows']==rows:return value
            time.sleep(.01)
        pytest.fail('renderer did not observe resize')
    try:
        assert status_rows(4)['valid'] is True
        fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',2,100,0,0));os.kill(proc.pid,signal.SIGWINCH)
        shrunk=status_rows(2)
        assert shrunk['valid'] is False and shrunk['data_unknown'] is True
        os.write(master,b'q');assert proc.wait(timeout=3)==0
    finally:
        if proc.poll() is None:proc.kill();proc.wait(timeout=3)
        os.close(master);os.close(slave)


def test_consumed_launch_cannot_automatically_restart(binding,tmp_path,monkeypatch):
    import fcntl,struct,subprocess,termios,time
    monkeypatch.setenv('HOME',str(tmp_path))
    spec=tmp_path/'binding.json';spec.write_text(json.dumps(binding));status=tmp_path/'renderer-status.json'
    sha=hashlib.sha256(spec.read_bytes()).hexdigest()
    command=[sys.executable,str(Path(__file__).resolve().parents[1]/'bin/herdr-project-strip'),
        '--binding',str(spec),'--binding-sha256',sha,'--status-file',str(status),'--launch-once']
    def spawn():
        master,slave=os.openpty();fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',4,100,0,0))
        return master,slave,subprocess.Popen(command,stdin=slave,stdout=slave,stderr=slave,start_new_session=True)
    master,slave,first=spawn()
    try:
        deadline=time.monotonic()+3
        while not status.exists() and time.monotonic()<deadline:time.sleep(.01)
        assert status.exists();os.write(master,b'q');assert first.wait(timeout=3)==0
    finally:
        if first.poll() is None:first.kill();first.wait(timeout=3)
        os.close(master);os.close(slave)
    claim=(tmp_path/'renderer-started.json').read_bytes()
    master,slave,second=spawn()
    try:
        assert second.wait(timeout=3)==1
        assert (tmp_path/'renderer-started.json').read_bytes()==claim
        assert json.loads(status.read_text())['state']=='stopped'
    finally:
        if second.poll() is None:second.kill();second.wait(timeout=3)
        os.close(master);os.close(slave)


def test_long_current_keeps_next_action_and_owner_visible(binding,projection):
    projection['current']='X'*240
    projection['next']=dict(action='Conferir',owner='supervisor',actor_kind='agent')
    write_projection(binding,projection)
    shown=strip.frame(strip.snapshot(binding,now=NOW),100,4,ansi=False).splitlines()[-1]
    assert 'Conferir' in shown and 'supervisor' in shown


def test_narrow_frame_is_explicitly_unknown(binding,projection):
    write_projection(binding,projection)
    shown=strip.frame(strip.snapshot(binding,now=NOW),19,4,ansi=False)
    assert 'Executando' not in shown
