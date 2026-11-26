"""One wake cycle. Intent is durable before every externally visible effect."""
import datetime as dt
from contextlib import nullcontext
from zoneinfo import ZoneInfo

from _herdr_message_ledger import MessageError
from _herdr_wake_policy import observe, message, digest
from _herdr_wake_store import resolve


def alert(candidate, reason):
    obs = candidate['observation']
    return {'id': 'wake-' + candidate['incident'], 'space_id': candidate['space'],
            'space': f'pedido por: {obs.get("name", candidate["space"])} · sobre: {obs.get("current", reason)}',
            'pergunta': ('Qual é o próximo ato para esta espera?' if reason == 'human_wait'
                         else 'O executor precisa de intervenção para continuar?'),
            'contexto': f'Motivo: {reason}. Fonte: {obs.get("state_path", "indisponível")}',
            'recomendacao': obs.get('next', ''), 'reason': reason}


def advance_incident(candidate, state):
    key = candidate['incident']
    if key not in state['incidents']:
        state['incidents'][key] = {'space': candidate['space'], 'kind': candidate['kind'],
                                   'attempts': [], 'resolved': False, 'alert': None,
                                   'binding': candidate['observation'].get('binding'),
                                   'step': candidate['observation'].get('step'),
                                   'created_at': state.get('finished_at', 0),
                                   'uncertain_alert': alert(candidate, 'submission_unknown')}
    return state['incidents'][key]


