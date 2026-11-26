"""Projection of existing wake records. Never contacts Herdr or issues a wake."""
import datetime as dt
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import uuid
import time
import tempfile

from _herdr_wake_sources import clean, read_json

SCHEMA = 'herdr-spaces-wake-summary-v1'
LOG_SCHEMA = 'herdr-wake-vigia-log-v1'
MAX_LOG = 64 * 1024 * 1024
BLOCKS = {'guard_refused', 'target_busy', 'origin_busy', 'declaration_changed',
          'pilot_not_authorized_or_expired', 'daily_brake', 'declared_wait',
          'unknown_collecting_screen_evidence', 'availability_unproven',
          'availability_class_changed', 'preflight_changed', 'endpoint_changed',
          'competing_scheduler_or_unknown', 'target_scheduler_active_or_unknown',
          'exclusivity_changed', 'reservation_or_observation_unavailable',
          'wall_clock_reset_collecting_evidence', 'delegated_working'}
REASONS = {'working_observed': 'trabalhando', 'human_wait': 'espera humana',
           'human_item_recorded': 'espera humana registrada', 'human_item_already_visible': 'espera humana já visível',
           'collecting_evidence': 'acumulando observações', 'idle_over_threshold': 'parada acima do limiar',
           'review_ready': 'pareceres disponíveis', 'waiting_reaction': 'aguarda reação',
           'submission_unknown': 'efeito incerto: não reenviar', 'two_touches_without_reaction': 'dois avisos sem reação',
           'declared_wait': 'pausa declarada', 'state_enum_invalid': 'estado fora do contrato',
           'session_claimed_by_multiple_panes': 'sessão duplicada', 'guard_refused': 'guarda recusou envio',
           'daily_brake': 'freio diário', 'unknown_collecting_screen_evidence': 'medindo tela unknown'}


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def cycle_id(c):
    identity = [c['boot'], c['cycles'], c['finished_at']]
    # Preserve IDs of the observation log; emission has its own namespace.
    if c.get('mode') != 'dry-run':
        identity.append(c.get('mode'))
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def valid_cycle(c):
    if (not isinstance(c, dict) or c.get('schema') != SCHEMA or not finite(c.get('finished_at'))
            or not isinstance(c.get('boot'), str) or type(c.get('cycles')) is not int
            or c.get('mode') not in ('dry-run', 'emit') or not isinstance(c.get('rows'), list)):
        return False
    try:
        uuid.UUID(c['boot'])
    except (ValueError, AttributeError, TypeError):
        return False
    names = []
    for row in c['rows']:
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in ('space', 'incident', 'kind', 'action', 'reason')):
            return False
        names.append(row['space'])
    return len(names) == len(set(names))


def boot_key(value):
    return uuid.UUID(value).hex


def logical_order(values, current_boot=None):
    """Native monotonic orders each boot, including resets of producer state."""
    values = list(values)
    boots, by_boot = {}, {}
    for value in values:
        boot = value.get('boot')
        boots.setdefault(boot, len(boots))
        group = by_boot.setdefault(boot, [])
        if not value.get('source_snapshot', value.get('_reader_snapshot', False)):
            group.append(value)
    strategies = {boot: (bool(group) and all(finite(v.get('journal_monotonic', v.get('_journal_monotonic'))) for v in group),
                         any(v.get('journal_index', v.get('_journal_index', 0)) for v in group))
                  for boot, group in by_boot.items()}
    def key(value):
        mono = value.get('journal_monotonic', value.get('_journal_monotonic'))
        index = value.get('journal_index', value.get('_journal_index', 0))
        number = value.get('number', value.get('cycles'))
        counter = number if type(number) is int else 0
        native_mono, has_index = strategies[value.get('boot')]
        primary = mono if native_mono and finite(mono) else index if has_index else counter
        snapshot = bool(value.get('source_snapshot', value.get('_reader_snapshot', False)))
        return (int(value.get('boot') == current_boot), boots[value.get('boot')], int(snapshot), primary, index, counter)
    return sorted(values, key=key)


