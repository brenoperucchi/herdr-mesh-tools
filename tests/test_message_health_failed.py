"""herdr-message health --failed: entregas failed por destino para o observador, só metadados.

Pedido do cerebro-exec fc31dbe1 (19/11): o vigia não via as failed ao coordenador vindas de
outros remetentes. Leitura só de metadados, mesma visibilidade do `health --deferred`."""
import importlib.util
from importlib.machinery import SourceFileLoader
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
from _herdr_message_ledger import (FAILED_LIST_LIMIT, FAILED_WINDOW_SECONDS, Ledger, MessageError,
                                   short_reason)
from test_message_ledger import endpoint

BIN = Path(__file__).resolve().parents[1] / 'bin/herdr-message'
loader = SourceFileLoader('message_cli_health_failed', str(BIN))
spec = importlib.util.spec_from_loader(loader.name, loader)
cli = importlib.util.module_from_spec(spec)
loader.exec_module(cli)

NOW = 2_000_000
DAY = 24 * 3600
WATCHER = SimpleNamespace(caller=lambda: {**endpoint('vigia'), 'name': 'cerebro-vigia'})


@pytest.fixture
def db(tmp_path):
    with Ledger(tmp_path / 'state', 'test') as ledger:
        yield ledger


def fail(db, key, *, to='coordenador', sender='a', at=NOW - 60, reason='delivery_deadline_exceeded',
         subject='Assunto reservado'):
    m = db.send(endpoint(sender), endpoint(to), subject, 'corpo secreto', key, now=at - 10, requires_reply=False)
    db.fail(m['id'], reason, now=at)
    return m['id']


def args(**kw):
    return SimpleNamespace(**{'command': 'health', 'deferred': False, 'failed': True, 'since': None, **kw})


def run(db, caller, **kw):
    return cli.execute(args(**kw), db, caller)


def test_observer_sees_failed_of_every_sender_to_the_pilot_without_content(db, monkeypatch):
    monkeypatch.setattr(cli, 'healthy', lambda _: True)
    first = fail(db, 'k1', sender='a', at=NOW - 300)
    second = fail(db, 'k2', sender='b', at=NOW - 100, reason='endpoint_changed')
    import time
    monkeypatch.setattr(time, 'time', lambda: NOW)
    out = run(db, WATCHER)
    assert out['code'] == 'worker_healthy'
    [row] = out['failed']
    assert row['destination'] == 'coordenador' and row['failed'] == 2 and row['truncated'] is False
    assert [e['id'] for e in row['entries']] == [second, first]
    assert row['entries'][0] == dict(id=second, failed_at=NOW - 100, reason='endpoint_changed')
    dumped = json.dumps(out)
    for secret in ('Assunto reservado', 'corpo secreto', 'k1', 'k2', 'sender', 'subject', 'key'):
        assert secret not in dumped
    assert set(row) == {'destination', 'failed', 'entries', 'truncated'}
    assert set(row['entries'][0]) == {'id', 'failed_at', 'reason'}


def test_observer_never_sees_destinations_outside_the_pilot_and_others_only_their_own(db, monkeypatch):
    import time
    monkeypatch.setattr(time, 'time', lambda: NOW)
    fail(db, 'k1', to='coordenador')
    fail(db, 'k2', to='guardian-exec')
    fail(db, 'k3', to='fora-do-piloto-exec')
    assert [r['destination'] for r in run(db, WATCHER)['failed']] == ['coordenador']
    own = SimpleNamespace(caller=lambda: endpoint('guardian-exec'))
    assert [r['destination'] for r in run(db, own)['failed']] == ['guardian-exec']
    stranger = SimpleNamespace(caller=lambda: endpoint('a'))
    assert run(db, stranger)['failed'] == []


def test_trade_estatistico_is_in_the_single_shared_pilot_list(db, monkeypatch):
    import time
    monkeypatch.setattr(time, 'time', lambda: NOW)
    assert 'trade-estatistico-exec' in cli.PILOT_DESTINATIONS
    assert cli.DEFERRED_PILOT_DESTINATIONS is cli.PILOT_DESTINATIONS
    assert cli.FAILED_PILOT_DESTINATIONS is cli.PILOT_DESTINATIONS
    fail(db, 'k1', to='trade-estatistico-exec')
    assert [r['destination'] for r in run(db, WATCHER)['failed']] == ['trade-estatistico-exec']


def test_default_window_is_seven_days_and_since_narrows_it(db, monkeypatch):
    import time
    monkeypatch.setattr(time, 'time', lambda: NOW)
    assert FAILED_WINDOW_SECONDS == 7 * DAY and FAILED_LIST_LIMIT == 50
    old = fail(db, 'old', at=NOW - 8 * DAY)
    edge = fail(db, 'edge', at=NOW - 6 * DAY)
    recent = fail(db, 'recent', at=NOW - 120)
    ids = lambda **kw: [e['id'] for r in run(db, WATCHER, **kw)['failed'] for e in r['entries']]
    assert ids() == [recent, edge] and old not in ids()
    assert ids(since=600) == [recent]
    assert ids(since=9 * DAY) == [recent, edge, old]
    assert run(db, WATCHER, since=30)['failed'] == []


@pytest.mark.parametrize('bad', [0, -5, True, 1.5, '60', 10 ** 400])
def test_invalid_since_is_refused(db, bad):
    with pytest.raises(MessageError, match='invalid_since'):
        run(db, WATCHER, since=bad)