def cycle(store, runtime, observations, registry, agents, settings, *, emit, now, monotonic, boot):
    mode = 'emit' if emit else 'dry-run'
    with store.lock():
        state = store.load(mode)
        # An intent whose result was never persisted is an uncertain effect.
        for incident in state['incidents'].values():
            for attempt in incident['attempts']:
                if attempt['outcome'] == 'in_flight':
                    attempt['outcome'] = 'unknown'
            if not incident.get('reconciliation') and any(a['outcome'] == 'unknown' for a in incident['attempts']):
                incident['resolved'] = False
                incident['alert'] = incident.get('uncertain_alert') or {
                    'id': 'wake-unknown-' + incident['space'], 'space_id': incident['space'],
                    'space': incident['space'], 'pergunta': 'Conferir efeito incerto do despertador?',
                    'contexto': 'submission_unknown', 'recomendacao': 'Reconciliar com evidência, sem reenvio.',
                    'reason': 'submission_unknown'}
        clock_reset = now < state.get('finished_at', now)
        if clock_reset:
            state['observations'] = {}
        exclusive = runtime.exclusivity(settings, registry, agents)
        rows = []
        zone = ZoneInfo(settings['timezone'])
        local = dt.datetime.fromtimestamp(now, zone)
        day = local.date().isoformat()
        night = (local.hour >= settings['night_start'] or local.hour < settings['night_end'])
        decisions = registry.get('_decision_ids', [])
        for obs in observations:
            obs = dict(obs)
            episodes = state.setdefault('episodes', {})
            episode_key = digest([obs.get('binding'), obs['space'], obs.get('step')])
            episode = episodes.setdefault(episode_key, {'value': 0, 'reacted': False})
            episode.update(last_seen=now, space=obs['space'], binding=obs.get('binding'), step=obs.get('step'))
            if not obs.get('error'):
                if obs.get('status') == 'working' or obs.get('state') == 'human':
                    episode['reacted'] = True
                elif episode['reacted']:
                    episode['value'] += 1
                    episode['reacted'] = False
            obs['episode'] = episode['value']
            consumed = state.setdefault('consumed_reviews', [])
            obs['consumed_reviews'] = consumed
            candidate = observe(obs, state['observations'], now=now, monotonic=monotonic,
                                boot=boot, settings=settings)
            row = {k: candidate[k] for k in ('space', 'incident', 'kind', 'action', 'reason')}
            rows.append(row)
            if not obs.get('error'):
                for old_key, old in state['incidents'].items():
                    changed = old.get('step') != obs.get('step')
                    uncertain = any(a['outcome'] in ('unknown', 'in_flight') for a in old['attempts'])
                    if old['space'] == obs['space'] and old.get('binding') == obs.get('binding') and changed and not uncertain:
                        resolve(state, old_key, old)
            if not obs.get('error') and obs.get('state') != 'human':
                for old in state['incidents'].values():
                    if old['space'] == obs['space'] and old['kind'] == 'human':
                        old['resolved'] = True
            if obs.get('review') and candidate['incident'] in consumed and candidate['kind'] == 'review':
                # Re-evaluate only the event choice; evidence was already sampled above.
                obs['consumed_reviews'] = consumed
                candidate = observe(obs, state['observations'], now=now, monotonic=monotonic, boot=boot, settings=settings)
                row.update({k: candidate[k] for k in ('incident', 'kind', 'action', 'reason')})
            if candidate['action'] == 'reaction':
                for key, item in state['incidents'].items():
                    if item['space'] == obs['space'] and item['kind'] != 'human' and not any(a['outcome'] in ('unknown', 'in_flight') for a in item['attempts']):
                        resolve(state, key, item)
                continue
            if candidate['action'] not in ('touch', 'human'):
                continue
            if candidate['action'] == 'human':
                for key, old in state['incidents'].items():
                    if (old['kind'] != 'human' and old.get('binding') == obs.get('binding')
                            and old.get('step') == obs.get('step')
                            and not any(a['outcome'] in ('unknown', 'in_flight') for a in old['attempts'])):
                        resolve(state, key, old)
                candidate['kind'] = 'human'
                incident = advance_incident(candidate, state)
                incident['resolved'] = False
                if [obs['space'], obs.get('decision_id')] not in decisions or not obs.get('decision_id'):
                    incident['alert'] = alert(candidate, 'human_wait')
                else:
                    incident['alert'] = None
                row['reason'] = 'human_item_recorded' if incident['alert'] else 'human_item_already_visible'
                continue
            if any(not old.get('reconciliation') and old.get('binding') == obs.get('binding')
                   and old.get('step') == obs.get('step') and any(a['outcome'] in ('unknown', 'in_flight') for a in old['attempts'])
                   for old in state['incidents'].values()):
                row.update(action='wait', reason='submission_unknown')
                continue
            incident = advance_incident(candidate, state)
            attempts = incident['attempts']
            if incident['resolved']:
                row.update(action='wait', reason='reaction_already_observed')
                continue
            if any(a['outcome'] == 'unknown' for a in attempts):
                incident['alert'] = alert(candidate, 'submission_unknown')
                row.update(action='wait', reason='submission_unknown')
                continue
            confirmed = [a for a in attempts if a['outcome'] in ('submitted', 'simulated')]
            if confirmed:
                last = confirmed[-1]
                if last.get('boot') != boot or clock_reset:
                    last.update(boot=boot, mono=monotonic)
                elapsed = monotonic - last.get('mono', monotonic)
            else:
                elapsed = 0
            if confirmed and elapsed < settings['retry_seconds']:
                row.update(action='wait', reason='waiting_reaction')
                continue
            if len(confirmed) >= 2:
                incident['alert'] = alert(candidate, 'two_touches_without_reaction')
                row.update(action='escalate', reason='two_touches_without_reaction')
                if emit and not night and 'desktop' not in incident:
                    incident['desktop'] = 'unknown'
                    store.save(state)
                    incident['desktop'] = runtime.notify('Herdr: executor sem retorno',
                                                        'Confira o item do despertador no painel.')
                    store.save(state)
                continue
            quota_key = day + ':' + obs['space']
            if state['daily'].get(quota_key, 0) >= settings['daily_limit']:
                incident['alert'] = alert(candidate, 'daily_brake')
                row.update(action='wait', reason='daily_brake')
                continue
            if clock_reset:
                row.update(action='wait', reason='wall_clock_reset_collecting_evidence')
                continue
            if not exclusive['clear']:
                row.update(action='wait', reason='competing_scheduler_or_unknown')
                continue
            if emit and (not settings['emit_enabled'] or settings['pilot_start'] is None
                         or obs['space'] != settings['pilot_space']
                         or not 0 <= now - settings['pilot_start'] < settings['pilot_seconds']):
                row.update(action='wait', reason='pilot_not_authorized_or_expired')
                continue
            try:
                with (runtime.reservation(obs['endpoint']) if emit else nullcontext()):
                    if not runtime.exclusivity(settings, registry, agents, obs['endpoint'])['clear']:
                        row.update(action='wait', reason='target_scheduler_active_or_unknown')
                        continue
                    if not runtime.validate_declaration(obs, registry):
                        row.update(action='wait', reason='declaration_changed')
                        continue
                    allowed, why, _ = (runtime.prepare_candidate(obs) if hasattr(runtime, 'prepare_candidate') else runtime.prepare(obs['endpoint']))
                    if not allowed:
                        row.update(action='wait', reason=why or 'guard_refused')
                        continue
                    if not emit:
                        attempts.append({'at': now, 'mono': monotonic, 'boot': boot, 'outcome': 'simulated'})
                        state['daily'][quota_key] = state['daily'].get(quota_key, 0) + 1
                        row['action'] = 'would_touch'
                        continue
                    # Recheck competing schedulers immediately before admission.
                    if not runtime.exclusivity(settings, registry, agents, obs['endpoint'])['clear']:
                        row.update(action='wait', reason='exclusivity_changed')
                        continue
                    if not runtime.validate_declaration(obs, registry):
                        row.update(action='wait', reason='declaration_changed')
                        continue
                    allowed, why, _ = (runtime.prepare_candidate(obs) if hasattr(runtime, 'prepare_candidate') else runtime.prepare(obs['endpoint']))
                    if not allowed:
                        row.update(action='wait', reason=why or 'guard_refused')
                        continue
                    attempt = {'at': now, 'mono': monotonic, 'boot': boot, 'outcome': 'in_flight'}
                    attempts.append(attempt)
                    store.save(state)
                    outcome, detail = runtime.submit(obs['endpoint'], message(candidate))
                    attempt.update(outcome=outcome, detail=detail)
                    if outcome == 'submitted':
                        state['daily'][quota_key] = state['daily'].get(quota_key, 0) + 1
                    elif outcome not in ('deferred', 'failed'):
                        attempt['outcome'] = 'unknown'
                    if attempt['outcome'] == 'unknown':
                        incident['alert'] = incident['uncertain_alert']
                    row.update(action=attempt['outcome'], reason=detail or 'native_result')
                    store.save(state)
            except (MessageError, OSError, RuntimeError):
                row.update(action='wait', reason='reservation_or_observation_unavailable')
        # Retain unresolved/uncertain effects; prune only old resolved episodes.
        state['incidents'] = {k: v for k, v in state['incidents'].items() if v.get('reconciliation') or any(a['outcome'] in ('unknown', 'in_flight') for a in v['attempts']) or not v['resolved'] or now - v.get('created_at', now) < 7 * 86400}
        state['episodes'] = {k: v for k, v in state.get('episodes', {}).items()
                             if now - v.get('last_seen', now) < 7 * 86400 or any(
                                 i.get('binding') == v.get('binding') and i.get('step') == v.get('step')
                                 and (not i['resolved'] or any(a['outcome'] in ('unknown', 'in_flight') for a in i['attempts']))
                                 for i in state['incidents'].values())}
        # Only a verified newer/different linked review proves an old tombstone obsolete.
        for obs in observations:
            if not obs.get('error') and obs.get('review'):
                event = obs['review']
                linked = digest([obs['binding'], obs['space'], digest([event['id'], event['digest']])])
                meta = state.setdefault('consumed_review_meta', {})
                for key, value in list(meta.items()):
                    if key != linked and value == {'space': obs['space'], 'binding': obs['binding']} and key not in state['incidents']:
                        meta.pop(key)
                        state['consumed_reviews'] = [k for k in state.get('consumed_reviews', []) if k != key]
        state['daily'] = {k: v for k, v in state['daily'].items() if k.startswith(day + ':')}
        state['cycles'] += 1
        state.update(finished_at=now, boot=boot)
        summary = {'schema': 'herdr-spaces-wake-summary-v1', 'mode': mode, 'finished_at': now,
                   'clock_reset': clock_reset, 'boot': boot, 'cycles': state['cycles'], 'rows': rows,
                   'exclusivity': exclusive, 'next_expected_at': now + settings['interval_seconds']}
        alerts = [x['alert'] for x in state['incidents'].values() if x.get('alert') and not x['resolved']]
        for item in alerts:
            item['simulation'] = not emit
        store.save(state)
        store.publish(summary, alerts)
        return summary
