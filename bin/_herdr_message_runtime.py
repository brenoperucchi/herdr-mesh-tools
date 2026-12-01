"""Observed local caller and guarded CLI transport. No lifecycle wait, no input clearing."""
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import shlex
import tempfile
import subprocess
from contextlib import contextmanager, ExitStack

import _herdr_dispatch as core
from _herdr_message_ledger import MessageError, REQUEST_SEND_TIMEOUT, encode, endpoint, human_duration, same_endpoint
from _herdr_physical_lock import physical_lock

CONTEXT_KEYS = {'HERDR_ENV', 'HERDR_PANE_ID', 'HERDR_SOCKET_PATH', 'HERDR_CONFIG_PATH',
                'HERDR_WORKSPACE_ID', 'HERDR_TAB_ID'}
SAFE_REFUSALS = {'empty_agent_prompt', 'agent_blocked', 'agent_not_ready', 'agent_not_found'}
PROC_ROOT = Path('/proc')


def ancestors():
    """PID + start time, not names or a caller-supplied --from. Linux local only."""
    result = {}
    pid = os.getpid()
    for _ in range(64):
        try:
            raw = Path(f'/proc/{pid}/stat').read_text()
            fields = raw[raw.rfind(')') + 2:].split()
            parent, started = int(fields[1]), fields[19]
            result[pid] = started
        except (OSError, ValueError, IndexError) as exc:
            raise MessageError('identity_unproven: process ancestry unavailable') from exc
        if parent <= 1:
            return result
        pid = parent
    raise MessageError('identity_unproven: process ancestry too deep')


def process_observation(pid):
    """Bounded kernel observation; no environment or caller-supplied identity."""
    directory = PROC_ROOT / str(pid)
    try:
        if directory.stat().st_uid != os.getuid():
            raise MessageError('identity_unproven: foreign process owner')
        before = (directory / 'stat').read_text()
        fields = before[before.rfind(')') + 2:].split()
        with (directory / 'cmdline').open('rb') as stream:
            raw = stream.read(65537)
        if len(raw) > 65536 or not raw:
            raise MessageError('identity_unproven: process command unavailable')
        observed = dict(start=fields[19], ppid=int(fields[1]),
                        exe=os.readlink(directory / 'exe'),
                        argv=[v.decode('utf-8') for v in raw.split(b'\0') if v])
        after = (directory / 'stat').read_text()
        again = after[after.rfind(')') + 2:].split()
        if (observed['start'], observed['ppid']) != (again[19], int(again[1])):
            raise MessageError('identity_unproven: process changed')
        return observed
    except (OSError, ValueError, IndexError, UnicodeError) as exc:
        raise MessageError('identity_unproven: process observation unavailable') from exc


def is_brokered(observed):
    """A shared app-server proves its host, never the client that asked for the command."""
    executable = observed['exe'].removesuffix(' (deleted)')
    native_codex = Path(executable).name in ('codex', 'codex.exe')
    return ('/app-server-daemon/' in executable or
            (native_codex and ('app-server' in observed['argv'][1:] or
                               '--managed-daemon' in observed['argv'][1:])))


def caller_path(chain, foreground, shell):
    """An app-server ancestor proves its host, never its requesting client.

    No private-server exception is inferred from flags. Supporting a broker
    requires a separate verified request-to-client binding.
    """
    hits = set(chain).intersection(foreground)
    if len(hits) != 1:
        raise MessageError('identity_unproven: ambiguous foreground ancestry')
    target = next(iter(hits))
    if target == shell or shell not in chain:
        raise MessageError('identity_unproven: invalid foreground ownership')
    observations = {}
    ordered = list(chain)
    if ordered.index(target) >= ordered.index(shell):
        raise MessageError('identity_unproven: invalid process order')
    for i, pid in enumerate(ordered):
        observed = process_observation(pid)
        if observed['start'] != chain[pid]:
            raise MessageError('identity_unproven: process identity changed')
        if i + 1 < len(ordered) and observed['ppid'] != ordered[i + 1]:
            raise MessageError('identity_unproven: process ancestry changed')
        if is_brokered(observed):
            raise MessageError('identity_unproven: brokered_execution_requires_client_binding')
        observations[pid] = observed
        if pid == target:
            if observed['ppid'] != shell:
                raise MessageError('identity_unproven: indirect_foreground_ancestry')
        if pid == shell:
            return observations
    raise MessageError('identity_unproven: foreground not observed')


