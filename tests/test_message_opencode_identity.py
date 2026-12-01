"""Caller proof for commands that OpenCode runs through its shared service.

The command is not a descendant of the pane shell, so the proof comes from its own
ancestors: bash under opencode-pty, under `opencode serve --service`, under the user
systemd manager. The session id is read from the initial environment of the bash that
the service spawned, never from the caller's own environment.
"""
import copy
import os
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
import _herdr_message_runtime as module
from _herdr_message_ledger import MessageError
from test_message_ledger import endpoint

SESSION = 'ses_dcdba0df1ffeUaTU52hZ76YGD4'
PTY = '/home/u/.cache/opencode/bin/opencode-pty/0.6.0-x/opencode-pty'
SERVER = '/home/u/.local/share/mise/installs/opencode/2.4.3/node_modules/@opencode/cli/bin/opencode.exe'


def opencode_pane(name='oc', session=SESSION):
    info = endpoint(name)
    info['agent'] = 'opencode'
    info['agent_session'] = dict(kind='id', source='herdr:opencode', value=session)
    return info


@pytest.fixture
def world(monkeypatch):
    rt = module.Runtime(env={'HERDR_SOCKET_PATH': '/tmp/test-herdr-socket'})
    chain = {30: 's30', 20: 's20', 15: 's15', 12: 's12', 11: 's11'}
    observations = {
        30: dict(start='s30', ppid=20, exe='/usr/bin/python3', argv=['python3', 'herdr-message']),
        20: dict(start='s20', ppid=15, exe='/usr/bin/bash', argv=['bash']),
        15: dict(start='s15', ppid=12, exe=PTY, argv=['opencode-pty', 'daemon', '--name', 'n']),
        12: dict(start='s12', ppid=11, exe=SERVER, argv=['opencode', 'serve', '--service']),
        11: dict(start='s11', ppid=1, exe='/usr/lib/systemd/systemd', argv=['systemd', '--user'])}
    environments = {20: {'OPENCODE': ['1'], 'OPENCODE_SESSION_ID': [SESSION]}}
    info = opencode_pane()
    monkeypatch.setattr(module, 'ancestors', lambda: dict(chain))
    def observation(pid):
        if pid == 11:  # the real user manager hides /proc/PID/exe from its own user
            raise MessageError('identity_unproven: process observation unavailable')
        return copy.deepcopy(observations[pid])
    monkeypatch.setattr(module, 'process_observation', observation)
    monkeypatch.setattr(module, 'process_environment', lambda pid: copy.deepcopy(environments[pid]), raising=False)
    uid = os.getuid()
    unit = f'/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/herdr.service'
    cgroups = {30: unit, 20: unit, 15: unit, 12: unit,
               11: f'/user.slice/user-{uid}.slice/user@{uid}.service/init.scope'}
    monkeypatch.setattr(module, 'process_cgroup', lambda pid: cgroups[pid], raising=False)
    monkeypatch.setattr(module, 'opencode_trusted_paths', lambda: (
        Path('/home/u/.cache/opencode/bin/opencode-pty'), Path('/home/u/.local/share/mise/installs/opencode')), raising=False)
    monkeypatch.cgroups = cgroups
    monkeypatch.setattr(module, 'process_manager', lambda pid: dict(
        start=observations[pid]['start'], ppid=observations[pid]['ppid'],
        comm=Path(observations[pid]['exe']).name, argv=list(observations[pid]['argv'])), raising=False)
    def read(*args):
        if args[:2] == ('pane', 'process-info'):
            return {'process_info': {'shell_pid': 900, 'foreground_processes': [{'pid': 901}]}}
        return {'agents': [copy.deepcopy(info)]}
    monkeypatch.setattr(rt, 'read', read)
    monkeypatch.setattr(rt, 'get', lambda _: copy.deepcopy(info))
    monkeypatch.exes = {901: Path(SERVER)}
    monkeypatch.setattr(module, 'process_exe', lambda pid: monkeypatch.exes[pid] if pid in monkeypatch.exes else (_ for _ in ()).throw(MessageError('identity_unproven: process executable unavailable')), raising=False)
    monkeypatch.connected = [True]
    monkeypatch.seen = []
    def connected(clients, server):
        monkeypatch.seen.append((set(clients), server))
        value = monkeypatch.connected[0]
        if isinstance(value, list):
            return value.pop(0) if value else False
        return value
    monkeypatch.setattr(module, 'pane_connected_to_server', connected, raising=False)
    return rt, chain, observations, environments, info


