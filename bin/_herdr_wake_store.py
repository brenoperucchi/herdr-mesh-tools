"""Private atomic wake state and a process-wide, nonblocking cycle lock."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile

from _herdr_wake_sources import read_json


def atomic(path, value):
    path = Path(path)
    fd, temp = tempfile.mkstemp(prefix='.wake-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


class Store:
    def __init__(self, directory):
        self.directory = Path(directory).absolute()
        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        st = self.directory.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError('wake_state_directory_unsafe')

    @contextmanager
    def lock(self):
        fd = os.open(self.directory / 'cycle.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid():
                raise ValueError('wake_lock_unsafe')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def load(self, mode):
        path = self.directory / 'state.json'
        if not path.exists():
            return {'schema': 'herdr-spaces-wake-state-v1', 'mode': mode,
                    'observations': {}, 'incidents': {}, 'daily': {}, 'cycles': 0}
        value = read_json(path)
        if value.get('schema') != 'herdr-spaces-wake-state-v1' or value.get('mode') != mode:
            raise ValueError('wake_state_schema_or_mode_changed')
        for key in ('observations', 'incidents', 'daily'):
            if not isinstance(value.get(key), dict):
                raise ValueError('wake_state_invalid')
        if type(value.get('cycles')) is not int:
            raise ValueError('wake_state_cycles_invalid')
        return value

    def save(self, value):
        atomic(self.directory / 'state.json', value)

    def publish(self, summary, alerts):
        atomic(self.directory / 'summary.json', summary)
        atomic(self.directory / 'escalations.json', {'schema': 'herdr-spaces-wake-alerts-v1', 'itens': alerts})


def resolve(state, key, item):
    item['resolved'] = True
    if item['kind'] == 'review':
        consumed = state.setdefault('consumed_reviews', [])
        if key not in consumed:
            consumed.append(key)
        state.setdefault('consumed_review_meta', {})[key] = {
            'space': item['space'], 'binding': item.get('binding')}


def reconcile(store, incident_id, resolution, evidence, now):
    """Record an operator disposition, not a delivery receipt or permission to replay."""
    from _herdr_wake_policy import digest
    if resolution not in ('observed', 'not_observed'):
        raise ValueError('reconciliation_resolution_invalid')
    evidence = Path(evidence)
    proof = read_json(evidence)
    record = {'resolution': resolution, 'evidence': str(evidence),
              'evidence_sha256': digest(proof), 'at': now,
              'kind': 'operator_declaration_not_transport_proof'}
    with store.lock():
        raw = read_json(store.directory / 'state.json')
        state = store.load(raw['mode'])
        item = state['incidents'].get(incident_id)
        if not item or not any(a['outcome'] == 'unknown' for a in item['attempts']):
            raise ValueError('uncertain_incident_missing')
        if item.get('reconciliation'):
            old = item['reconciliation']
            if all(old[k] == record[k] for k in ('resolution', 'evidence', 'evidence_sha256')):
                return {'code': 'already_reconciled', 'incident': incident_id}
            raise ValueError('reconciliation_changed')
        item.update(alert=None, reconciliation=record)
        resolve(state, incident_id, item)
        store.save(state)
        summary = read_json(store.directory / 'summary.json')
        alerts = [v['alert'] for v in state['incidents'].values() if v.get('alert') and not v['resolved']]
        store.publish(summary, alerts)
        return {'code': 'reconciled', 'incident': incident_id, 'replay_allowed': False}
