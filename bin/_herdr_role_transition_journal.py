"""Durable, non-authoritative transition trace; it never executes or permits effects."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from _herdr_role_transition import PlanRefused, reduce_trace


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


class Journal:
    """Untrusted trace storage, not caller proof, continuity authority or ledger."""
    def __init__(self, directory, scope):
        if not isinstance(scope, str) or not re.fullmatch(r'[0-9a-f]{64}', scope):
            raise PlanRefused('scope_invalid')
        self.scope = scope
        directory = Path(directory)
        if not directory.is_absolute() or directory.resolve() != directory:
            raise PlanRefused('unsafe_directory')
        st = directory.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise PlanRefused('unsafe_directory')
        path = directory/'transitions.sqlite3'
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1 or st.st_mode & 0o077:
                raise PlanRefused('unsafe_journal')
        finally:
            os.close(fd)
        self.db = None
        try:
            self.db = sqlite3.connect(path, timeout=3, isolation_level=None)
            self.db.execute('PRAGMA synchronous=FULL')
            self.db.execute('PRAGMA foreign_keys=ON')
            with self._transaction():
                tables = {row[0] for row in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not tables:
                    self.db.execute('CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
                    self.db.execute('''CREATE TABLE traces(
                        id TEXT PRIMARY KEY, plan TEXT NOT NULL, digest TEXT NOT NULL, events TEXT NOT NULL)''')
                    self.db.execute('''CREATE TABLE claims(
                        key TEXT PRIMARY KEY, trace_id TEXT NOT NULL REFERENCES traces(id))''')
                    self.db.execute("INSERT INTO meta VALUES ('scope',?)", (scope,))
                    self.db.execute("INSERT INTO meta VALUES ('schema','1')")
                elif tables != {'meta', 'traces', 'claims'}:
                    raise PlanRefused('schema_mismatch')
                if self.db.execute("SELECT value FROM meta WHERE key='scope'").fetchone() != (scope,):
                    raise PlanRefused('scope_mismatch')
                if self.db.execute("SELECT value FROM meta WHERE key='schema'").fetchone() != ('1',):
                    raise PlanRefused('schema_mismatch')
        except sqlite3.Error as exc:
            if self.db is not None: self.db.close()
            raise PlanRefused('journal_unavailable') from exc
        except BaseException:
            if self.db is not None: self.db.close()
            raise

    def __enter__(self): return self
    def __exit__(self, *args): self.db.close()

    @contextmanager
    def _transaction(self):
        try:
            self.db.execute('BEGIN IMMEDIATE')
            yield
            self.db.execute('COMMIT')
        except sqlite3.Error as exc:
            if self.db.in_transaction: self.db.execute('ROLLBACK')
            raise PlanRefused('journal_unavailable') from exc
        except BaseException:
            if self.db.in_transaction: self.db.execute('ROLLBACK')
            raise

    @staticmethod
    def _id(value):
        if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', value):
            raise PlanRefused('invalid_transition_id')

    def _reduce(self, plan, events):
        if not isinstance(plan, dict): raise PlanRefused('invalid_plan')
        return reduce_trace(plan, events, scope=self.scope)

    @staticmethod
    def _claims(plan):
        claims = set()
        for step in plan['steps']:
            before = step['before']; session = before['agent_session']; proc = before['process']
            values = [('pane', before['pane_id']), ('terminal', before['terminal_id']),
                      ('session', [session[k] for k in ('kind','source','value')]),
                      ('process', [proc[k] for k in ('pid','start','boot')]),
                      ('name', step['old_name']), ('name', step['new_name'])]
            claims.update(hashlib.sha256(_encode(item).encode()).hexdigest() for item in values)
        return claims

    def _load(self, identifier):
        row = self.db.execute('SELECT plan,digest,events FROM traces WHERE id=?', (identifier,)).fetchone()
        if row is None: raise PlanRefused('transition_not_found')
        if any(type(value) is not str for value in row):
            raise PlanRefused('trace_invalid')
        if hashlib.sha256(row[0].encode()).hexdigest() != row[1]:
            raise PlanRefused('plan_corrupt')
        try:
            plan, events = json.loads(row[0]), json.loads(row[2])
            result = self._reduce(plan, events)
        except (ValueError, TypeError, KeyError) as exc:
            raise PlanRefused('trace_invalid') from exc
        claims = {r[0] for r in self.db.execute('SELECT key FROM claims WHERE trace_id=?', (identifier,))}
        expected = set() if result['state'] == 'observed_complete' else self._claims(plan)
        if claims != expected: raise PlanRefused('claims_corrupt')
        return plan, events, result

    def _audit_claims(self):
        # Claims are an index, not a source of authority. A broken trace must
        # not silently free a participant for a different transition.
        for (identifier,) in self.db.execute('SELECT id FROM traces').fetchall():
            self._load(identifier)
        if self.db.execute('''SELECT 1 FROM claims c LEFT JOIN traces t ON t.id=c.trace_id
                              WHERE t.id IS NULL LIMIT 1''').fetchone():
            raise PlanRefused('claims_corrupt')

    def prepare(self, identifier, plan):
        self._id(identifier)
        try: raw = _encode(plan)
        except (TypeError, ValueError) as exc: raise PlanRefused('invalid_plan') from exc
        if len(raw.encode()) > 1024*1024: raise PlanRefused('plan_too_large')
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with self._transaction():
            self._audit_claims()
            row = self.db.execute('SELECT digest,plan FROM traces WHERE id=?', (identifier,)).fetchone()
            if row is not None:
                if row != (digest, raw): raise PlanRefused('plan_conflict')
                return self._load(identifier)[2]
            self._reduce(plan, [])
            self.db.execute('INSERT INTO traces VALUES (?,?,?,?)', (identifier, raw, digest, '[]'))
            for key in sorted(self._claims(plan)):
                if self.db.execute('SELECT 1 FROM claims WHERE key=?', (key,)).fetchone():
                    raise PlanRefused('participant_in_transition')
                self.db.execute('INSERT INTO claims VALUES (?,?)', (key, identifier))
            if self.db.execute('SELECT 1 FROM traces WHERE digest=? AND id!=?', (digest, identifier)).fetchone():
                raise PlanRefused('plan_already_recorded')
            return self._reduce(plan, [])

    def state(self, identifier):
        self._id(identifier)
        with self._transaction():
            return self._load(identifier)[2]

    def append(self, identifier, event):
        self._id(identifier)
        with self._transaction():
            self._audit_claims()
            plan, events, _ = self._load(identifier)
            events.append(event)
            result = self._reduce(plan, events)
            raw = _encode(events)
            if len(raw.encode()) > 1024*1024: raise PlanRefused('trace_too_large')
            self.db.execute('UPDATE traces SET events=? WHERE id=?', (raw, identifier))
            if result['state'] == 'observed_complete':
                self.db.execute('DELETE FROM claims WHERE trace_id=?', (identifier,))
            return result