def test_opencode_command_is_proven_by_its_own_ancestors(world):
    rt, chain, observations, environments, info = world
    assert rt.caller() == info


def test_callers_own_environment_cannot_choose_the_session(world, monkeypatch):
    rt, chain, observations, environments, info = world
    monkeypatch.setenv('OPENCODE_SESSION_ID', 'ses_forged0000000000000000')
    assert rt.caller() == info


def test_session_without_a_registered_opencode_pane_is_refused(world, monkeypatch):
    rt, chain, observations, environments, info = world
    environments[20]['OPENCODE_SESSION_ID'] = ['ses_unknown0000000000000000']
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_same_session_claimed_by_two_panes_is_refused(world, monkeypatch):
    rt, chain, observations, environments, info = world
    twin = opencode_pane('twin')
    monkeypatch.setattr(rt, 'read', lambda *a: {'agents': [copy.deepcopy(info), copy.deepcopy(twin)]})
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


@pytest.mark.parametrize('agent,source', [('codex', 'herdr:opencode'), ('opencode', 'herdr:codex')])
def test_only_an_opencode_session_from_the_opencode_integration_counts(world, monkeypatch, agent, source):
    rt, chain, observations, environments, info = world
    info['agent'] = agent
    info['agent_session']['source'] = source
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_pty_daemon_started_by_the_caller_is_refused(world):
    rt, chain, observations, environments, info = world
    observations[12].update(exe='/usr/bin/bash', argv=['bash'])
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_server_not_under_the_user_manager_is_refused(world):
    rt, chain, observations, environments, info = world
    observations[11].update(exe='/usr/bin/bash', argv=['bash'])
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_server_without_service_flag_is_refused(world):
    rt, chain, observations, environments, info = world
    observations[12]['argv'] = ['opencode', 'serve']
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


@pytest.mark.parametrize('values', [[], [SESSION, 'ses_other0000000000000000'], ['not-a-session'], ['']])
def test_missing_duplicate_or_malformed_session_is_refused(world, monkeypatch, values):
    rt, chain, observations, environments, info = world
    environments[20]['OPENCODE_SESSION_ID'] = values
    # A pane registered under the first value would match if the format were not checked.
    if values and values[0] != SESSION:
        info['agent_session']['value'] = values[0]
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_session_changing_between_reads_of_the_proof_is_refused(world, monkeypatch):
    rt, chain, observations, environments, info = world
    reads = [0]

    def changing(pid):
        reads[0] += 1
        return {'OPENCODE': ['1'], 'OPENCODE_SESSION_ID': [SESSION if reads[0] == 1 else 'ses_other0000000000000000']}
    monkeypatch.setattr(module, 'process_environment', changing)
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_second_pane_claiming_the_session_after_the_first_read_is_refused(world, monkeypatch):
    rt, chain, observations, environments, info = world
    lists = [0]

    def read(*args):
        if args[:2] == ('pane', 'process-info'):
            return {'process_info': {'shell_pid': 900, 'foreground_processes': [{'pid': 901}]}}
        if args[:2] != ('agent', 'list'):
            return {}
        lists[0] += 1  # 1: pane path, 2: opencode path, 3: final re-read
        return {'agents': [copy.deepcopy(info)] + ([copy.deepcopy(opencode_pane('twin'))] if lists[0] > 2 else [])}
    monkeypatch.setattr(rt, 'read', read)
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_command_must_be_a_direct_child_of_the_service_shell_chain(world):
    rt, chain, observations, environments, info = world
    chain.pop(20)
    observations[30]['ppid'] = 15
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