def unique_caller_session(candidate, agents):
    for info in agents:
        if not isinstance(info, dict) or not isinstance(info.get('pane_id'), str) or not info['pane_id']:
            raise MessageError('identity_unproven: invalid agent observation')
        if info['pane_id'] == candidate['pane_id']:
            continue
        session = info.get('agent_session')
        if (isinstance(session, dict) and info.get('agent') == candidate['agent'] and
                {k: session.get(k) for k in ('kind', 'source', 'value')} == candidate['agent_session']):
            raise MessageError('identity_unproven: session_claimed_by_multiple_panes')


def process_manager(pid):
    """Kernel observation of the user systemd manager, which hides /proc/PID/exe.

    Same sampling as process_observation but identified by comm and argv instead.
    """
    directory = PROC_ROOT / str(pid)
    try:
        if directory.stat().st_uid != os.getuid():
            raise MessageError('identity_unproven: foreign process owner')
        before = (directory / 'stat').read_text()
        fields = before[before.rfind(')') + 2:].split()
        with (directory / 'cmdline').open('rb') as stream:
            raw = stream.read(65537)
        if len(raw) > 65536 or not raw:
            raise MessageError('identity_unproven: process command unavailable')
        observed = dict(start=fields[19], ppid=int(fields[1]),
                        comm=(directory / 'comm').read_text().strip(),
                        argv=[v.decode('utf-8') for v in raw.split(b'\0') if v])
        after = (directory / 'stat').read_text()
        again = after[after.rfind(')') + 2:].split()
        if (observed['start'], observed['ppid']) != (again[19], int(again[1])):
            raise MessageError('identity_unproven: process changed')
        return observed
    except (OSError, ValueError, IndexError, UnicodeError) as exc:
        raise MessageError('identity_unproven: process observation unavailable') from exc


def process_environment(pid):
    """Initial environment of an ancestor as the kernel recorded it at exec.

    A descendant cannot change it, so unlike its own environment it is not caller input.
    Only the two names the proof uses are decoded; every other value is ignored, bytes
    included. Values are lists so a duplicated key is visible instead of resolved.
    """
    directory = PROC_ROOT / str(pid)
    try:
        if directory.stat().st_uid != os.getuid():
            raise MessageError('identity_unproven: foreign process owner')
        with (directory / 'environ').open('rb') as stream:
            raw = stream.read(1 << 20 | 1)
        if len(raw) > 1 << 20:
            raise MessageError('identity_unproven: process environment unavailable')
        result = {}
        for pair in raw.split(b'\0'):
            key, sep, value = pair.partition(b'=')
            if sep and key in (b'OPENCODE', b'OPENCODE_SESSION_ID'):
                result.setdefault(key.decode('ascii'), []).append(value.decode('utf-8'))
        return result
    except (OSError, ValueError, UnicodeError) as exc:
        raise MessageError('identity_unproven: process environment unavailable') from exc


def process_cgroup(pid):
    """cgroup v2 path of a process, the unit systemd placed it in."""
    try:
        lines = (PROC_ROOT / str(pid) / 'cgroup').read_text().splitlines()
    except (OSError, UnicodeError) as exc:
        raise MessageError('identity_unproven: process cgroup unavailable') from exc
    if len(lines) != 1 or not lines[0].startswith('0::/'):
        raise MessageError('identity_unproven: process cgroup unavailable')
    return lines[0][3:]


def opencode_trusted_paths():
    """Where the real binaries live, from the account database and not from HOME."""
    import pwd
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    return (home / '.cache/opencode/bin/opencode-pty', home / '.local/share/mise/installs/opencode')


def process_exe(pid):
    try:
        return Path(os.readlink(PROC_ROOT / str(pid) / 'exe').removesuffix(' (deleted)'))
    except OSError as exc:
        raise MessageError('identity_unproven: process executable unavailable') from exc


