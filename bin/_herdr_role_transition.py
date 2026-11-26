"""Read-only classification of a rename observation; never performs an effect."""
import os
import re
import copy

_FIELDS = ('agent', 'pane_id', 'terminal_id', 'workspace_id', 'tab_id', 'cwd')
_SESSION = ('kind', 'source', 'value')
_PROCESS = ('pid', 'start', 'boot', 'exe')


class PlanRefused(ValueError):
    pass


def _identity(value):
    if not isinstance(value, dict):
        return None
    if any(not isinstance(value.get(key), str) or not value[key] for key in _FIELDS):
        return None
    if not os.path.isabs(value['cwd']):
        return None
    session, process = value.get('agent_session'), value.get('process')
    if not isinstance(session, dict) or any(not isinstance(session.get(k), str) or not session[k] for k in _SESSION):
        return None
    if not isinstance(process, dict) or type(process.get('pid')) is not int or process['pid'] <= 0:
        return None
    if any(not isinstance(process.get(k), str) or not process[k] for k in _PROCESS[1:]):
        return None
    if not os.path.isabs(process['exe']):
        return None
    return (tuple(value[k] for k in _FIELDS), tuple(session[k] for k in _SESSION),
            tuple(process[k] for k in _PROCESS))


def classify_rename(before, after, expected_name):
    """Only proves the observed effect; unknown never authorizes a retry."""
    if (not isinstance(expected_name, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', expected_name)
            or not isinstance(before, dict) or not isinstance(after, dict)
            or not isinstance(before.get('name'), str)
            or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', before['name'])
            or before['name'] == expected_name):
        return 'unknown'
    old_identity, new_identity = _identity(before), _identity(after)
    if old_identity is None or new_identity is None or old_identity != new_identity:
        return 'unknown'
    return 'observed' if after.get('name') == expected_name else 'unknown'


def plan_names(before, desired_names, occupied_names):
    """Validate a caller-supplied snapshot; never authenticates it or sends input."""
    if (not isinstance(before, list) or not before or len(before) > 32
            or not isinstance(desired_names, list) or len(before) != len(desired_names)
            or not isinstance(occupied_names, dict)):
        raise PlanRefused('invalid_plan')
    names = dict(occupied_names)
    if any(not isinstance(k, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', k)
           or not isinstance(v, str) or not v for k, v in names.items()):
        raise PlanRefused('invalid_occupancy')
    if len(set(names.values())) != len(names):
        raise PlanRefused('ambiguous_occupancy')
    steps, panes, processes, sessions = [], set(), set(), set()
    for snapshot, desired in zip(before, desired_names):
        if not isinstance(snapshot, dict) or _identity(snapshot) is None:
            raise PlanRefused('identity_unproven')
        old = snapshot.get('name')
        if (not isinstance(old, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', old)
                or not isinstance(desired, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', desired)
                or old == desired):
            raise PlanRefused('invalid_name')
        pane = snapshot['pane_id']
        proc = snapshot['process']
        proc_key = (proc['pid'], proc['start'], proc['boot'])
        session_key = tuple(snapshot['agent_session'][key] for key in _SESSION)
        if pane in panes or proc_key in processes or session_key in sessions:
            raise PlanRefused('duplicate_incarnation')
        if names.get(old) != pane:
            raise PlanRefused('target_changed')
        if desired in names:
            raise PlanRefused('name_occupied')
        panes.add(pane); processes.add(proc_key); sessions.add(session_key)
        del names[old]; names[desired] = pane
        steps.append(dict(old_name=old, new_name=desired, before=copy.deepcopy(snapshot)))
    return dict(code='dry_run', effects=[], steps=steps, initial_occupancy=copy.deepcopy(occupied_names))


def reduce_trace(plan, events, *, scope=None):
    """Pure sequencing only: caller must prove, persist, and observe separately."""
    base_keys = {'code', 'effects', 'steps', 'initial_occupancy'}
    scoped_keys = base_keys | {'scope', 'route_verification', 'authority'}
    if (not isinstance(plan, dict) or set(plan) not in (base_keys, scoped_keys) or plan.get('code') != 'dry_run'
            or plan.get('effects') != [] or not isinstance(plan.get('steps'), list)
            or not plan['steps'] or not isinstance(events, list) or len(events) > 256):
        raise PlanRefused('invalid_trace')
    if set(plan) == scoped_keys:
        if (not isinstance(plan['scope'], str) or not re.fullmatch(r'[0-9a-f]{64}', plan['scope'])
                or scope != plan['scope'] or plan['route_verification'] != 'not_observed'
                or plan['authority'] != 'none_read_only'):
            raise PlanRefused('scope_mismatch')
    elif scope is not None:
        raise PlanRefused('scope_mismatch')
    for step in plan['steps']:
        if (not isinstance(step, dict) or set(step) != {'old_name', 'new_name', 'before'}
                or not isinstance(step['before'], dict) or step['before'].get('name') != step['old_name']
                or _identity(step['before']) is None
                or not isinstance(step['new_name'], str)
                or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', step['new_name'])
                or step['old_name'] == step['new_name']):
            raise PlanRefused('invalid_plan')
    if plan_names([step['before'] for step in plan['steps']],
                  [step['new_name'] for step in plan['steps']], plan['initial_occupancy']) != {k: plan[k] for k in base_keys}:
        raise PlanRefused('invalid_plan')
    current = 0
    state = 'prepared'
    for event in events:
        if not isinstance(event, dict) or type(event.get('step')) is not int or event['step'] != current or current >= len(plan['steps']):
            raise PlanRefused('unexpected_step')
        if event.get('type') == 'intent':
            if set(event) != {'type', 'step'}:
                raise PlanRefused('invalid_event')
            if state != 'prepared':
                raise PlanRefused('intent_while_unresolved')
            state = 'awaiting_observation'
        elif event.get('type') == 'observation':
            if set(event) != {'type', 'step', 'observed'}:
                raise PlanRefused('invalid_event')
            if state not in ('awaiting_observation', 'unknown'):
                raise PlanRefused('unexpected_observation')
            step = plan['steps'][current]
            if classify_rename(step['before'], event['observed'], step['new_name']) == 'observed':
                current += 1
                state = 'observed_complete' if current == len(plan['steps']) else 'prepared'
            else:
                state = 'unknown'
        else:
            raise PlanRefused('invalid_event')
    return dict(state=state, next_step=current, effects=[])