@pytest.mark.parametrize('field', ['start', 'ppid', 'exe', 'argv'])
def test_process_change_during_the_proof_is_refused(world, monkeypatch, field):
    rt, chain, observations, environments, info = world
    reads = {}

    def snapshot(pid):
        reads[pid] = reads.get(pid, 0) + 1
        result = copy.deepcopy(observations[pid])
        if pid == 12 and reads[pid] > 1:
            result[field] = {'start': 'new', 'ppid': 1, 'exe': '/different', 'argv': ['x']}[field]
        return result
    monkeypatch.setattr(module, 'process_observation', snapshot)
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


@pytest.mark.parametrize('field', ['terminal_id', 'pane_id', 'cwd'])
def test_pane_change_after_the_proof_is_refused(world, monkeypatch, field):
    rt, chain, observations, environments, info = world
    changed = copy.deepcopy(info)
    changed[field] = 'replacement'
    monkeypatch.setattr(rt, 'get', Mock(side_effect=[info, changed]))
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_other_agents_never_get_the_opencode_path(world):
    """A Codex-style host ancestor is still refused; the new path is OpenCode only."""
    rt, chain, observations, environments, info = world
    observations[15].update(exe='/native/codex', argv=['codex', 'app-server'])
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_process_environment_reads_only_the_initial_environment(tmp_path, monkeypatch):
    root = tmp_path / 'proc'
    d = root / '20'
    d.mkdir(parents=True)
    (d / 'environ').write_bytes(b'A=1\0OPENCODE_SESSION_ID=' + SESSION.encode() + b'\0OPENCODE_SESSION_ID=ses_b\0')
    monkeypatch.setattr(module, 'PROC_ROOT', root)
    result = module.process_environment(20)
    assert result['OPENCODE_SESSION_ID'] == [SESSION, 'ses_b']
    assert 'A' not in result
    (d / 'environ').write_bytes(b'x' * (1 << 21))
    with pytest.raises(MessageError, match='identity_unproven'):
        module.process_environment(20)


def test_unreadable_ancestor_without_an_opencode_daemon_keeps_the_original_refusal(world, monkeypatch):
    rt, chain, observations, environments, info = world
    observations[15].update(exe='/usr/bin/bash', argv=['bash'])
    with pytest.raises(MessageError) as raised:
        rt.caller()
    assert 'opencode' not in str(raised.value)
    assert 'identity_unproven' in str(raised.value)


def test_user_manager_reader_does_not_need_the_executable_link(tmp_path, monkeypatch):
    root = tmp_path / 'proc'
    d = root / '11'
    d.mkdir(parents=True)
    (d / 'stat').write_text('11 (systemd) ' + ' '.join(['S', '1', *(['0'] * 17), '77']))
    (d / 'cmdline').write_bytes(b'/usr/lib/systemd/systemd\0--user\0')
    (d / 'comm').write_text('systemd\n')
    monkeypatch.setattr(module, 'PROC_ROOT', root)
    assert module.process_manager(11) == dict(start='77', ppid=1, comm='systemd',
                                              argv=['/usr/lib/systemd/systemd', '--user'])
    (d / 'cmdline').write_bytes(b'x' * 65537)
    with pytest.raises(MessageError, match='identity_unproven'):
        module.process_manager(11)


def test_user_manager_replaced_during_the_proof_is_refused(world):
    rt, chain, observations, environments, info = world
    observations[11]['start'] = 'reused-pid'
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_unit_made_by_systemd_run_is_refused(world, monkeypatch):
    """The forgery both reviewers reproduced: copies named opencode and opencode-pty."""
    rt, chain, observations, environments, info = world
    for pid in (20, 15, 12):
        monkeypatch.cgroups[pid] = f'/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service/app.slice/run-u99.service'
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


