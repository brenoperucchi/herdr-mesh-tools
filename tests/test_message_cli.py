import importlib.util
from importlib.machinery import SourceFileLoader
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
from _herdr_message_ledger import Ledger, MessageError
from test_message_ledger import endpoint

path = Path(__file__).resolve().parents[1] / 'bin/herdr-message'
loader = SourceFileLoader('message_cli_test', str(path))
spec = importlib.util.spec_from_loader(loader.name, loader)
cli = importlib.util.module_from_spec(spec)
loader.exec_module(cli)


@pytest.fixture
def env(tmp_path):
    with Ledger(tmp_path/'state', 'test') as db:
        rt = SimpleNamespace(caller=lambda: endpoint('a'), get=lambda _: endpoint('b'))
        yield db, rt


def test_send_does_no_transport_io_and_returns_queued(env, monkeypatch, tmp_path):
    db, rt = env
    monkeypatch.setattr(cli, 'healthy', lambda _: True)
    file = tmp_path/'body'
    file.write_text('Build ryzen9')
    args = SimpleNamespace(command='send', target='b', subject='Build', file=str(file),
                           key='k', notice=False, send_timeout=900, reply_timeout=900)
    out = cli.execute(args, db, rt)
    assert out['code'] == 'queued'
    assert db.get(out['id'])['transport'] == 'queued'
    # Injected runtime has no prompt, sleep, wait, send-keys or submit methods.


def test_unavailable_supervisor_refuses_acceptance(env, monkeypatch):
    db, rt = env
    monkeypatch.setattr(cli, 'healthy', lambda _: False)
    with pytest.raises(MessageError, match='worker_unavailable'):
        cli.execute(SimpleNamespace(command='send'), db, rt)
    assert db.db.execute('SELECT count(*) FROM messages').fetchone()[0] == 0


def test_reply_is_saved_even_without_running_supervisor(env, monkeypatch, tmp_path):
    db, rt = env
    req = db.send(endpoint('a'), endpoint('b'), 'Build', 'Do it', 'k')
    rt.caller = lambda: endpoint('b')
    monkeypatch.setattr(cli, 'healthy', lambda _: False)
    p = tmp_path/'reply'
    p.write_text('Ready')
    result = cli.execute(SimpleNamespace(command='reply', id=req['id'], file=str(p), key='r'), db, rt)
    assert result['code'] == 'reply_recorded'
    assert not result['worker_healthy']
    assert db.body(result['id']) == 'Ready'


def test_nonparticipant_cannot_see_conversation_or_body(env):
    db, rt = env
    req = db.send(endpoint('a'), endpoint('b'), 'Build', 'secret', 'k')
    rt.caller = lambda: endpoint('c')
    for command in ('status', 'show'):
        with pytest.raises(MessageError, match='not_owned'):
            cli.execute(SimpleNamespace(command=command, id=req['id']), db, rt)


def test_no_wait_option_is_exposed():
    with pytest.raises(SystemExit) as exc:
        cli.main(['send', 'b', '--subject', 'x', '--key', 'k', '--stdin', '--wait'])
    assert exc.value.code == 2


@pytest.mark.parametrize('command',['send','reply','status','inbox','show','overdue'])
def test_unproven_caller_is_rejected_before_ledger_is_opened(tmp_path,monkeypatch,command):
    state=tmp_path/'must-not-exist'
    def unproven():raise MessageError('identity_unproven: shared app server')
    rt=SimpleNamespace(caller=unproven,scope='test')
    monkeypatch.setattr(cli,'Runtime',lambda **kw:rt)
    def forbidden(*args,**kwargs):raise AssertionError('ledger opened before identity proof')
    monkeypatch.setattr(cli,'Ledger',forbidden)
    args={'send':['send','b','--subject','x','--key','k','--stdin'],
          'reply':['reply','request','--key','reply:request','--stdin'],
          'status':['status','request'],'inbox':['inbox'],'show':['show','request'],
          'overdue':['overdue']}[command]
    assert cli.main(['--state-dir',str(state),*args])==1
    assert not state.exists()



def test_caller_changed_between_preflight_and_mutation_is_not_recorded(env,monkeypatch,tmp_path):
    db,rt=env
    monkeypatch.setattr(cli,'healthy',lambda _:True)
    rt.caller=lambda:endpoint('b')
    args=SimpleNamespace(command='send',target='b',subject='x',key='k',stdin=True)
    with pytest.raises(MessageError,match='caller changed'):
        cli.execute(args,db,rt,caller=endpoint('a'))
    assert db.db.execute('SELECT count(*) FROM messages').fetchone()[0]==0