def decode_journal(lines):
    cycles, failures, errors, groups = {}, [], [], {}
    line_index = 0

    def close(boot, at, mono=None, result=None, end_known=False):
        group = groups.pop(boot, None)
        if not group:
            return
        key = group.get('summary')
        status = 'failed' if group.get('failed') else result or ('skipped' if group.get('skipped') else 'incomplete')
        target = cycles.get(key)
        if not target or status == 'failed':
            target = {'schema': 'herdr-wake-cycle-lifecycle-v1', 'boot': str(uuid.UUID(hex=boot)),
                      'cycles': None, 'finished_at': at, 'mode': 'unknown', 'rows': [],
                      'cycle_status': status, 'reason': group.get('failed') or status,
                      'started_at': group['at'],
                      '_journal_monotonic':mono, '_journal_index':line_index}
            failures.append(target)
        if end_known and group.get('known_start') and group.get('mono') is not None and mono is not None and mono >= group['mono']:
            target['duration_seconds'] = mono - group['mono']
            target['duration_source'] = 'systemd_monotonic_start_to_finish'
        elif end_known and group.get('known_start') and at >= group['at']:
            target['duration_seconds'] = at - group['at']
            target['duration_source'] = 'systemd_civil_start_to_finish'

    for line in lines:
        line_index += 1
        try:
            if len(line) > 4 * 1024 * 1024:
                raise ValueError('journal_record_too_large')
            row = json.loads(line)
            if not isinstance(row, dict) or not isinstance(row.get('MESSAGE'), str):
                raise ValueError('journal_shape_invalid')
            message = row['MESSAGE']
            stamp = int(row['__REALTIME_TIMESTAMP']) / 1_000_000
            mono = int(row['__MONOTONIC_TIMESTAMP']) / 1_000_000 if '__MONOTONIC_TIMESTAMP' in row else None
            boot = boot_key(row.get('_BOOT_ID'))
            if message.startswith('Starting '):
                if boot in groups:
                    close(boot, stamp, mono)
                groups[boot] = {'at': stamp, 'mono': mono, 'known_start':True}
                continue
            failed = (row.get('JOB_RESULT') == 'failed' or 'Main process exited' in message
                      or 'Failed with result' in message or message.startswith('Failed to start '))
            if failed:
                if boot in groups:
                    groups[boot]['failed'] = 'systemd_failure'
                    close(boot, stamp, mono, 'failed', end_known=True)
                continue
            if message.startswith('Finished '):
                close(boot, stamp, mono, 'complete' if groups.get(boot, {}).get('summary') else None, end_known=True)
                continue
            if not message.startswith('{'):
                continue
            value = json.loads(message)
            if not isinstance(value, dict):
                raise ValueError('journal_payload_invalid')
            if value.get('code') in ('wake_failed', 'cycle_already_running'):
                group = groups.setdefault(boot, {'at': stamp, 'mono': mono})
                group['failed' if value['code'] == 'wake_failed' else 'skipped'] = value['code']
                continue
            if value.get('schema') != SCHEMA:
                continue
            if not valid_cycle(value) or boot_key(value['boot']) != boot:
                raise ValueError('cycle_shape_invalid')
            key = cycle_id(value)
            if key in cycles:
                if {k: v for k, v in cycles[key].items() if not k.startswith(('duration_', '_journal_', '_after_'))} != value:
                    raise ValueError('cycle_conflicting_duplicate')
                continue
            value.pop('_reader_snapshot', None)
            value['_journal_monotonic'], value['_journal_index'] = mono, line_index
            cycles[key] = value
            if boot in groups:
                groups[boot]['summary'] = key
        except (ValueError, KeyError, TypeError, OverflowError, AttributeError):
            errors.append('registro do journal inválido ou incompleto')
    for boot, group in list(groups.items()):
        if not group.get('summary'):
            close(boot, group['at'], group.get('mono'), 'failed' if group.get('failed') else 'skipped' if group.get('skipped') else 'in_progress')
    return logical_order([*cycles.values(), *failures]), sorted(set(errors))