@pytest.mark.parametrize('pid', [20, 15, 12])
def test_any_link_outside_the_herdr_unit_is_refused(world, monkeypatch, pid):
    rt, chain, observations, environments, info = world
    monkeypatch.cgroups[pid] = '/user.slice/user-1000.slice/session-2.scope'
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_manager_outside_init_scope_is_refused(world, monkeypatch):
    rt, chain, observations, environments, info = world
    monkeypatch.cgroups[11] = '/user.slice/user-1000.slice/user@1000.service/app.slice/x.service'
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


@pytest.mark.parametrize('pid,exe', [(15, '/tmp/forge/opencode-pty'), (12, '/tmp/forge/opencode')])
def test_binaries_outside_the_installed_paths_are_refused(world, pid, exe):
    rt, chain, observations, environments, info = world
    observations[pid]['exe'] = exe
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_installed_path_prefix_must_be_a_real_parent_directory(world):
    rt, chain, observations, environments, info = world
    observations[12]['exe'] = '/home/u/.local/share/mise/installs/opencode-evil/opencode.exe'
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


@pytest.mark.parametrize('final', ['missing', 'diverges', 'duplicated'])
def test_final_list_must_agree_with_the_selected_pane(world, monkeypatch, final):
    rt, chain, observations, environments, info = world
    lists = [0]

    def read(*args):
        if args[:2] == ('pane', 'process-info'):
            return {'process_info': {'shell_pid': 900, 'foreground_processes': [{'pid': 901}]}}
        if args[:2] != ('agent', 'list'):
            return {}
        lists[0] += 1
        if lists[0] < 3:
            return {'agents': [copy.deepcopy(info)]}
        if final == 'missing':
            return {'agents': []}
        moved = copy.deepcopy(info)
        if final == 'diverges':
            moved['cwd'] = '/elsewhere'
            return {'agents': [moved]}
        return {'agents': [copy.deepcopy(info), moved]}
    monkeypatch.setattr(rt, 'read', read)
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_opaque_bytes_in_an_unrelated_variable_do_not_break_the_proof(tmp_path, monkeypatch):
    root = tmp_path / 'proc'
    d = root / '20'
    d.mkdir(parents=True)
    (d / 'environ').write_bytes(b'JUNK=\xff\xfe\0OPENCODE=1\0OPENCODE_SESSION_ID=' + SESSION.encode() + b'\0')
    monkeypatch.setattr(module, 'PROC_ROOT', root)
    assert module.process_environment(20) == {'OPENCODE': ['1'], 'OPENCODE_SESSION_ID': [SESSION]}
    (d / 'environ').write_bytes(b'OPENCODE=1\0OPENCODE_SESSION_ID=\xff\0')
    with pytest.raises(MessageError, match='identity_unproven'):
        module.process_environment(20)


def test_cgroup_reader_requires_a_single_unified_line(tmp_path, monkeypatch):
    root = tmp_path / 'proc'
    d = root / '12'
    d.mkdir(parents=True)
    monkeypatch.setattr(module, 'PROC_ROOT', root)
    (d / 'cgroup').write_text('0::/a/b.service\n')
    assert module.process_cgroup(12) == '/a/b.service'
    for bad in ('1:name=systemd:/a\n0::/a\n', '', '3:cpu:/x\n'):
        (d / 'cgroup').write_text(bad)
        with pytest.raises(MessageError, match='identity_unproven'):
            module.process_cgroup(12)


