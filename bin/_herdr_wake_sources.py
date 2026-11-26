"""Bounded, read-only sources for the wake timer. Text is never executed."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import stat

from _herdr_message_ledger import MessageError, endpoint
from _herdr_wake_policy import defaults, digest

MAX_JSON = 4 * 1024 * 1024


def read_json(path):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError('source_path_not_absolute')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_JSON:
            raise ValueError('source_size_or_type_invalid')
        raw = stream.read(MAX_JSON + 1)
        after = os.fstat(stream.fileno())
    if len(raw) > MAX_JSON or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError('source_changed')
    return json.loads(raw)


def clean(value, limit=500):
    return ''.join(c if c.isprintable() else ' ' for c in str(value))[:limit]


def load_policy(path):
    result = defaults()
    if path:
        supplied = read_json(path)
        if not isinstance(supplied, dict) or set(supplied) - set(result):
            raise ValueError('policy_invalid_keys')
        result.update(supplied)
    for key in ('interval_seconds', 'idle_seconds', 'stable_intervals', 'review_seconds',
                'retry_seconds', 'daily_limit', 'pilot_seconds'):
        if type(result[key]) is not int or result[key] <= 0:
            raise ValueError('policy_invalid_' + key)
    for key in ('night_start', 'night_end'):
        if type(result[key]) is not int or not 0 <= result[key] < 24:
            raise ValueError('policy_invalid_' + key)
    if result['version'] != 1 or type(result['emit_enabled']) is not bool:
        raise ValueError('policy_version_or_mode_invalid')
    if result['pilot_space'] != 'lastro-rust' or result['pilot_seconds'] > 172800:
        raise ValueError('pilot_scope_invalid')
    if result['pilot_start'] is not None and (type(result['pilot_start']) not in (int, float)
                                             or result['pilot_start'] <= 0):
        raise ValueError('pilot_start_invalid')
    from zoneinfo import ZoneInfo
    ZoneInfo(result['timezone'])
    if not isinstance(result['old_timers'], list) or not all(
            isinstance(x, str) and re.fullmatch(r'[a-zA-Z0-9_.@-]+\.timer', x)
            for x in result['old_timers']):
        raise ValueError('old_timers_invalid')
    if (not isinstance(result['native_sessions'], list)
            or not all(isinstance(x, str) and Path(x).is_absolute() for x in result['native_sessions'])):
        raise ValueError('native_sessions_invalid')
    return result


def schedule_state(path):
    """Recognize native Claude CronCreate/Delete/List, including /loop jobs.

    This internal transcript format is an observation, not a public scheduling
    API. Unknown format or incomplete writes must not authorize a competing sender.
    Only tool names, result IDs and errors are retained, never job prompt text.
    """
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    active, pending, seen = set(), {}, set()
    dynamic_active = False
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > 128 * 1024 * 1024:
            raise ValueError('native_schedule_source_invalid')
        for line in stream:
            if len(line) > MAX_JSON or not line.endswith(b'\n'):
                raise ValueError('native_schedule_partial')
            value = json.loads(line)
            if not isinstance(value, dict) or not isinstance(value.get('message', {}), dict):
                raise ValueError('native_schedule_record_invalid')
            content = value.get('message', {}).get('content', [])
            if not isinstance(content, list):
                continue
            for item in content:
                if not isinstance(item, dict):
                    continue
                if item.get('type') == 'tool_use' and (str(item.get('name', '')).startswith('Cron') or item.get('name') == 'ScheduleWakeup'):
                    name, ident = item.get('name'), item.get('id')
                    if name not in ('CronCreate', 'CronDelete', 'CronList', 'ScheduleWakeup') or not isinstance(ident, str):
                        raise ValueError('native_schedule_format_unknown')
                    if ident not in seen:
                        pending[ident] = (name, item.get('input', {}))
                if item.get('type') != 'tool_result' or item.get('tool_use_id') not in pending:
                    continue
                ident = item['tool_use_id']
                name, arguments = pending.pop(ident)
                seen.add(ident)
                if item.get('is_error'):
                    continue
                text = item.get('content')
                if not isinstance(text, str):
                    raise ValueError('native_schedule_result_unknown')
                if name == 'ScheduleWakeup':
                    # A confirmed stop input is authoritative; prose results are
                    # never interpreted as a lease or a timer expiry.
                    dynamic_active = not (isinstance(arguments, dict) and arguments.get('stop') is True)
                elif name == 'CronCreate':
                    match = re.match(r'Scheduled (?:recurring |one-shot )?(?:job|task) ([a-zA-Z0-9-]+)\b', text)
                    if not match:
                        raise ValueError('native_schedule_create_unknown')
                    active.add(match[1])
                elif name == 'CronDelete':
                    match = re.fullmatch(r'Cancelled job ([a-zA-Z0-9-]+)\.', text.strip())
                    if not match:
                        raise ValueError('native_schedule_delete_unknown')
                    active.discard(match[1])
                elif text.strip() not in ('No scheduled jobs.', 'No scheduled jobs'):
                    ids = re.findall(r'^([a-zA-Z0-9-]+) [—-] ', text, re.M)
                    if not ids:
                        raise ValueError('native_schedule_list_unknown')
                    active = set(ids)
                else:
                    active.clear()
        after = os.fstat(stream.fileno())
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError('native_schedule_changed')
    if pending:
        raise ValueError('native_schedule_pending')
    return {'clear': not active and not dynamic_active, 'active_count': len(active) + int(dynamic_active)}


def latest_review(root, slug, state):
    """Observe only the latest numbered round, bound to the current state."""
    from _herdr_review_complement import manifest
    folder = Path(root) / '.herdr/review'
    if not folder.exists():
        return None
    if folder.is_symlink():
        raise ValueError('review_directory_symlink')
    rounds = []
    for path in folder.iterdir():
        suffix = path.name.removeprefix(slug + '-')
        if path.name.startswith(slug + '-') and suffix.isdigit() and path.is_dir():
            rounds.append((int(suffix), path))
    if not rounds:
        return None
    path = max(rounds)[1]
    metrics_path = path / 'metrics.json'
    if not metrics_path.exists():
        return None
    metrics = read_json(metrics_path)
    if not isinstance(metrics, dict):
        raise ValueError('review_metrics_invalid')
    if metrics.get('slug') != slug or path.is_symlink():
        raise ValueError('review_binding_invalid')
    declared = state.get('review_round')
    if declared:
        if declared not in (path.name, str(path)):
            return None
    else:
        stamp = dt.datetime.fromisoformat(state['updated_at'].replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            raise ValueError('state_timestamp_missing_timezone')
        if metrics_path.stat().st_mtime <= stamp.timestamp():
            return None
    if metrics.get('review_status') not in ('completa', 'parcial'):
        return None
    frozen = metrics.get('material_manifest')
    if not frozen or manifest(path) != frozen:
        raise ValueError('review_material_changed')
    paths = []
    for name, entry in metrics.get('reviewers', {}).items():
        if not isinstance(entry, dict) or entry.get('status') not in ('idle', 'done'):
            continue
        artifact = path / name / 'verdict.md'
        if artifact.parent.parent != path or '/' in name or name in ('.', '..'):
            raise ValueError('reviewer_path_invalid')
        from _herdr_review_complement import digest as artifact_digest
        if not entry.get('verdict_sha256') or artifact_digest(artifact) != entry['verdict_sha256']:
            raise ValueError('review_artifact_unproven')
        if artifact.stat().st_size == 0:
            raise ValueError('review_artifact_empty')
        paths.append(str(artifact))
    if not paths:
        return None
    return {'id': path.name, 'paths': paths, 'digest': digest([frozen, [(p, artifact_digest(Path(p))) for p in paths]]),
            'coverage': metrics['review_status']}


def collect(registry_path, runtime):
    registry = read_json(registry_path)
    if not isinstance(registry, dict):
        raise ValueError('registry_invalid')
    registry['_source_path'] = str(registry_path)
    registry['_source_digest'] = digest({k: v for k, v in registry.items() if not k.startswith('_')})
    spaces = registry.get('spaces')
    if not isinstance(spaces, list):
        raise ValueError('registry_spaces_invalid')
    agents = runtime.read('agent', 'list').get('agents')
    if not isinstance(agents, list):
        raise ValueError('agent_list_invalid')
    names = [x.get('name') for x in agents if isinstance(x, dict)]
    space_names = [x.get('space') for x in spaces if isinstance(x, dict)]
    observations = []
    for row in spaces:
        obs = {'space': clean(row.get('space', 'unknown')) if isinstance(row, dict) else 'unknown'}
        try:
            if not isinstance(row, dict) or not isinstance(row.get('space'), str) or space_names.count(row['space']) != 1:
                raise ValueError('registry_space_duplicate_or_invalid')
            execs = [r[1] for r in row.get('agentes', []) if isinstance(r, list) and len(r) == 3 and r[0] == 'exec']
            if len(execs) != 1 or names.count(execs[0]) != 1:
                raise ValueError('executor_missing_or_ambiguous')
            agent = next(x for x in agents if x.get('name') == execs[0])
            ep = endpoint(agent)
            session = ep['agent_session']
            if sum(1 for x in agents if x.get('agent') == ep['agent'] and
                   isinstance(x.get('agent_session'), dict) and all(
                       x['agent_session'].get(k) == session[k] for k in ('kind', 'source', 'value'))) != 1:
                raise ValueError('session_claimed_by_multiple_panes')
            state = read_json(row['estado'])
            if not isinstance(state, dict):
                raise ValueError('state_object_invalid')
            if state.get('state') not in ('running', 'attention', 'human'):
                raise ValueError('state_enum_invalid')
            extension = row.get('vigia_observation', {})
            if not isinstance(extension, dict):
                raise ValueError('pause_source_invalid')
            paused = obs['space'] == 'guardian' or any(extension.get(k) is True for k in ('human_pause', 'quiet_window', 'plan_finished'))
            paused = paused or bool(extension.get('background_work'))
            obs.update(name=execs[0], kind=ep['agent'], endpoint=ep, binding=digest(ep), status=agent.get('agent_status'),
                       state=state['state'], step=digest([state.get(k) for k in ('plan', 'phase', 'item')]),
                       current=clean(state.get('current', '')), next=clean(state.get('next', '')),
                       paused=paused, state_path=row['estado'], state_digest=digest(state), review=None, decision_id=state.get('decision_id'))
            if state['state'] != 'human' and not paused and agent.get('agent_status') in ('idle', 'done', 'unknown'):
                text = runtime.read_screen(ep)
                obs['screen'] = digest(text)
                obs['review'] = latest_review(runtime.project_root(ep['cwd']), row['space'], state)
                working_roles = [r[1] for r in row.get('agentes', []) if isinstance(r, list) and len(r) == 3 and r[0] != 'exec']
                if not obs['review'] and any(x.get('agent_status') == 'working' and x.get('name') in working_roles for x in agents):
                    raise ValueError('delegated_working')
        except (OSError, ValueError, KeyError, TypeError, MessageError, RuntimeError) as exc:
            reason = str(exc)
            obs['error'] = reason if re.fullmatch(r'[a-z_]+', reason) else 'source_or_identity_unproven'
        observations.append(obs)
    return observations, registry, agents