def _tcp_entries():
    """(local, remote, state, inode) of every TCP socket the kernel lists."""
    entries = []
    for name in ('tcp', 'tcp6'):
        try:
            lines = (PROC_ROOT / 'net' / name).read_text().splitlines()[1:]
        except (OSError, UnicodeError):
            continue
        for line in lines:
            fields = line.split()
            if len(fields) > 9:
                entries.append((fields[1], fields[2], fields[3], fields[9]))
    return entries


def _socket_inodes(pid):
    inodes = set()
    try:
        for link in (PROC_ROOT / str(pid) / 'fd').iterdir():
            try:
                target = os.readlink(link)
            except OSError:
                continue
            if target.startswith('socket:[') and target.endswith(']'):
                inodes.add(target[8:-1])
    except OSError as exc:
        raise MessageError('identity_unproven: process sockets unavailable') from exc
    return inodes


def pane_connected_to_server(client_pids, server_pid):
    """True when one of the pane's foreground processes holds the client end of a TCP
    connection whose other end belongs to the server in the chain. Both ends are matched
    by their 4-tuple and by inode; only the listed processes count, not the whole tree.
    """
    entries = _tcp_entries()
    server_inodes = _socket_inodes(server_pid)
    client_inodes = set()
    for pid in client_pids:
        try:
            client_inodes |= _socket_inodes(pid)
        except MessageError:
            continue
    established = [e for e in entries if e[2] == '01']
    by_tuple = {(e[0], e[1]): e[3] for e in established}
    for local, remote, _, inode in established:
        if inode in client_inodes and by_tuple.get((remote, local)) in server_inodes:
            return True
    return False


OPENCODE_SESSION = re.compile(r'^ses_[A-Za-z0-9]{8,64}$')


def opencode_command(chain):
    """Session of a command that OpenCode ran through its service, or None.

    Requires: command -> ... -> bash -> opencode-pty daemon -> `opencode serve
    --service` -> user systemd manager, all owned by this user and consecutive in the
    chain. The session id comes from the initial environment of the bash directly under
    the daemon. A daemon or server the caller started itself has a different parent and
    is refused, so the caller cannot pick a session by spawning its own.
    """
    ordered = list(chain)
    observations = {}

    def observe(pid):
        observed = process_observation(pid)
        if observed['start'] != chain[pid]:
            raise MessageError('identity_unproven: process identity changed')
        observations[pid] = observed
        return observed

    daemon = None
    for index, pid in enumerate(ordered):
        try:
            observed = process_observation(pid)
        except MessageError:
            continue  # unreadable (for example the user manager): cannot be the daemon
        if Path(observed['exe'].removesuffix(' (deleted)')).name == 'opencode-pty' and observed['argv'][1:2] == ['daemon']:
            daemon = index
            break
    if daemon is None:
        return None
    if daemon < 2 or daemon + 2 >= len(ordered):
        # daemon < 2: the caller itself would be the "shell" whose environment we trust.
        raise MessageError('identity_unproven: opencode service chain incomplete')
    shell, pty, server, manager = ordered[daemon - 1], ordered[daemon], ordered[daemon + 1], ordered[daemon + 2]
    for pid in ordered[:daemon + 2]:
        if is_brokered(observe(pid)):
            raise MessageError('identity_unproven: brokered_execution_requires_client_binding')
    manager_seen = process_manager(manager)
    if manager_seen['start'] != chain[manager]:
        raise MessageError('identity_unproven: process identity changed')
    observations[manager] = manager_seen
    for pid, parent in zip(ordered[:daemon + 2], ordered[1:daemon + 3]):
        if observations[pid]['ppid'] != parent:
            raise MessageError('identity_unproven: process ancestry changed')
    serving = observations[server]
    if (Path(serving['exe'].removesuffix(' (deleted)')).name not in ('opencode', 'opencode.exe') or
            serving['argv'][1:2] != ['serve'] or '--service' not in serving['argv']):
        raise MessageError('identity_unproven: opencode service not proven')
    pty_root, server_root = opencode_trusted_paths()
    pty_exe = Path(observations[pty]['exe'].removesuffix(' (deleted)'))
    server_exe = Path(serving['exe'].removesuffix(' (deleted)'))
    if pty_root not in pty_exe.parents or server_root not in server_exe.parents:
        raise MessageError('identity_unproven: opencode binaries not installed paths')
    uid = os.getuid()
    unit = f'/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/herdr.service'
    # A unit made by systemd-run, or any process outside the Herdr server's unit, is refused.
    if any(process_cgroup(pid) != unit for pid in (shell, pty, server)):
        raise MessageError('identity_unproven: opencode service outside the herdr unit')
    if process_cgroup(manager) != f'/user.slice/user-{uid}.slice/user@{uid}.service/init.scope':
        raise MessageError('identity_unproven: opencode service not under the user manager')
    if observations[manager]['comm'] != 'systemd' or '--user' not in observations[manager]['argv']:
        raise MessageError('identity_unproven: opencode service not under the user manager')
    env = process_environment(shell)
    values = env.get('OPENCODE_SESSION_ID', [])
    if env.get('OPENCODE') != ['1'] or len(values) != 1 or not OPENCODE_SESSION.match(values[0]):
        raise MessageError('identity_unproven: opencode session not proven')
    return dict(session=values[0], path=observations, server=server)