def test_second_opencode_pane_closes_the_path(world, monkeypatch):
    """One service, two panes: a command of either could claim the other's session."""
    rt, chain, observations, environments, info = world
    other = opencode_pane('other', 'ses_other0000000000000000')

    def read(*args):
        if args[:2] == ('pane', 'process-info'):
            return {'process_info': {'shell_pid': 900}}
        return {'agents': [copy.deepcopy(info), copy.deepcopy(other)]}
    monkeypatch.setattr(rt, 'read', read)
    with pytest.raises(MessageError, match='more than one opencode pane'):
        rt.caller()


def test_pane_without_a_connection_to_the_chain_server_is_refused(world, monkeypatch):
    rt, chain, observations, environments, info = world
    monkeypatch.connected[0] = False
    with pytest.raises(MessageError, match='not connected to the service'):
        rt.caller()


@pytest.mark.parametrize('broker', ['codex-app-server', 'managed-daemon'])
def test_known_broker_between_caller_and_service_is_refused(world, broker):
    """A broker the pane proof refuses must not be accepted through the OpenCode chain."""
    rt, chain, observations, environments, info = world
    if broker == 'codex-app-server':
        observations[20].update(exe='/native/codex', argv=['codex', 'app-server'])
    else:
        observations[20].update(exe='/home/u/.codex/app-server-daemon/codex', argv=['codex'])
    with pytest.raises(MessageError, match='brokered_execution_requires_client_binding'):
        rt.caller()


def _fake_proc(tmp_path, monkeypatch, *, client_connects=True, server_owns_peer=True, state='01'):
    root = tmp_path / 'proc'
    (root / 'net').mkdir(parents=True)

    def process(pid, ppid, sockets):
        d = root / str(pid)
        (d / 'fd').mkdir(parents=True)
        (d / 'stat').write_text(f'{pid} (x) ' + ' '.join(['S', str(ppid), *(['0'] * 17), '1']))
        for n, inode in enumerate(sockets):
            (d / 'fd' / str(n)).symlink_to(f'socket:[{inode}]')
    process(900, 1, [])                      # pane shell
    process(901, 900, ['111'])               # tui client under the shell
    process(305, 1, ['222', '333'])          # service: listener and accepted end
    process(400, 1, ['999'])                 # unrelated
    header = '  sl local_address rem_address st tx_queue rx_queue tr tm->when retrnsmt uid timeout inode\n'
    rows = [f' 0: 0100007F:C0A8 0100007F:BEEF {state} 00000000:00000000 00:00000000 00000000 1000 0 111' if client_connects else ' 0: 0100007F:C0A8 0100007F:BEEF 01 00000000:00000000 00:00000000 00000000 1000 0 999',
            ' 1: 0100007F:BEEF 0100007F:C0A8 01 00000000:00000000 00:00000000 00000000 1000 0 ' + ('333' if server_owns_peer else '888'),
            ' 2: 0100007F:BEEF 00000000:0000 0A 00000000:00000000 00:00000000 00000000 1000 0 222']
    (root / 'net' / 'tcp').write_text(header + '\n'.join(rows) + '\n')
    monkeypatch.setattr(module, 'PROC_ROOT', root)


def test_connection_between_pane_client_and_server_is_proven_by_inode(tmp_path, monkeypatch):
    _fake_proc(tmp_path, monkeypatch)
    assert module.pane_connected_to_server({901}, 305) is True


def test_client_outside_the_pane_does_not_count(tmp_path, monkeypatch):
    _fake_proc(tmp_path, monkeypatch, client_connects=False)
    assert module.pane_connected_to_server({901}, 305) is False


def test_peer_end_not_owned_by_the_server_does_not_count(tmp_path, monkeypatch):
    _fake_proc(tmp_path, monkeypatch, server_owns_peer=False)
    assert module.pane_connected_to_server({901}, 305) is False


def test_connection_that_is_not_established_does_not_count(tmp_path, monkeypatch):
    _fake_proc(tmp_path, monkeypatch, state='06')
    assert module.pane_connected_to_server({901}, 305) is False


