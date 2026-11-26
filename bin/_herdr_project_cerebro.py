"""Explicit project-role binding and hydration; never a business mandate."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat


class Refused(RuntimeError):
    pass


class KnownRefusal(Refused):
    """Backend proved refusal before any requested external effect."""


class OutcomeUnknown(Refused):
    def __init__(self, operation):
        self.operation = operation
        super().__init__('effect_outcome_unknown')


def _stamp(value):
    return [value.st_dev, value.st_ino, value.st_size,
            value.st_mtime_ns, value.st_ctime_ns]


def read_source(value):
    """Read the declared current file, without following aliases or copying text."""
    path = Path(value)
    try:
        if not path.is_absolute() or str(path.resolve(strict=True)) != str(path):
            raise Refused('instructions_path_must_be_absolute_and_canonical')
        before = path.lstat()
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                or before.st_nlink != 1 or before.st_size > 65536
                or before.st_mode & 0o022):
            raise Refused('unsafe_instruction_file')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if _stamp(opened) != _stamp(before):
                raise Refused('source_changed')
            raw = stream.read(65537)
        if len(raw) > 65536 or _stamp(path.lstat()) != _stamp(before):
            raise Refused('source_changed')
        text = raw.decode('utf-8')
        if '\0' in text:
            raise Refused('invalid_instruction_text')
        versions = re.findall(r'vers[aã]o[ \t]*([0-9]+(?:\.[0-9]+){1,2})(?![\d.])',
                              text.splitlines()[0] if text else '', re.IGNORECASE)
        if len(versions) != 1:
            raise Refused('instruction_version_required_in_first_line')
        return dict(path=str(path), version=versions[0],
                    sha256=hashlib.sha256(raw).hexdigest(), stamp=_stamp(before))
    except (OSError, UnicodeError, ValueError) as exc:
        raise Refused('instruction_file_unavailable_or_invalid') from exc


def same_source(expected):
    if read_source(expected['path']) != expected:
        raise Refused('source_changed')


import fcntl
from contextlib import contextmanager
import time
import uuid
from _herdr_message_ledger import endpoint, same_endpoint


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def validate_record(record):
    try:
        identifier = uuid.UUID(record['id'])
        if (str(identifier) != record['id'] or identifier.version != 4
                or type(record['schema']) is not int or record['schema'] != 1
                or not all(isinstance(record[k],dict) for k in ('config','binding','source'))
                or record['phase'] not in ('prepared','split_intent','pane_created','start_intent',
                    'started','seed_intent','seed_submitted','target_ready','enqueue_intent','queued','unknown')):
            raise ValueError()
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise Refused('invalid_receipt') from exc


def canonical_directory(value):
    path = Path(value)
    if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_dir():
        raise Refused('directory_must_be_absolute_and_canonical')
    return str(path)


def private_directory(path):
    path = Path(path)
    if not path.is_absolute():
        raise Refused('private_directory_must_be_absolute')
    for parent in reversed((path, *path.parents)):
        if not parent.exists() and not parent.is_symlink():
            parent.mkdir(mode=0o700)
        st = parent.lstat()
        if not stat.S_ISDIR(st.st_mode):
            raise Refused('unsafe_state_parent')
    st = path.lstat()
    if st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise Refused('unsafe_private_directory')


def read_private(path):
    for parent in (path.parent, *path.parent.parents):
        if not stat.S_ISDIR(parent.lstat().st_mode):
            raise Refused('unsafe_state_parent')
    parent_stat = path.parent.lstat()
    if parent_stat.st_uid != os.getuid() or parent_stat.st_mode & 0o077:
        raise Refused('unsafe_private_directory')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        st = os.fstat(stream.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or st.st_nlink != 1 or st.st_mode & 0o077 or st.st_size > 32768):
            raise Refused('unsafe_private_file')
        raw = stream.read(32769)
    if len(raw) > 32768:
        raise Refused('oversized_receipt')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise Refused('invalid_receipt')
    return value


def write_private(path, value):
    private_directory(path.parent)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    tmp = '.tmp-' + uuid.uuid4().hex
    try:
        try:
            st = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                    or st.st_nlink != 1 or st.st_mode & 0o077):
                raise Refused('unsafe_receipt_destination')
        raw = (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)).encode()
        if len(raw) > 32768:
            raise Refused('oversized_receipt')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())
        os.replace(tmp, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try: os.unlink(tmp, dir_fd=directory)
        except FileNotFoundError: pass
        os.close(directory)


@contextmanager
def transaction(directory):
    private_directory(directory)
    fd = os.open(directory/'lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or st.st_mode & 0o077 or st.st_nlink != 1):
            raise Refused('unsafe_lock')
        try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc: raise Refused('operation_busy') from exc
        yield
    finally:
        os.close(fd)


class Engine:
    """Pure orchestration with injected, guarded Herdr effects; no polling."""
    def __init__(self, backend, state):
        self.backend = backend
        self.state = Path(state)

    def plan(self, config):
        required = {'project', 'root', 'space', 'executor', 'supervisor', 'name',
                    'instructions', 'model', 'effort'}
        if set(config) != required:
            raise Refused('explicit_binding_fields_required')
        for key in required - {'root', 'instructions'}:
            if not isinstance(config[key], str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}', config[key]):
                raise Refused('invalid_binding_field')
        if config['effort'] not in ('low', 'medium', 'high', 'xhigh'):
            raise Refused('invalid_effort')
        if not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', config['name']):
            raise Refused('invalid_target_name')
        canonical_directory(config['root'])
        return dict(code='plan_only', config=dict(config), source=read_source(config['instructions']),
                    kind='codex', goal=False, authority='registered_coordinator_only')

    def _binding(self, config, actor):
        registry = self.backend.registry(config['space'])
        if registry['root'] != config['root'] or registry['owner'] != actor['name']:
            raise Refused('registered_coordinator_required')
        owner = self.backend.get(registry['owner'])
        if not same_endpoint(actor, owner) or canonical_directory(owner['cwd']) != registry['owner_cwd']:
            raise Refused('coordinator_changed')
        executor = self.backend.get(config['executor'])
        supervisor = self.backend.get(config['supervisor'])
        if (executor['workspace_id'] != owner['workspace_id']
                or self.backend.project_root(canonical_directory(executor['cwd'])) != config['root']):
            raise Refused('executor_binding_diverged')
        forbidden = set(registry['protected']) | {actor['name'], executor['name'], supervisor['name']}
        if config['name'] in forbidden:
            raise Refused('target_is_existing_responsibility')
        return dict(owner=endpoint(owner), executor=endpoint(executor), supervisor=endpoint(supervisor),
                    workspace_id=owner['workspace_id'],
                    anchor=dict(endpoint(executor), tab_id=executor['tab_id']))

    @staticmethod
    def binding_key(binding):
        # Authority is proved afresh; auxiliary sessions do not own hydration history.
        return {role: {k: binding[role][k] for k in ('name','agent','cwd','workspace_id','pane_id','terminal_id')}
                for role in ('owner','executor','supervisor')}

    def _check_participant_panes(self, record):
        missing = []
        try:
            agents = self.backend.agents()
            if not isinstance(agents, list):
                raise ValueError('invalid agent list')
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            return ['owner', 'executor', 'supervisor']
        for role in ('owner', 'executor', 'supervisor'):
            expected = record['binding'][role]
            matches = [a for a in agents if isinstance(a, dict) and a.get('name') == expected['name']]
            if len(matches) > 1:
                raise Refused('name_reassigned_rebind_required')
            if not matches:
                missing.append(role)
                continue
            candidate = matches[0]
            if any(not isinstance(candidate.get(key), str) or not candidate[key]
                   for key in ('pane_id', 'terminal_id', 'workspace_id')):
                missing.append(role)
                continue
            if any(candidate.get(key) != expected.get(key) for key in ('pane_id', 'terminal_id', 'workspace_id')):
                raise Refused('name_reassigned_rebind_required')
            try:
                observed = self.backend.get(expected['name'])
            except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                missing.append(role)
                continue
            if not isinstance(observed, dict) or any(not isinstance(observed.get(key), str) or not observed[key]
                   for key in ('pane_id', 'terminal_id', 'workspace_id')):
                missing.append(role)
                continue
            if any(observed.get(key) != expected.get(key) for key in ('pane_id', 'terminal_id', 'workspace_id')):
                raise Refused('name_reassigned_rebind_required')
            try:
                complete = endpoint(observed)
            except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                missing.append(role)
                continue
            if complete['name'] != expected['name']:
                raise Refused('name_reassigned_rebind_required')
            if complete['agent'] != expected['agent']:
                missing.append(role)
        return missing

    def _directory(self, config):
        # Independent of mutable target/project/source: those cannot bypass an old intent.
        return self.state/digest([self.backend.scope, config['space'], config['root']])

    def _current_record(self, directory):
        record = read_private(directory/'current.json')
        validate_record(record)
        try:
            history = read_private(directory/('op-'+record['id']+'.json'))
        except FileNotFoundError as exc:
            raise Refused('receipt_commit_incomplete') from exc
        if history != record:
            raise Refused('receipt_commit_incomplete')
        return record

    def _refresh(self, record, *, guard=True):
        live = self._binding(record['config'], self.backend.actor())
        if self.binding_key(live) != self.binding_key(record['binding']):
            raise Refused('binding_changed')
        same_source(record['source'])
        info = self.backend.get(record['config']['name'])
        if (endpoint(info) != record['target'] or self.backend.process(info, record['config']['root']) != record['process']):
            raise Refused('target_changed')
        self._unique(info)
        if guard:
            okay, reason = self.backend.guard(info)
            if not okay: raise Refused(reason or 'target_busy')
        return info

    def _unique(self, info):
        agents = self.backend.agents()
        named = [a for a in agents if a.get('name') == info['name']]
        sessions = [a for a in agents if a.get('agent_session') == info.get('agent_session')]
        if len(named) != 1 or (info.get('agent_session') and len(sessions) != 1):
            raise Refused('duplicate_target')

    def open(self, config, *, apply=False, rehydrate=False, create_only=False, expected_operation=None):
        @contextmanager
        def observe(record=None, persist=None):
            # Only explicitly read-only boundaries use this context. Never wrap
            # effects, post-start validation, or persistence failures themselves.
            try:yield
            except OutcomeUnknown:raise
            except Exception as exc:
                refusal=KnownRefusal(str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__)
                if record is None:refusal.before_parent=True
                else:
                    record['last_refusal']=str(refusal)
                    persist(record['phase'])
                    refusal.operation=record['id'];refusal.safe_phase=record['phase']
                raise refusal from exc
        with observe():planned = self.plan(config)
        if not apply: return planned
        with observe():
            actor = self.backend.actor()
            binding = self._binding(config, actor)
        directory = self._directory(config)
        with transaction(directory):
            current = directory/'current.json'
            def commit(value,phase):
                value['phase']=phase
                write_private(directory/('op-'+value['id']+'.json'),value)
                write_private(current,value)
            record = None
            if current.exists():
                record = self._current_record(directory)
                if create_only:raise Refused('existing_parent_not_adopted')
                if expected_operation is not None and record['id']!=expected_operation:
                    raise Refused('expected_parent_operation_changed')
                if (record['config'] != config or
                        self.binding_key(record['binding']) != self.binding_key(binding)):
                    raise Refused('existing_binding_diverged')
                if record['phase'] in ('split_intent','start_intent','seed_intent','enqueue_intent','unknown'):
                    return dict(code='unknown', operation=record['id'], phase=record['phase'], retry=False)
                if record['phase'] == 'queued':
                    with observe(record,lambda phase:commit(record,phase)):
                        observed = self.check(config)
                        if not observed['operation_confirmed']: return observed
                        if planned['source'] == record['source']:
                            self._refresh(record)
                            return dict(code='already_hydrated', operation=record['id'], confirmed=True)
                        if not rehydrate: raise Refused('source_updated_explicit_rehydrate_required')
                        self._refresh_without_source(record)
                    previous = record
                    record = dict(schema=1,id=str(uuid.uuid4()),config=dict(config),binding=binding,
                                  source=planned['source'],phase='target_ready',created=time.time(),
                                  target=previous['target'],process=previous['process'])
                elif record['phase'] not in ('prepared','pane_created','started','seed_submitted','target_ready'):
                    raise Refused('invalid_receipt_phase')
                record['binding'] = binding
            else:
                if expected_operation is not None:raise Refused('expected_parent_missing')
                if any(p.name != 'lock' for p in directory.iterdir()):
                    raise Refused('state_lost_requires_reconciliation')
                if any(a.get('name') == config['name'] for a in self.backend.agents()):
                    raise Refused('existing_target_without_binding')
                record = dict(schema=1,id=str(uuid.uuid4()),config=dict(config),binding=binding,
                              source=planned['source'],phase='prepared',created=time.time())
            def persist(phase):
                # Historical record first: loss of current cannot erase evidence of an intent.
                commit(record,phase)
            def fresh():
                same_source(record['source'])
                if not same_endpoint(self.backend.actor(),actor) or self._binding(config,actor) != binding:
                    raise KnownRefusal('binding_changed')
            def effect(intent, safe_phase, call):
                persist(intent)
                try: return call()
                except KnownRefusal as exc:
                    record['last_refusal'] = str(exc)
                    persist(safe_phase)
                    exc.operation = record['id']
                    exc.safe_phase = safe_phase
                    raise
                except Exception as exc:
                    persist('unknown')
                    raise OutcomeUnknown(record['id']) from exc
            if record['phase'] == 'prepared':
                with observe(record,persist):fresh()
                record['pane'] = effect('split_intent','prepared',lambda:
                    self.backend.split(binding['owner'],binding['anchor'],config['root']))
                persist('pane_created')
            if record['phase'] == 'pane_created':
                with observe(record,persist):fresh()
                info = effect('start_intent','pane_created',lambda:self.backend.start(record['pane'],config))
                try:
                    if (info.get('name') != config['name'] or info.get('agent') != 'codex'
                            or any(info.get(k) != record['pane'][k] for k in ('pane_id','terminal_id','workspace_id'))
                            or canonical_directory(info['cwd']) != config['root']):
                        raise Refused('started_target_diverged')
                    record['process'] = self.backend.process(info,config['root'])
                    record['started'] = info
                except Exception as exc:
                    persist('unknown')
                    raise OutcomeUnknown(record['id']) from exc
                persist('started')
            if record['phase'] in ('started','seed_submitted'):
                with observe(record,persist):
                    info = self.backend.started(record)
                    previous_session = record['started'].get('agent_session')
                    if previous_session and info.get('agent_session') != previous_session:
                        raise Refused('started_session_changed')
                    self._unique(info)
                    if info.get('agent_session'):
                        session = endpoint(info)['agent_session']
                        if session['source'] != 'herdr:codex' or session['kind'] != 'id':
                            raise Refused('native_codex_session_required')
                if info.get('agent_session'):
                    # Pin the first complete session before any guard refusal can return.
                    record['started'] = info
                    persist(record['phase'])
                with observe(record,persist):
                    fresh()
                    okay,reason = self.backend.guard(info)
                if not okay:
                    record['last_refusal'] = reason or 'target_busy'
                    persist(record['phase'])
                    exc = KnownRefusal(record['last_refusal'])
                    exc.operation = record['id']
                    exc.safe_phase = record['phase']
                    raise exc
                if not info.get('agent_session'):
                    if record['phase'] == 'seed_submitted':
                        return dict(code='started_unconfirmed',operation=record['id'],retry=False)
                    effect('seed_intent','started',lambda:self.backend.seed(record))
                    persist('seed_submitted')
                    return dict(code='started_unconfirmed',operation=record['id'],retry=False)
                record['target'] = endpoint(info)
                persist('target_ready')
            with observe(record,persist):self._refresh(record)
            record['ack'] = str(Path(config['root'])/'.herdr/project-cerebro'/self.backend.scope/(record['id']+'.json'))
            private_directory(Path(record['ack']).parent)
            with observe(record,persist):fresh()
            reply = effect('enqueue_intent','target_ready',lambda:
                self.backend.enqueue(record,self.prompt(record)))
            if reply.get('code') != 'queued' or not isinstance(reply.get('id'),str):
                persist('unknown')
                raise OutcomeUnknown(record['id'])
            record['message'] = reply['id']
            persist('queued')
            return dict(code='queued',operation=record['id'],message=reply['id'],confirmed=False)

    def _refresh_without_source(self, record):
        # Rehydration changes only semantic source, never endpoint or authority.
        copy = dict(record, source=read_source(record['source']['path']))
        return self._refresh(copy)

    def prompt(self, record):
        cfg, source = record['config'], record['source']
        import shlex
        command = shlex.join([str(Path(__file__).with_name('herdr-project-cerebro').resolve()),
                              '--route', json.dumps(self.backend.route), 'ack',
                              '--root', cfg['root'], '--space', cfg['space'],
                              '--operation', record['id'], '--sha256', source['sha256']])
        return (f"Hidratação do papel projeto-cerebro; não é autorização de execução.\n"
                f"Projeto: {cfg['project']}; space: {cfg['space']}; executor: {cfg['executor']}; "
                f"supervisor declarado: {cfg['supervisor']}. O coordenador cadastrado não muda.\n"
                f"Leia integralmente a ficha atual {source['path']} (versão {source['version']}, "
                f"sha256 {source['sha256']}). Se faltar ou divergir, pare sem confirmar.\n"
                f"Confirme sua identidade pelo Herdr. Não execute tarefa de negócio, não crie nem "
                f"retome goal, não altere configuração. Revisores/scout existentes pertencem ao "
                f"coordenador atual; consulta/revisão somente pelas skills aprovadas.\n"
                f"Após ler, registre a confirmação executando: {command}\n"
                f"Depois pare. ACK confirma leitura declarada, não compreensão ou trabalho concluído.")

    def _load(self, root, space, operation=None):
        canonical_directory(root)
        directory = self._directory(dict(root=root, space=space))
        if operation is not None and not re.fullmatch(r'[0-9a-f-]{36}', operation):
            raise Refused('invalid_operation')
        path = directory/('op-'+operation+'.json') if operation else directory/'current.json'
        record = read_private(path) if operation else self._current_record(directory)
        validate_record(record)
        if operation:
            current = self._current_record(directory)
            if current['id'] == operation and current != record:
                raise Refused('receipt_commit_incomplete')
        if (record.get('schema') != 1 or record['config']['root'] != root
                or record['config']['space'] != space or (operation and record['id'] != operation)):
            raise Refused('invalid_receipt_binding')
        return record

    def ack(self, root, space, operation, sha256):
        actor = self.backend.actor()
        record = self._load(root, space, operation)
        if record['phase'] not in ('queued', 'enqueue_intent') or not same_endpoint(actor, record['target']):
            raise Refused('ack_identity_or_phase_mismatch')
        participants_unverified = self._check_participant_panes(record)
        same_source(record['source'])
        if sha256 != record['source']['sha256']:
            raise Refused('ack_source_mismatch')
        info = self.backend.get(actor['pane_id'])
        self._unique(info)
        if not same_endpoint(actor, info) or self.backend.process(info, root) != record['process']:
            raise Refused('ack_target_changed')
        acknowledgement = dict(schema=1, operation=operation, actor=actor,
                               source=record['source'], recorded=time.time(), declaration='instructions_read',
                               participants_unverified=participants_unverified)
        path = self._ack_path(record)
        with transaction(path.parent):
            if path.exists():
                previous = read_private(path)
                if any(previous.get(k) != acknowledgement[k] for k in ('schema','operation','actor','source','declaration')):
                    raise Refused('ack_conflict')
            else: write_private(path, acknowledgement)
        return dict(code='hydration_recorded', operation=operation, participants_unverified=participants_unverified)

    def _ack_path(self, record):
        expected = Path(record['config']['root'])/'.herdr/project-cerebro'/self.backend.scope/(record['id']+'.json')
        if str(expected) != record.get('ack'):
            raise Refused('invalid_ack_path')
        return expected

    def check(self, config):
        actor = self.backend.actor()
        record = self._load(config['root'], config['space'])
        allowed = [record['binding']['owner'], record.get('target', {})]
        if not any(actor == item for item in allowed):
            live = self._binding(record['config'], actor)
            if self.binding_key(live) != self.binding_key(record['binding']):
                raise Refused('receipt_not_owned_by_caller')
        participants_unverified = self._check_participant_panes(record)
        result = dict(code='hydration_status', operation=record['id'], phase=record['phase'], confirmed=False,
                      participants_unverified=participants_unverified)
        if record['phase'] != 'queued': return result
        info = self.backend.get(record['target']['name'])
        self._unique(info)
        if not same_endpoint(record['target'], info) or self.backend.process(info, config['root']) != record['process']:
            raise Refused('target_changed')
        path = self._ack_path(record)
        ack = read_private(path) if path.exists() else None
        valid = bool(ack and ack.get('schema') == 1 and ack.get('operation') == record['id']
                     and ack.get('actor') == record['target'] and ack.get('source') == record['source']
                     and ack.get('declaration') == 'instructions_read')
        delivery = self.backend.message_status(record)
        result.update(ack_matches_operation=valid, source_is_current=read_source(record['source']['path']) == record['source'],
                      delivery=delivery, turn_settled=self.backend.guard(info)[0])
        result['operation_confirmed'] = valid and delivery == 'submitted' and result['turn_settled'] and not participants_unverified
        result['confirmed'] = result['operation_confirmed'] and result['source_is_current']
        return result