@pytest.mark.parametrize('changed_field',['terminal_id','agent_session'])
def test_historical_request_is_not_rebound_after_reboot_or_session_change(env,tmp_path,changed_field):
    import copy
    db,rt=env
    original=endpoint('b');request=db.send(endpoint('a'),original,'Task','frozen','request-key')
    current=copy.deepcopy(original)
    current[changed_field]=('new-terminal' if changed_field=='terminal_id' else
                            {'kind':'id','source':'herdr:codex','value':'new-session'})
    rt.caller=lambda:current
    file=tmp_path/'answer';file.write_text('finished')
    args=SimpleNamespace(command='reply',id=request['id'],file=str(file),key='reply:'+request['id'])
    with pytest.raises(MessageError,match='reply_identity_mismatch'):cli.execute(args,db,rt)
    assert db.db.execute('SELECT count(*) FROM messages').fetchone()[0]==1
    assert db.get(request['id'])['destination']==original
    assert db.get(request['id'])['response']!='reply_recorded'


def test_overdue_refuses_caller_other_than_cerebro_vigia_before_ledger_is_opened(tmp_path, monkeypatch):
    # Also the mis-hosting case (achado cerebro-173): vigia resolved as coordenador
    # must be refused here, never granted the observer's visibility, and never even
    # as far as opening the ledger (achado r179/rev-1).
    state = tmp_path / 'must-not-exist'
    rt = SimpleNamespace(caller=lambda: endpoint('coordenador'), scope='test')
    monkeypatch.setattr(cli, 'Runtime', lambda **kw: rt)
    def forbidden(*args, **kwargs):
        raise AssertionError('ledger opened before overdue authorization check')
    monkeypatch.setattr(cli, 'Ledger', SimpleNamespace(open_readonly=forbidden))
    assert cli.main(['--state-dir', str(state), 'overdue']) == 1
    assert not state.exists()


def test_overdue_via_main_creates_nothing_when_state_is_absent(tmp_path, monkeypatch):
    state = tmp_path / 'never-created'
    rt = SimpleNamespace(caller=lambda: endpoint('cerebro-vigia'), scope='test')
    monkeypatch.setattr(cli, 'Runtime', lambda **kw: rt)
    assert cli.main(['--state-dir', str(state), 'overdue']) == 1
    assert not state.exists()


def test_overdue_via_main_reads_existing_ledger_without_writing_to_it(tmp_path, monkeypatch):
    state = tmp_path / 'state'
    with Ledger(state, 'test') as seed:
        seed.send(endpoint('a'), endpoint('cerebro-exec'), 'Build', 'x', 'k', now=0)
    rt = SimpleNamespace(caller=lambda: endpoint('cerebro-vigia'), scope='test',
                         get=lambda name: endpoint(name))
    monkeypatch.setattr(cli, 'Runtime', lambda **kw: rt)
    assert cli.main(['--state-dir', str(state), 'overdue']) == 0
    with Ledger(state, 'test') as after:
        assert after.db.execute("SELECT count(*) FROM messages").fetchone()[0] == 1


def test_overdue_includes_only_pilot_whitelisted_destination(env):
    db, rt = env
    in_pilot = db.send(endpoint('a'), endpoint('cerebro-exec'), 'Build', 'x', 'k1', now=0)
    outside = db.send(endpoint('a'), endpoint('guardian-exec'), 'Build', 'y', 'k2', now=0)
    rt.caller = lambda: endpoint('cerebro-vigia')
    rt.get = lambda name: endpoint(name)
    out = cli.execute(SimpleNamespace(command='overdue'), db, rt)
    ids = [r['id'] for r in out['requests']]
    assert in_pilot['id'] in ids
    assert outside['id'] not in ids


def test_overdue_output_never_includes_sender_subject_or_body(env):
    db, rt = env
    db.send(endpoint('a'), endpoint('mfc-exec'), 'Secret subject', 'secret body', 'k', now=0)
    rt.caller = lambda: endpoint('cerebro-vigia')
    rt.get = lambda name: endpoint(name)
    out = cli.execute(SimpleNamespace(command='overdue'), db, rt)
    assert len(out['requests']) == 1
    assert set(out['requests'][0].keys()) == {'id', 'destination', 'created_at', 'reply_deadline', 'overdue_seconds'}
    assert out['requests'][0]['destination'] == 'mfc-exec'


def test_overdue_excludes_failed_delivery(env):
    # r179/rev-2, P2: delivery already gave up; the worker already told the sender.
    # The destination never received it, so it is not whom to chase.
    db, rt = env
    req = db.send(endpoint('a'), endpoint('cerebro-exec'), 'Build', 'x', 'k', now=0)
    db.fail(req['id'], 'delivery_deadline_exceeded', now=1)
    rt.caller = lambda: endpoint('cerebro-vigia')
    rt.get = lambda name: endpoint(name)
    out = cli.execute(SimpleNamespace(command='overdue'), db, rt)
    assert out['requests'] == []