def test_connection_held_by_a_process_that_is_not_a_pane_foreground_client_does_not_count(tmp_path, monkeypatch):
    _fake_proc(tmp_path, monkeypatch)
    assert module.pane_connected_to_server({900}, 305) is False
    assert module.pane_connected_to_server({400}, 305) is False


@pytest.mark.parametrize('value', [None, [], 'x', {'shell_pid': 0, 'foreground_processes': []},
                                   {'shell_pid': 900, 'foreground_processes': 'x'},
                                   {'shell_pid': 900, 'foreground_processes': [{'pid': None}]},
                                   {'shell_pid': 900, 'foreground_processes': []}])
def test_malformed_pane_process_info_is_a_structured_refusal(world, monkeypatch, value):
    rt, chain, observations, environments, info = world

    def read(*args):
        if args[:2] == ('pane', 'process-info'):
            return {'process_info': value}
        return {'agents': [copy.deepcopy(info)]}
    monkeypatch.setattr(rt, 'read', read)
    with pytest.raises(MessageError, match='identity_unproven'):
        rt.caller()


def test_second_opencode_pane_appearing_only_in_the_final_list_is_refused(world, monkeypatch):
    rt, chain, observations, environments, info = world
    other = opencode_pane('other', 'ses_other0000000000000000')
    lists = [0]

    def read(*args):
        if args[:2] == ('pane', 'process-info'):
            return {'process_info': {'shell_pid': 900, 'foreground_processes': [{'pid': 901}]}}
        lists[0] += 1
        return {'agents': [copy.deepcopy(info)] + ([copy.deepcopy(other)] if lists[0] > 2 else [])}
    monkeypatch.setattr(rt, 'read', read)
    with pytest.raises(MessageError, match='more than one opencode pane'):
        rt.caller()


def test_connection_that_vanishes_before_acceptance_is_refused(world, monkeypatch):
    rt, chain, observations, environments, info = world
    monkeypatch.connected[0] = [True, False]
    with pytest.raises(MessageError, match='not connected to the service'):
        rt.caller()


def test_server_is_the_validated_pid_even_if_another_link_has_serve_as_argument(world, monkeypatch):
    rt, chain, observations, environments, info = world
    observations[20]['argv'] = ['bash', 'serve']
    assert rt.caller() == info
    assert monkeypatch.seen and all(server == 12 and clients == {901} for clients, server in monkeypatch.seen)


def test_server_pid_that_changes_between_observations_is_refused(world, monkeypatch):
    rt, chain, observations, environments, info = world
    real = module.opencode_command
    calls = [0]

    def shifting(c):
        result = real(c)
        calls[0] += 1
        if calls[0] > 1 and result:
            result = dict(result, server=result['server'] + 1)
        return result
    monkeypatch.setattr(module, 'opencode_command', shifting)
    with pytest.raises(MessageError, match='process context changed'):
        rt.caller()


def test_non_positive_shell_pid_is_refused(world, monkeypatch):
    rt, chain, observations, environments, info = world

    def read(*args):
        if args[:2] == ('pane', 'process-info'):
            return {'process_info': {'shell_pid': -5, 'foreground_processes': [{'pid': 901}]}}
        return {'agents': [copy.deepcopy(info)]}
    monkeypatch.setattr(rt, 'read', read)
    with pytest.raises(MessageError, match='shell not observed'):
        rt.caller()


def test_foreground_process_that_is_not_the_installed_opencode_client_does_not_count(world, monkeypatch):
    rt, chain, observations, environments, info = world
    monkeypatch.exes[901] = Path('/tmp/evil/opencode')
    with pytest.raises(MessageError, match='not connected to the service'):
        rt.caller()


def test_foreground_process_with_unreadable_executable_does_not_count(world, monkeypatch):
    rt, chain, observations, environments, info = world
    monkeypatch.exes.clear()
    with pytest.raises(MessageError, match='not connected to the service'):
        rt.caller()