def project_cycle(c, state=None, names=None):
    if c.get('schema') == 'herdr-wake-cycle-lifecycle-v1':
        return {'schema': LOG_SCHEMA, 'cycle_id': hashlib.sha256(json.dumps([c['boot'], c['started_at'], c['cycle_status']]).encode()).hexdigest(),
                'at':c['finished_at'], 'boot':c['boot'], 'number':None, 'mode':'unknown', 'next_expected_at':None,
                'duration_seconds':c.get('duration_seconds'), 'duration_source':c.get('duration_source'),
                'cycle_status':c['cycle_status'], 'reason':c['reason'], 'rows':[],
                'journal_monotonic':c.get('_journal_monotonic'), 'journal_index':c.get('_journal_index', 0)}
    if not valid_cycle(c):
        raise ValueError('cycle_invalid')
    coherent = (isinstance(state, dict) and state.get('_vigia_generation_verified') is True
                and state.get('schema') == 'herdr-spaces-wake-state-v1' and state.get('mode') == c['mode'] and all(state.get(k) == c.get(k) for k in ('finished_at', 'cycles', 'boot')))
    state = state if coherent else {}
    at = c['finished_at']
    rows = []
    for raw in c['rows']:
        obs = state.get('observations', {}).get(raw['space'], {})
        if not isinstance(obs, dict):
            obs = {}
        stable = (obs.get('boot') == c['boot'] and finite(obs.get('last'))
                  and finite(obs.get('since')) and obs['last'] >= obs['since'])
        stopped_since = at - (obs['last'] - obs['since']) if stable else None
        incidents = state.get('incidents', {})
        current = incidents.get(raw['incident'], {})
        if not isinstance(current, dict):
            current = {}
        attempts = [a for a in current.get('attempts', []) if isinstance(a, dict) and finite(a.get('at')) and a['at'] <= at]
        accepted = [a for a in attempts if a.get('outcome') == 'submitted']
        simulated = [a for a in attempts if a.get('outcome') == 'simulated']
        last = attempts[-1] if attempts else None
        action, reason = raw['action'], raw['reason']
        decision = ('simulacao' if action == 'would_touch' else 'toque_aceito' if action == 'submitted'
                    else 'escalada' if action == 'escalate' else 'incerto' if action == 'unknown' else 'nao_tocou')
        if c['mode'] == 'dry-run' and action in ('submitted', 'unknown'):
            raise ValueError('dry_run_real_effect_inconsistent')
        blocked = reason in BLOCKS or reason in ('submission_unknown', 'two_touches_without_reaction', 'reaction_already_observed')
        if raw['kind'] == 'review' and stable and finite(obs.get('review_since')) and obs['last'] - obs['review_since'] < 300:
            blocked = True
        # Unknown source/identity is a blocking reason, never permission to wake.
        blocked = blocked or (action == 'wait' and reason not in ('collecting_evidence', 'idle_over_threshold', 'review_ready'))
        pending = raw['kind'] in ('idle', 'review') and action not in ('reaction', 'human')
        age = max(0, at - stopped_since) if stopped_since is not None else None
        forgotten = None if age is None else (age / 60 if pending and age > 600 and not blocked and not (accepted or simulated) and action != 'would_touch' else 0)
        reaction = at if action == 'reaction' else None
        source_name = (names or {}).get(raw['space']) if coherent else None
        rows.append({**raw, 'agent': source_name, 'agent_source': 'current_catalog' if source_name else None,
                     'incarnation_ref': obs.get('binding') or current.get('binding'), 'step_ref': obs.get('step') or current.get('step'),
                     'agent_status': 'working' if action == 'reaction' else obs.get('availability'),
                     'declared_state': 'human' if action == 'human' else None,
                     'stable_intervals': obs.get('intervals'), 'parado_desde': stopped_since,
                     'stopped_minutes': age / 60 if age is not None else None,
                     'decision': decision, 'received': bool(accepted) or action == 'submitted',
                     'delivery_proof': 'submission_receipt_not_consumption' if accepted or action == 'submitted' else 'no_real_receipt_in_observed_record',
                     'touch_number': len(accepted) + len(simulated) if coherent else None, 'last_touch_at': last.get('at') if last else None,
                     'last_outcome': last.get('outcome') if last else None,
                     'reaction_seen_at': reaction, 'esquecido_min': forgotten,
                     'review_round': raw.get('review_round'), 'published_at': None,
                     'detail_source': 'coherent_current_state' if coherent else 'journal_summary_only'})
    return {'schema': LOG_SCHEMA, 'cycle_id': cycle_id(c), 'at': at, 'boot': c['boot'], 'number': c['cycles'],
            'journal_monotonic':c.get('_journal_monotonic'), 'journal_index':c.get('_journal_index', 0),
            'source_snapshot': bool(c.get('_reader_snapshot')), 'mode': c['mode'], 'next_expected_at': c.get('next_expected_at'),
            'duration_seconds': c.get('duration_seconds'), 'duration_source': c.get('duration_source'), 'rows': rows}