def test_since_without_failed_is_refused_and_plain_health_has_no_failed_field(db, monkeypatch):
    monkeypatch.setattr(cli, 'healthy', lambda _: True)
    with pytest.raises(MessageError, match='since_requires_failed'):
        cli.execute(SimpleNamespace(command='health', deferred=False, failed=False, since=60), db, WATCHER)
    out = cli.execute(SimpleNamespace(command='health', deferred=False, failed=False, since=None), db, WATCHER)
    assert out == dict(code='worker_healthy')
    # old callers that never knew about --failed keep working
    assert cli.execute(SimpleNamespace(command='health', deferred=False), db, WATCHER) == dict(code='worker_healthy')


def test_cap_per_destination_keeps_the_newest_and_reports_the_total(db, monkeypatch):
    import time
    monkeypatch.setattr(time, 'time', lambda: NOW)
    ids = [fail(db, f'k{i}', at=NOW - 1000 + i) for i in range(FAILED_LIST_LIMIT + 7)]
    other = fail(db, 'other', to='cerebro-exec', at=NOW - 5000)
    out = {r['destination']: r for r in run(db, WATCHER)['failed']}
    row = out['coordenador']
    assert row['failed'] == FAILED_LIST_LIMIT + 7 and row['truncated'] is True
    assert [e['id'] for e in row['entries']] == list(reversed(ids))[:FAILED_LIST_LIMIT]
    assert out['cerebro-exec']['failed'] == 1 and out['cerebro-exec']['truncated'] is False
    assert out['cerebro-exec']['entries'][0]['id'] == other
    # most recent failure first across destinations
    assert [r['destination'] for r in run(db, WATCHER)['failed']] == ['coordenador', 'cerebro-exec']


def test_reason_is_a_code_never_free_text():
    assert short_reason('delivery_deadline_exceeded') == 'delivery_deadline_exceeded'
    assert short_reason('endpoint_changed: pane abc') == 'endpoint_changed'
    assert short_reason('Algum texto livre com segredo') == 'other'
    assert short_reason('x' * 200) == 'other'
    assert short_reason('') == 'other' and short_reason(None) == 'other'


def test_failure_without_a_failed_event_uses_the_update_time(db, monkeypatch):
    """A direct UPDATE with no failure event at all: messages.updated is the last resort."""
    import time
    monkeypatch.setattr(time, 'time', lambda: NOW)
    m = db.send(endpoint('a'), endpoint('coordenador'), 'S', 'corpo', 'k', now=NOW - 500, requires_reply=False)
    db.db.execute("UPDATE messages SET transport='failed',reason='superseded_by_reply',updated=? WHERE id=?",
                  (NOW - 200, m['id']))
    [row] = run(db, WATCHER)['failed']
    assert row['entries'] == [dict(id=m['id'], failed_at=NOW - 200, reason='superseded_by_reply')]


def test_reply_that_supersedes_a_pending_request_keeps_the_original_failure_time(db, monkeypatch):
    """r217: entregar o reply depois regrava messages.updated do pedido; a hora da falha é a do evento."""
    import time
    monkeypatch.setattr(time, 'time', lambda: NOW)
    t0 = NOW - 8 * DAY
    request = db.send(endpoint('a'), endpoint('coordenador'), 'S', 'corpo', 'req', now=t0 - 10, requires_reply=True)['id']
    reply = db.reply(request, endpoint('coordenador'), 'resposta', 'rep', now=t0)['id']
    assert db.get(request)['transport'] == 'failed' and db.get(request)['reason'] == 'superseded_by_reply'
    assert run(db, WATCHER)['failed'] == []
    # the reply is only delivered much later, which rewrites the original request's `updated`
    token = db.begin(reply, now=NOW - 100)
    db.finish(reply, token, 'submitted', now=NOW - 100)
    assert db.get(request)['updated'] == NOW - 100
    assert run(db, WATCHER)['failed'] == []
    assert run(db, WATCHER, since=9 * DAY)['failed'][0]['entries'] == [
        dict(id=request, failed_at=t0, reason='superseded_by_reply')]


def test_failed_delivery_to_a_message_that_did_not_fail_is_not_listed(db, monkeypatch):
    import time
    monkeypatch.setattr(time, 'time', lambda: NOW)
    db.send(endpoint('a'), endpoint('coordenador'), 'S', 'corpo', 'k', now=NOW - 500, requires_reply=False)
    assert run(db, WATCHER)['failed'] == []


def test_reading_writes_nothing_and_needs_a_proven_caller(db, monkeypatch):
    import time
    monkeypatch.setattr(time, 'time', lambda: NOW)
    fail(db, 'k1')
    count = lambda: [db.db.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in ('messages', 'events', 'meta')]
    before, snapshot = count(), db.db.execute('SELECT id,transport,reason,updated FROM messages').fetchall()
    run(db, WATCHER)
    assert count() == before
    assert db.db.execute('SELECT id,transport,reason,updated FROM messages').fetchall() == snapshot

    def no_proof():
        raise MessageError('identity_unproven')

    with pytest.raises(MessageError, match='identity_unproven'):
        run(db, SimpleNamespace(caller=no_proof))


def test_help_documents_failed_and_since():
    out = subprocess.run([sys.executable, str(BIN), 'health', '--help'], capture_output=True, text=True, check=True).stdout
    assert '--failed' in out and '--since' in out
