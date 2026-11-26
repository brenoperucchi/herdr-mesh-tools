"""Adapter over existing caller, startup, reservation and message contracts."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import runpy
import time
import sqlite3
import stat
from contextlib import contextmanager, ExitStack
from types import SimpleNamespace

import _herdr_dispatch as core
import _herdr_review_groups as groups
import _herdr_initial_hydration as initial
import _herdr_startup as startup
from _herdr_message_ledger import Ledger, MessageError, same_endpoint
from _herdr_message_runtime import Runtime, process_observation
from _herdr_project_cerebro import Refused, KnownRefusal


@contextmanager
def observations_before_effect():
    try:
        yield
    except KnownRefusal:
        raise
    except (MessageError, Refused, OSError, ValueError, TypeError, KeyError) as exc:
        raise KnownRefusal('observation_failed_before_effect') from exc


class Backend:
    def __init__(self, route=None):
        self.runtime = Runtime(route=route)
        self.scope, self.route = self.runtime.scope, self.runtime.route
        loader = importlib.machinery.SourceFileLoader('_project_cerebro_message', str(Path(__file__).with_name('herdr-message')))
        self.message = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(self.message)

    def actor(self): return self.runtime.caller()
    def get(self, name): return self.runtime.get(name)
    def agents(self): return self.runtime.read('agent', 'list')['agents']
    def guard(self, info): return self.runtime.guard(info)
    def project_root(self, cwd): return core.project_root(cwd)

    @contextmanager
    def _reservation(self, info):
        stack = ExitStack()
        try:
            stack.enter_context(self.runtime.reservation(info))
        except (MessageError, OSError) as exc:
            stack.close()
            raise KnownRefusal('reservation_unavailable_before_effect') from exc
        with stack: yield

    def registry(self, space):
        group = groups.get_group(space)
        if group:
            return dict(root=group.project_root, owner=group.coordinator_name,
                        owner_cwd=group.coordinator_cwd or group.project_root,
                        protected=list(group.roles()))
        spaces = runpy.run_path(str(Path(__file__).with_name('herdr-bootstrap')))['SPACES']
        entries = [e for e in spaces if e[4] == space]
        if len(entries) != 1 or not entries[0][2]: raise Refused('space_not_registered')
        entry = entries[0]
        return dict(root=os.path.realpath(entry[1]), owner=entry[2][0], owner_cwd=os.path.realpath(entry[1]),
                    protected=[f'{space}-{r}' for r in ('rev-1', 'rev-2', 'scout')])

    def process(self, info, root):
        import hashlib
        data = self.runtime.read('pane', 'process-info', '--pane', info['pane_id'])['process_info']
        candidates = [p for p in data.get('foreground_processes', [])
                      if p.get('name') == 'codex']
        if data.get('pane_id') != info['pane_id'] or len(candidates) != 1:
            raise Refused('foreground_codex_unproven')
        process = candidates[0]
        pid = process.get('pid')
        if type(pid) is not int or pid <= 0: raise Refused('invalid_codex_pid')
        observed = process_observation(pid)
        initial._initial_argv(observed['argv'])
        if ('--no-daemon' not in observed['argv'] or process.get('argv') != observed['argv']
                or os.path.basename(observed['exe']) != 'codex'
                or os.path.realpath(f'/proc/{pid}/cwd') != root
                or os.path.realpath(process.get('cwd', '')) != root):
            raise Refused('direct_initial_codex_process_required')
        if process_observation(pid) != observed: raise Refused('codex_process_changed')
        return dict(pid=pid, starttime=observed['start'],
                    boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                    executable=observed['exe'], argv_sha256=hashlib.sha256(json.dumps(observed['argv']).encode()).hexdigest())

    def split(self, owner, anchor, root):
        with observations_before_effect():
            if not same_endpoint(self.actor(), owner): raise KnownRefusal('caller_changed')
            current = self.get(owner['name'])
            if not same_endpoint(owner, current): raise KnownRefusal('coordinator_changed')
            observed_anchor = self.get(anchor['name'])
            if (not same_endpoint(anchor, observed_anchor) or observed_anchor.get('tab_id') != anchor['tab_id']):
                raise KnownRefusal('executor_anchor_changed')
        result = self.runtime.read('pane', 'split', anchor['pane_id'], '--direction', 'right', '--cwd', root, '--no-focus')
        pane = result.get('pane')
        receipt = startup.created_pane_receipt(SimpleNamespace(api=self.runtime.read), pane, root)
        if receipt is None: raise Refused('new_pane_receipt_unproven')
        observed = self.runtime.read('pane', 'get', receipt.pane_id)['pane']
        if (observed.get('agent') or any(observed.get(k) != anchor[k] for k in ('workspace_id', 'tab_id'))):
            raise Refused('new_pane_topology_diverged')
        return dict(pane_id=receipt.pane_id, terminal_id=receipt.terminal_id,
                    workspace_id=observed['workspace_id'], tab_id=observed['tab_id'], cwd=root)

    def start(self, pane, config):
        with observations_before_effect():
            if any(a.get('name') == config['name'] for a in self.agents()):
                raise KnownRefusal('target_appeared_before_start')
            observed = self.runtime.read('pane', 'get', pane['pane_id'])['pane']
            if observed.get('agent') or any(observed.get(k) != pane[k] for k in ('pane_id','terminal_id','workspace_id','tab_id')):
                raise KnownRefusal('new_pane_changed')
            proc = self.runtime.read('pane', 'process-info', '--pane', pane['pane_id'])['process_info']
            shell = proc.get('shell_pid')
            foreground = proc.get('foreground_processes')
            if (type(shell) is not int or not foreground
                    or any(p.get('pid') != shell for p in foreground)):
                raise KnownRefusal('new_pane_not_shell')
            extra = core.codex_launch_flags(['--model', config['model'], '-c',
                                             'model_reasoning_effort="'+config['effort']+'"'])
        # No trust writer, initial menu helper, Enter or resume; dialogs fail closed.
        result = self.runtime.read('agent', 'start', config['name'], '--kind', 'codex',
                                   '--pane', pane['pane_id'], '--', *extra)
        info = result.get('agent')
        if not isinstance(info, dict): raise Refused('start_receipt_missing')
        return info

    def started(self, record):
        info = self.runtime.read('agent', 'get', record['config']['name'])['agent']
        before = record['started']
        if before.get('agent_session') and info.get('agent_session') != before['agent_session']:
            raise Refused('started_session_changed')
        fields = ('name','agent','pane_id','terminal_id','workspace_id','cwd')
        if (any(info.get(k) != before.get(k) for k in fields)
                or self.process(info, record['config']['root']) != record['process']):
            raise Refused('started_target_changed')
        return info

    def seed(self, record):
        # Destination-only exception for this process's newly created physical pane.
        # Never used for caller proof or ACK, and never repeated after intent.
        if not 0 <= time.time()-record['created'] <= 180:
            raise KnownRefusal('fresh_start_expired')
        expected = record['started']
        with self._reservation(expected):
            with observations_before_effect():
                info = self.started(record)
                if info.get('agent_session'):
                    raise KnownRefusal('session_appeared_before_seed')
                okay, reason = self.guard(info)
                if not okay: raise KnownRefusal(reason)
                if not same_endpoint(self.actor(), record['binding']['owner']):
                    raise KnownRefusal('caller_changed')
            result = self.runtime.read('agent', 'prompt', info['pane_id'],
                'Atestação inicial de runtime: confirme apenas sua identidade observada '
                'com herdr agent get '+info['name']+'. Depois pare. Não execute tarefa, '
                'não leia ficha de projeto nem crie ou retome goal.')
            receipt = result.get('agent', {})
            if (result.get('type') != 'agent_prompted' or any(receipt.get(k) != info.get(k)
                    for k in ('name','agent','pane_id','terminal_id','workspace_id','cwd'))):
                raise Refused('seed_receipt_unknown')

    def _ledger(self):
        directory = Path.home()/'.local/state/herdr-message'/self.scope
        if not (directory/'ledger.sqlite3').is_file():
            raise KnownRefusal('message_ledger_unavailable_no_activation')
        return Ledger(str(directory), self.scope)

    def enqueue(self, record, wire):
        try: actor = self.actor()
        except MessageError as exc: raise KnownRefusal('caller_unproven_before_enqueue') from exc
        if not same_endpoint(actor, record['binding']['owner']): raise KnownRefusal('caller_changed')
        expected = record['target']
        runtime = self.runtime
        class Pinned:
            def caller(self):
                try: return runtime.caller()
                except MessageError as exc: raise KnownRefusal('caller_unproven_before_enqueue') from exc
            def get(self, target):
                observed = runtime.get(target)
                if not same_endpoint(expected, observed): raise KnownRefusal('target_changed')
                return expected
        # Reuse the canonical command's identity, health, limits, dedupe and ledger.
        with self._reservation(expected):
            try: okay, reason = runtime.guard(runtime.get(expected['name']))
            except MessageError as exc: raise KnownRefusal('target_unproven_before_enqueue') from exc
            if not okay: raise KnownRefusal(reason)
            with self._ledger() as ledger:
                args = SimpleNamespace(command='send', target=expected['name'], subject='Hidratação de papel projeto-cerebro',
                                       key='project-cerebro:'+record['id'], notice=True,
                                       send_timeout=900, reply_timeout=900)
                # Body() normally reads a file; supply a private, bounded immutable wire file.
                from _herdr_project_cerebro import write_private
                path = Path(record['ack']).parent/(record['id']+'.wire.txt')
                write_private(path, wire)
                args.file, args.stdin = str(path), False
                try:
                    return self.message.execute(args, ledger, Pinned(), caller=actor)
                except MessageError as exc:
                    if str(exc).startswith('worker_unavailable: nothing enqueued'):
                        raise KnownRefusal('worker_unavailable') from exc
                    raise

    @contextmanager
    def _readonly_ledger(self):
        path = Path.home()/'.local/state/herdr-message'/self.scope/'ledger.sqlite3'
        if path.resolve(strict=True) != path:
            raise Refused('unsafe_ledger_path')
        directory = path.parent.lstat()
        if directory.st_uid != os.getuid() or directory.st_mode & 0o077:
            raise Refused('unsafe_ledger_directory')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            observed = os.fstat(fd)
            if (not stat.S_ISREG(observed.st_mode) or observed.st_uid != os.getuid()
                    or observed.st_nlink != 1 or observed.st_mode & 0o077):
                raise Refused('unsafe_ledger_file')
            if os.pread(fd,20,0)[18:20] == b'\x02\x02':
                # Do not let a status query create missing WAL sidecars.
                for suffix in ('-wal','-shm'):
                    sidecar = Path(str(path)+suffix).lstat()
                    if (not stat.S_ISREG(sidecar.st_mode) or sidecar.st_uid != os.getuid()
                            or sidecar.st_nlink != 1 or sidecar.st_mode & 0o077):
                        raise Refused('unsafe_ledger_sidecar')
            ledger = Ledger.__new__(Ledger)
            ledger.db = sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=1)
            try:
                again = path.lstat()
                if (again.st_dev,again.st_ino) != (observed.st_dev,observed.st_ino):
                    raise Refused('ledger_file_changed')
                ledger.db.row_factory = sqlite3.Row
                ledger.db.execute('PRAGMA query_only=ON')
                if ledger.meta('scope') != self.scope or ledger.meta('schema') != '1':
                    raise Refused('ledger_scope_or_schema_mismatch')
                yield ledger
            finally: ledger.db.close()
        finally: os.close(fd)

    def message_status(self, record):
        # Launcher-specific metadata authorization, never impersonation of sender.
        from _herdr_project_cerebro import Engine, validate_record
        from _herdr_message_ledger import encode
        import hashlib
        validate_record(record)
        actor = self.actor()
        if not same_endpoint(actor,record['target']):
            live = Engine(self,Path.home()/'.local/state/herdr-project-cerebro'/self.scope)._binding(record['config'],actor)
            if Engine.binding_key(live) != Engine.binding_key(record['binding']):
                raise Refused('status_not_owned_by_current_coordinator')
        expected_dedup = hashlib.sha256(encode([record['binding']['owner'],'request',
                                               'project-cerebro:'+record['id']]).encode()).hexdigest()
        with self._readonly_ledger() as ledger:
            # Only metadata: do not call get()/participant(), which select bodies.
            row = ledger.db.execute('SELECT id,sender,destination,kind,requires_reply,dedup,transport FROM messages WHERE id=?',
                                    (record['message'],)).fetchone()
            if (row is None or row['id'] != record['message'] or row['kind'] != 'request'
                    or row['requires_reply'] != 0 or row['dedup'] != expected_dedup
                    or json.loads(row['sender']) != record['binding']['owner']
                    or json.loads(row['destination']) != record['target']):
                raise Refused('message_does_not_match_hydration_receipt')
            return row['transport']