def records(projected):
    output = []
    if projected.get('cycle_status') == 'in_progress':
        return []
    if finite(projected.get('duration_seconds')):
        proof = [projected['cycle_id'], projected['duration_seconds'], projected.get('duration_source')]
        output.append({'schema':LOG_SCHEMA,'record_id':hashlib.sha256(json.dumps(proof).encode()).hexdigest(),
                       'event':'cycle_duration_observed','cycle_id':projected['cycle_id'],'at':projected['at'],
                       'boot':projected['boot'],'number':projected['number'], 'duration_seconds':projected['duration_seconds'],
                       'duration_source':projected.get('duration_source')})
    if projected.get('cycle_status'):
        output.append({**{k:v for k,v in projected.items() if k != 'rows'},
                       'record_id':projected['cycle_id'], 'event':'cycle_failed' if projected['cycle_status'] in ('failed','incomplete') else 'cycle_' + projected['cycle_status']})
        return output
    events = {'would_touch': 'simulation', 'submitted': 'submission_accepted', 'unknown': 'effect_unknown',
              'escalate': 'escalation', 'reaction': 'working_observed'}
    for row in projected['rows']:
        base = {k: projected[k] for k in ('schema', 'cycle_id', 'at', 'boot', 'number', 'mode', 'duration_seconds', 'next_expected_at')}
        for event in ('space_cycle', events.get(row['action'])):
            if not event:
                continue
            key = hashlib.sha256(json.dumps([projected['cycle_id'], row['space'], event]).encode()).hexdigest()
            output.append({**base, 'record_id': key, 'event': event, 'observation': row})
    return output


def pending_log_records(items, observed_at):
    result = []
    for item in items:
        key = hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()
        result.append({'schema':LOG_SCHEMA, 'record_id':'pending-' + key, 'event':'pending_observed',
                       'at':observed_at, 'time_source':'reader_observation_not_event_time', 'pending':item})
    return result