def local_context():
    """Recover routing hints hidden by Codex's shell sandbox, never caller authority."""
    env = dict(os.environ)
    for pid in ancestors():
        try:
            pairs = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
        except OSError:
            continue
        for pair in pairs:
            key, sep, value = pair.partition(b'=')
            name = key.decode(errors='replace')
            if sep and name in CONTEXT_KEYS and name not in env:
                env[name] = value.decode(errors='strict')
    return env


@contextmanager
def file_lock(path, *, nonblocking=True):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise MessageError('unsafe lock file')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
        except BlockingIOError as exc:
            raise MessageError('reservation_busy') from exc
        yield
    finally:
        os.close(fd)


class Runtime:
    def __init__(self, env=None, route=None):
        self.env = local_context() if env is None else dict(env)
        if route is not None:
            if not isinstance(route, dict) or set(route) != {'socket', 'config', 'session'} or not all(isinstance(v, str) and '\x00' not in v for v in route.values()):
                raise MessageError('invalid_route')
            for key in ('socket', 'config'):
                if route[key] and not Path(route[key]).is_absolute():
                    raise MessageError('route_paths_must_be_absolute')
            for key, var in (('socket', 'HERDR_SOCKET_PATH'), ('config', 'HERDR_CONFIG_PATH'), ('session', 'HERDR_SESSION')):
                if route[key]:
                    self.env[var] = route[key]
                else:
                    self.env.pop(var, None)
        self.binary = str(Path(core.HERDR).resolve())
        self.session = self.env.get('HERDR_SESSION')
        # Same routing context used for every get, guard and prompt.
        route = dict(socket=self.env.get('HERDR_SOCKET_PATH', ''),
                     config=self.env.get('HERDR_CONFIG_PATH', ''), session=self.session or '')
        if not any(route.values()):
            raise MessageError('server_scope_unproven: explicit socket/config/session required')
        self.route = route
        self.scope = hashlib.sha256(encode(route).encode()).hexdigest()

    def argv(self, *args):
        return [self.binary, *(['--session', self.session] if self.session else []), *args]

    def read(self, *args):
        try:
            result = subprocess.run(self.argv(*args), env=self.env, capture_output=True,
                                    text=True, timeout=10)
            data = json.loads(result.stdout if result.returncode == 0 else (result.stderr or result.stdout))
            if not isinstance(data, dict):
                raise MessageError('herdr_read_failed')
            if result.returncode or 'error' in data:
                error = data.get('error')
                if isinstance(error, dict) and error.get('code') == 'agent_not_found':
                    raise MessageError('endpoint_missing')
                raise MessageError('herdr_read_failed')
            if not isinstance(data.get('result'), dict):
                raise MessageError('herdr_read_failed')
            return data['result']
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
            raise MessageError('herdr_read_failed') from exc

    def get(self, target):
        info = self.read('agent', 'get', target).get('agent')
        if not isinstance(info, dict):
            raise MessageError('herdr_read_failed')
        endpoint(info)
        return info

    def opencode_caller(self, chain, proof):
        wanted = dict(kind='id', source='herdr:opencode', value=proof['session'])

        def select(agents):
            """The single OpenCode pane of this session; two OpenCode panes close the path."""
            found = []
            for info in agents:
                if not isinstance(info, dict) or not isinstance(info.get('pane_id'), str) or not info['pane_id']:
                    raise MessageError('identity_unproven: invalid agent observation')
                session = info.get('agent_session')
                if (info.get('agent') == 'opencode' and isinstance(session, dict) and
                        {k: session.get(k) for k in wanted} == wanted):
                    found.append(info)
            if len(found) != 1:
                raise MessageError('identity_unproven: caller missing, changed or ambiguous')
            # Two OpenCode panes share one service and a command of either could claim the
            # other's session, so this path serves a single OpenCode pane and fails closed.
            if sum(1 for info in agents if info.get('agent') == 'opencode') != 1:
                raise MessageError('identity_unproven: more than one opencode pane')
            return found[0]

        def connected(info):
            proc = self.read('pane', 'process-info', '--pane', info['pane_id']).get('process_info')
            if not isinstance(proc, dict) or not isinstance(proc.get('foreground_processes'), list):
                raise MessageError('identity_unproven: malformed process info')
            if type(proc.get('shell_pid')) is not int or proc['shell_pid'] <= 0:
                raise MessageError('identity_unproven: shell not observed')
            if not all(isinstance(p, dict) and type(p.get('pid')) is int and p['pid'] > 0
                       for p in proc['foreground_processes']):
                raise MessageError('identity_unproven: malformed foreground processes')
            server_root = opencode_trusted_paths()[1]
            clients = set()
            for p in proc['foreground_processes']:
                try:
                    if server_root in process_exe(p['pid']).parents:
                        clients.add(p['pid'])
                except MessageError:
                    continue
            if not clients or not pane_connected_to_server(clients, proof['server']):
                raise MessageError('identity_unproven: opencode pane not connected to the service')
            return proc

        agents = self.read('agent', 'list').get('agents')
        if not isinstance(agents, list):
            raise MessageError('identity_unproven: invalid agent list')
        chosen = select(agents)
        proc = connected(chosen)
        observed = self.get(chosen['pane_id'])
        if not same_endpoint(chosen, observed):
            raise MessageError('identity_unproven: caller changed')
        unique_caller_session(endpoint(observed), agents)
        final_agents = self.read('agent', 'list').get('agents')
        if not isinstance(final_agents, list):
            raise MessageError('identity_unproven: invalid agent list')
        unique_caller_session(endpoint(observed), final_agents)
        again_chosen = select(final_agents)
        if not same_endpoint(again_chosen, observed):
            raise MessageError('identity_unproven: caller changed')
        final = self.get(observed['pane_id'])
        if not same_endpoint(observed, final):
            raise MessageError('identity_unproven: caller endpoint changed')
        if connected(final) != proc:
            raise MessageError('identity_unproven: caller endpoint changed')
        again = opencode_command(chain)
        if (again is None or again['session'] != proof['session'] or again['path'] != proof['path'] or
                again['server'] != proof['server'] or ancestors() != chain):
            raise MessageError('identity_unproven: process context changed')
        return endpoint(final)

    def caller(self):
        chain = ancestors()
        try:
            return self.pane_caller(chain)
        except MessageError as refusal:
            # Only after the pane-shell proof fails, so every other agent keeps exactly
            # the old path and the old observation sequence.
            proof = opencode_command(chain)
            if proof is None:
                raise refusal
            return self.opencode_caller(chain, proof)

    def pane_caller(self, chain):
        matches = []
        refusals = []
        agents = self.read('agent', 'list').get('agents')
        if not isinstance(agents, list):
            raise MessageError('identity_unproven: invalid agent list')
        for info in agents:
            if not isinstance(info, dict) or not isinstance(info.get('pane_id'), str) or not info['pane_id']:
                raise MessageError('identity_unproven: invalid agent observation')
            try:
                proc = self.read('pane', 'process-info', '--pane', info['pane_id']).get('process_info')
                if not isinstance(proc, dict) or not isinstance(proc.get('foreground_processes'), list):
                    raise MessageError('identity_unproven: malformed process info')
                if type(proc.get('shell_pid')) is not int or proc['shell_pid'] <= 0:
                    raise MessageError('identity_unproven: shell not observed')
                processes = proc['foreground_processes']
                if not all(isinstance(p, dict) and type(p.get('pid')) is int and p['pid'] > 0 for p in processes):
                    raise MessageError('identity_unproven: malformed foreground processes')
                foreground = {p['pid'] for p in processes}
                if proc.get('shell_pid') not in chain or not foreground.intersection(chain):
                    continue
                path = caller_path(chain, foreground, proc['shell_pid'])
                observed = self.get(info['pane_id'])
                if not same_endpoint(info, observed):
                    raise MessageError('identity_unproven: caller changed')
                unique_caller_session(endpoint(observed), agents)
                matches.append((observed, path, proc))
            except MessageError as exc:
                # Only a valid observation can prove a pane unrelated. Failed
                # reads/forms must not manufacture uniqueness of another match.
                refusals.append(exc)
                continue
        after = ancestors()
        if refusals:
            raise refusals[0]
        if chain != after or len(matches) != 1:
            raise MessageError('identity_unproven: caller missing, changed or ambiguous')
        observed, path, proc = matches[0]
        final_agents = self.read('agent', 'list').get('agents')
        if not isinstance(final_agents, list):
            raise MessageError('identity_unproven: invalid agent list')
        unique_caller_session(endpoint(observed), final_agents)
        final = self.get(observed['pane_id'])
        final_proc = self.read('pane', 'process-info', '--pane', observed['pane_id']).get('process_info')
        if not same_endpoint(observed, final) or final_proc != proc:
            raise MessageError('identity_unproven: caller endpoint changed')
        if any(process_observation(pid) != value for pid, value in path.items()) or ancestors() != chain:
            raise MessageError('identity_unproven: process context changed')
        return endpoint(final)

    def guard(self, info):
        guard = Path(__file__).resolve().with_name('herdr-can-send')
        try:
            result = subprocess.run([str(guard), info['pane_id'], '--json'], env=self.env,
                                    capture_output=True, text=True, timeout=35)
            data = json.loads(result.stdout)
            if not isinstance(data, dict):
                return False, 'guard_unreadable'
            if result.returncode or data.get('codigo') != 0 or data.get('pode_enviar') is not True:
                return False, 'origin_busy' if data.get('status') == 'working' else 'guard_refused'
            if data.get('pane') != info['pane_id'] or data.get('status') not in ('idle', 'done'):
                return False, 'guard_refused'
            return True, None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False, 'guard_unreadable'

    @contextmanager
    def reservation(self, info):
        # Same per-agent file as review/ask; do not wait holding a foreground shell.
        if not isinstance(info.get('pane_id'), str) or not info['pane_id']:
            raise MessageError('identity_unproven: pane missing')
        directory = Path(tempfile.gettempdir()) / 'herdr-dispatch-locks'
        try:
            directory.mkdir(mode=0o700, exist_ok=True)
            st = directory.lstat()
        except OSError as exc:
            raise MessageError('reservation_unavailable') from exc
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise MessageError('unsafe_reservation_directory')
        key = core._lock_component(info['workspace_id']) + '-' + core._lock_component(info['name'])
        stack = ExitStack()
        try:
            stack.enter_context(file_lock(directory / (key + '.lock')))
            stack.enter_context(physical_lock(directory, info['pane_id']))
        except OSError as exc:
            stack.close()
            raise MessageError('reservation_unavailable') from exc
        except BaseException:
            stack.close()
            raise
        with stack:
            yield

    def effective(self, info):
        def screen(observed):
            try:
                r = subprocess.run(self.argv('pane', 'read', observed['pane_id'], '--source', 'detection', '--lines', '15'),
                                   env=self.env, capture_output=True, text=True, timeout=10)
                return r.stdout if r.returncode == 0 else ''
            except (OSError, subprocess.TimeoutExpired):
                return ''
        return 'idle' if core.inferir_idle(info, screen) else info.get('agent_status')

    def command(self, directory, *args):
        return shlex.join([str(Path(__file__).resolve().with_name('herdr-message')),
                           '--route', encode(self.route), '--state-dir', str(Path(directory).absolute()), *args])

    def reply_command(self, directory, request_id):
        return self.command(directory, 'reply', request_id, '--key', 'reply:' + request_id)

    def status_command(self, directory, request_id):
        return self.command(directory, 'status', request_id)

    def prepare(self, expected):
        try:
            observed = self.get(expected['pane_id'])
        except MessageError as exc:
            if str(exc) == 'endpoint_missing':
                return False, 'endpoint_changed', None
            raise
        if not same_endpoint(expected, observed):
            return False, 'endpoint_changed', None
        # effective_status uses the existing bounded Codex inference, not unknown -> idle.
        if self.effective(observed) not in ('idle', 'done'):
            return False, 'origin_busy' if observed.get('agent_status') == 'working' else 'target_busy', observed
        allowed, reason = self.guard(observed)
        if not allowed:
            return False, reason, observed
        again = self.get(expected['pane_id'])
        fields = ('agent_status', 'state_change_seq', 'revision')
        if not same_endpoint(expected, again) or any(observed.get(k) != again.get(k) for k in fields):
            return False, 'preflight_changed', again
        return True, None, again

    def submit(self, expected, wire):
        # Only the supported agent surface; no --wait, --allow-working or raw terminal writes.
        try:
            result = subprocess.run(self.argv('agent', 'prompt', expected['pane_id'], wire),
                                    env=self.env, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return 'unknown', 'submission_result_unknown'
        try:
            data = json.loads(result.stdout if result.returncode == 0 else (result.stderr or result.stdout))
        except ValueError:
            return 'unknown', 'submission_result_unreadable'
        if not isinstance(data, dict):
            return 'unknown', 'receipt_mismatch'
        if result.returncode:
            error = data.get('error')
            code = error.get('code') if isinstance(error, dict) else None
            return ('deferred', code) if isinstance(code, str) and code in SAFE_REFUSALS else ('unknown', 'submission_result_unknown')
        try:
            result_data = data.get('result')
            if not isinstance(result_data, dict) or not isinstance(result_data.get('agent'), dict):
                return 'unknown', 'receipt_mismatch'
            info = result_data['agent']
            if result_data['type'] != 'agent_prompted' or not same_endpoint(expected, info):
                raise MessageError('receipt mismatch')
        except (KeyError, TypeError, MessageError):
            return 'unknown', 'receipt_mismatch'
        return 'submitted', None


def envelope(message, reply_command=None, now=None):
    kind = message['kind']
    mid = message['id']
    sender = message['sender']['name']
    if kind == 'request' and message['requires_reply']:
        instruction = (
            'Pedido de execução: este texto não concede autorização nova.\n'
            '1. Execute o pedido inteiro no seu escopo e verifique o resultado '
            '(leitura, alterações e testes quando aplicáveis). Preserve o trabalho e os objetivos em andamento.\n'
            '2. Só responda após concluir ou diante de bloqueio real: informe o feito, '
            'a verificação, o que falta e o motivo. ACK ou promessa não concluem o pedido.\n'
            f'3. Registre pelo comando abaixo; termine após reply_recorded para {mid}. '
            'Isso não confirma entrega nem leitura pela origem. Escrever só no pane não registra resposta.\n'
            f'Reply-Command: {reply_command} --file /caminho/absoluto\n'
            'O comando salva e devolve o controle; não use --wait ou sleep para aguardar a origem.')
    else:
        instruction = 'Mensagem sem obrigação de resposta; não gere cobrança nem novo pedido automaticamente.'
    # A notice can wait up to 24 h for a busy pane: say how old it is, so a late "done" is not read as current.
    late = (f'[entrega atrasada: enviada há {human_duration(now - message["created"])}]\n'
            if now is not None and now - message['created'] > REQUEST_SEND_TIMEOUT else '')
    return (f'[de {sender} para {message["destination"]["name"]}] '
            f'Assunto: {message["subject"]}\n'
            f'[herdr-message id={mid} tipo={kind} pedido={message["request_id"] or mid}]\n'
            f'{late}{message["body"]}\n\n{instruction}')