def test_overdue_excludes_stale_incarnation_of_current_destination(env):
    # r179/rev-2, P2: a reboot or herdr-swap changes terminal_id/agent_session for the
    # same name. The request is forever addressed to an identity that no longer exists;
    # participant()/reply() would refuse it (same_endpoint), so it is not actionable.
    db, rt = env
    import copy
    stale = endpoint('cerebro-exec')
    stale_req = db.send(endpoint('a'), stale, 'Build', 'x', 'k1', now=0)
    live = copy.deepcopy(stale)
    live['agent_session'] = dict(kind='id', source='herdr:codex', value='session-cerebro-exec-2')
    db.send(endpoint('a'), live, 'Build', 'y', 'k2', now=0)
    rt.caller = lambda: endpoint('cerebro-vigia')
    rt.get = lambda name: live
    out = cli.execute(SimpleNamespace(command='overdue'), db, rt)
    ids = [r['id'] for r in out['requests']]
    assert stale_req['id'] not in ids
    assert len(ids) == 1


def test_overdue_fails_closed_when_current_endpoint_cannot_be_read(env):
    db, rt = env
    db.send(endpoint('a'), endpoint('cerebro-exec'), 'Build', 'x', 'k', now=0)
    rt.caller = lambda: endpoint('cerebro-vigia')
    def unreachable(name):
        raise MessageError('herdr_read_failed')
    rt.get = unreachable
    out = cli.execute(SimpleNamespace(command='overdue'), db, rt)
    assert out['requests'] == []


def test_overdue_pilot_destinations_matches_pilot_decisions():
    # Lista literal da decisão 12:09, fora deste repositório
    # (.herdr/* nunca é versionado — .gitignore:13 — por isso não lida aqui;
    # achado r179, P2/P3): os 10 spaces do piloto autorizados pelo coordenador em
    # DECISAO-COORDENADOR-ALVOS-PRODUTOR-VIGIA-20261117-1209.txt, a mesma lista
    # usada como read_targets no candidato da U10 em
    # .herdr/u10-vigia-targets-20261117-1300/.
    expected = {
        'coordenador', 'cerebro-exec', 'lastro-rust-exec', 'nixofiscal-exec',
        'khr-dre-exec', 'acervo-exec', 'agf-renda-exec', 'herdr-mesh-tools-exec',
        'trading-exec', 'mfc-exec',
        # 19/11 (U30, DECISAO-COORDENADOR-FONTE-U10-11-TARGETS-20261119-2344.txt): o vigia passa
        # a observar o trade-estatistico, o 11º alvo.
        'trade-estatistico-exec',
    }
    assert set(cli.OVERDUE_PILOT_DESTINATIONS) == expected
    # uma lista só: overdue, health --deferred e health --failed usam o mesmo objeto
    assert cli.OVERDUE_PILOT_DESTINATIONS is cli.PILOT_DESTINATIONS
    assert cli.DEFERRED_PILOT_DESTINATIONS is cli.PILOT_DESTINATIONS
    assert cli.FAILED_PILOT_DESTINATIONS is cli.PILOT_DESTINATIONS
    assert cli.OVERDUE_OBSERVER == cli.PILOT_OBSERVER == 'cerebro-vigia'


def test_overdue_lists_a_late_request_to_trade_estatistico_exec(env):
    db, rt = env
    db.send(endpoint('a'), endpoint('trade-estatistico-exec'), 'Build', 'x', 'k', now=0)
    rt.caller = lambda: endpoint('cerebro-vigia')
    rt.get = lambda name: endpoint(name)
    out = cli.execute(SimpleNamespace(command='overdue'), db, rt)
    assert [r['destination'] for r in out['requests']] == ['trade-estatistico-exec']


def test_sqlite_error_detail_names_the_failure_but_never_leaks_payload(tmp_path, monkeypatch, capsys):
    """11:27-11:30 de 18/11: `{"detail":"OperationalError"}` sem dizer se era trava ou corrupcao."""
    import sqlite3
    rt = SimpleNamespace(caller=lambda: endpoint('a'), scope='test')
    monkeypatch.setattr(cli, 'Runtime', lambda **kw: rt)

    def locked(*a, **k):
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(cli, 'Ledger', locked)
    assert cli.main(['--state-dir', str(tmp_path / 's'), 'inbox']) == 1
    err = capsys.readouterr().err
    assert 'OperationalError: database is locked' in err


def test_non_sqlite_oserror_detail_stays_type_only(tmp_path, monkeypatch, capsys):
    rt = SimpleNamespace(caller=lambda: endpoint('a'), scope='test')
    monkeypatch.setattr(cli, 'Runtime', lambda **kw: rt)

    def boom(*a, **k):
        raise OSError('/home/secret/path with body text')
    monkeypatch.setattr(cli, 'Ledger', boom)
    assert cli.main(['--state-dir', str(tmp_path / 's'), 'inbox']) == 1
    err = capsys.readouterr().err
    assert 'OSError' in err and 'secret' not in err