def append_log(path, rows):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError('log_path_not_absolute')
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    st = path.parent.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError('log_directory_unsafe')
    lock_fd = os.open(str(path) + '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        lock_st = os.fstat(lock_fd)
        if not stat.S_ISREG(lock_st.st_mode) or lock_st.st_uid != os.getuid() or lock_st.st_nlink != 1 or lock_st.st_mode & 0o077:
            raise ValueError('log_lock_unsafe')
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, 'r+b') as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1 or st.st_mode & 0o077 or st.st_size > MAX_LOG:
                raise ValueError('log_file_unsafe_or_full')
            raw = stream.read(MAX_LOG + 1)
            seen = set()
            complete_end = raw.rfind(b'\n') + 1
            complete, tail = raw[:complete_end], raw[complete_end:]
            for line in complete.splitlines():
                if len(line) > 65536:
                    raise ValueError('log_oversized_record')
                value = json.loads(line)
                if not isinstance(value, dict) or value.get('schema') != LOG_SCHEMA or not isinstance(value.get('record_id'), str):
                    raise ValueError('log_shape_invalid')
                seen.add(value['record_id'])
            additional = []
            if tail:
                if len(tail) > 65536:
                    raise ValueError('log_tail_oversized_manual_recovery')
                fragment = path.with_name(path.name + '.tail-' + str(time.time_ns()))
                marker = {'schema':LOG_SCHEMA, 'record_id':hashlib.sha256(tail + str(fragment).encode()).hexdigest(),
                          'event':'log_tail_recovered','at':time.time(),'fragment':str(fragment),
                          'fragment_sha256':hashlib.sha256(tail).hexdigest()}
                additional.append(marker)
                # Only the incomplete line is removed; its bytes were fsynced first.
            pending = []
            for row in [*additional, *rows]:
                if row['record_id'] not in seen:
                    pending.append((json.dumps(row, ensure_ascii=False) + '\n').encode())
                    seen.add(row['record_id'])
            if complete_end + sum(len(x) for x in pending) > MAX_LOG:
                raise ValueError('log_limit_reached_manual_rotation_required')
            if tail:
                archive_fd = os.open(fragment, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                with os.fdopen(archive_fd, 'wb') as archive:
                    archive.write(tail); archive.flush(); os.fsync(archive.fileno())
                directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try: os.fsync(directory_fd)
                finally: os.close(directory_fd)
                # Prefix and repair marker are published together, or not at all.
                fd_new, temp_name = tempfile.mkstemp(prefix='.vigia-repair-', dir=path.parent)
                try:
                    with os.fdopen(fd_new, 'wb') as replacement:
                        replacement.write(complete)
                        replacement.writelines(pending)
                        replacement.flush(); os.fsync(replacement.fileno())
                    os.replace(temp_name, path)
                    directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try: os.fsync(directory_fd)
                    finally: os.close(directory_fd)
                finally:
                    if os.path.exists(temp_name): os.unlink(temp_name)
            elif pending:
                stream.writelines(pending); stream.flush(); os.fsync(stream.fileno())
            return len(pending)
    finally:
        os.close(lock_fd)


def pending_records(state, alerts):
    result = []
    if isinstance(state, dict) and isinstance(state.get('incidents'), dict):
        for key, item in state['incidents'].items():
            if not isinstance(item, dict):
                continue
            attempts = item.get('attempts', [])
            if not isinstance(attempts, list):
                result.append({'id':key,'space':item.get('space'),'kind':'pending_source_unproven','source':'private_state_observed_now','open':True})
                continue
            uncertain = any(isinstance(a, dict) and a.get('outcome') in ('unknown','in_flight') for a in attempts)
            if uncertain:
                result.append({'id':key,'space':item.get('space'),'kind':'historical_disposition' if item.get('reconciliation') else 'effect_uncertain' if any(a.get('outcome') == 'unknown' for a in attempts if isinstance(a, dict)) else 'submission_in_flight',
                               'source':'private_state_observed_now','open':not bool(item.get('reconciliation'))})
    for item in alerts if isinstance(alerts, list) else []:
        if isinstance(item, dict) and item.get('id') != 'wake-cycle-unavailable':
            result.append({'id':item.get('id'),'space':item.get('space_id'),'kind':item.get('reason') or 'escalation',
                           'source':'escalations_file','simulation':item.get('simulation'), 'open':True})
    return result


def dashboard(cycles, *, now, boot, errors=None, pending=None):
    cycles = logical_order(cycles, current_boot=boot)
    latest = cycles[-1] if cycles else None
    healthy = bool(latest and not latest.get('cycle_status') and latest['boot'] == boot and 0 <= now - latest['at'] <= 900)
    status = latest.get('cycle_status') if latest else None
    if latest and status == 'in_progress' and latest['boot'] == boot and 0 <= now - latest['at'] < 300:
        healthy = True
    reason = ('ciclo em andamento' if status == 'in_progress' else 'último ciclo falhou' if status in ('failed','incomplete') else 'ciclo pulado por concorrência' if status == 'skipped' else 'ciclo recente' if healthy else 'sem ciclo há mais de 15 min, reboot ou fonte ausente')
    if status == 'in_progress' and not healthy: reason = 'ciclo sem resumo há mais de 5 min'
    if status == 'skipped':
        previous = next((c for c in reversed(cycles[:-1]) if not c.get('cycle_status')), None)
        healthy = bool(previous and previous['boot'] == boot and 0 <= now - previous['at'] <= 900)
    reviews = {}
    for c in cycles:
        for row in c['rows']:
            if row['kind'] != 'review':
                continue
            key = (row['space'], row['incident'])
            entry = reviews.setdefault(key, {'space': row['space'], 'incident': row['incident'],
                'round': row['review_round'], 'published_at': None, 'first_seen_at': c['at'],
                'notice_at': None, 'simulation_at': None, 'reaction_at': None})
            if row['decision'] == 'simulacao' and entry['simulation_at'] is None:
                entry['simulation_at'] = c['at']
            if row['decision'] == 'toque_aceito' and entry['notice_at'] is None:
                entry['notice_at'] = c['at']
    return {'healthy': healthy, 'health_reason': reason,
            'latest': latest, 'cycles': cycles, 'rows': latest['rows'] if latest else [],
            'reviews': list(reviews.values()), 'pending': pending or [], 'errors': errors or []}


def problem(row):
    return ((row['esquecido_min'] or 0) > 0 or row['last_outcome'] in ('unknown', 'in_flight')
            or row['reason'] in ('submission_unknown', 'two_touches_without_reaction')
            or row['action'] == 'escalate' or row['detail_source'] == 'journal_summary_only'
            or ((row['last_outcome'] == 'submitted' or row['action'] == 'submitted') and row['reaction_seen_at'] is None)
            or row['reason'].endswith(('invalid', 'unproven', 'ambiguous', 'unavailable', 'multiple_panes')))


def hour(value):
    if not finite(value):
        return '?'
    try:
        return dt.datetime.fromtimestamp(value).astimezone().strftime('%d/%m %H:%M:%S')
    except (OverflowError, ValueError, OSError):
        return '?'


def render(view, problems=False, color=False, count=6):
    latest = view['latest'] or {}
    mode = 'SIMULAÇÃO: nenhum aviso real é enviado' if latest.get('mode') == 'dry-run' else 'envios: recibo não prova consumo'
    health = view['health_reason']
    if color and not view['healthy']:
        health = '\033[31m' + health + '\033[0m'
    lines = ['Vigia dos spaces · ' + mode, health,
             'Último ciclo: ' + hour(latest.get('at')) + ' | próximo previsto: ' + hour(latest.get('next_expected_at')),
             'SPACE | AGENTE | SITUAÇÃO | PARADO min | AVISO / Nº / HORA | REAÇÃO | ESQUECIDO min | MOTIVO']
    for row in view['rows']:
        if problems and not problem(row):
            continue
        minutes = lambda x: '?' if x is None else f'{x:.1f}'
        lines.append(' | '.join([clean(row['space'], 80), clean(row['agent'] or '?', 80),
            clean({'working':'trabalhando','stopped':'idle/done','unknown':'unknown','human':'humano'}.get(row['agent_status'] or row['declared_state'], '?'), 30), minutes(row['stopped_minutes']),
            {'simulacao':'simulado','toque_aceito':'aceito','nao_tocou':'não tocou','incerto':'incerto','escalada':'escalou'}.get(row['decision'], row['decision']) + '/' + (str(row['touch_number']) if row['touch_number'] is not None else '?') + '/' + hour(row['last_touch_at']),
            'working visto' if row['reaction_seen_at'] is not None else 'não comprovada', minutes(row['esquecido_min']),
            clean(REASONS.get(row['reason'], row['reason']), 140)]))
    lines.append('Revisões · publicação exata desconhecida quando não gravada; visto ≠ publicado')
    for row in view['reviews'][-20:]:
        notice = row['notice_at'] or row['simulation_at']
        delta = '?' if notice is None else f"{(notice - row['first_seen_at'])/60:.1f} min"
        lines.append(clean(row['space']) + ' · ' + clean(row['round'] or 'rodada não gravada') +
                     ' · vista ' + hour(row['first_seen_at']) + ' → ' + ('simulação ' if row['simulation_at'] and not row['notice_at'] else 'aviso ') +
                     hour(notice) + ' (' + delta + ') · reação à revisão não correlacionada')
    for item in view.get('pending', []):
        if problems and not item.get('open'):
            continue
        label = ('efeito incerto' if item.get('kind') == 'effect_uncertain' else 'envio em andamento; sem recibo ainda' if item.get('kind') == 'submission_in_flight' else 'proposta simulada' if item.get('simulation') else 'pendência aberta') if item.get('open') else 'disposição histórica preservada'
        lines.append('PENDÊNCIA · ' + clean(item.get('space')) + ' · ' + label + ' · ' + clean(item.get('kind')) + ' · fonte ' + clean(item.get('source')))
    lines.append('Tempo por ciclo (início → fim systemd):')
    for c in view['cycles'][-count:]:
        duration = '?' if c['duration_seconds'] is None else f"{c['duration_seconds']:.3f}s"
        flag = 'FALHOU' if c.get('cycle_status') in ('failed','incomplete') else 'PULADO' if c.get('cycle_status') == 'skipped' else 'SEM RESUMO AINDA' if c.get('cycle_status') else ''
        if color and flag == 'FALHOU': flag = '\033[31m' + flag + '\033[0m'
        lines.append(str(c['number']) + ' · ' + hour(c['at']) + ' · ' + duration + ' ' + flag)
    lines.extend('Leitura não conferida: ' + clean(e) for e in view['errors'])
    lines.append('? = dado não gravado/não comprovado; cadastro atual não prova identidade histórica.')
    return '\n'.join(lines)
