"""Pure observations and incident selection for the spaces wake timer."""
import hashlib
import json


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def defaults():
    return {'version': 1, 'interval_seconds': 300, 'idle_seconds': 600,
            'stable_intervals': 3, 'review_seconds': 300, 'retry_seconds': 600,
            'daily_limit': 6, 'night_start': 23, 'night_end': 7,
            'timezone': 'America/Sao_Paulo', 'emit_enabled': False,
            'pilot_space': 'lastro-rust', 'pilot_start': None, 'pilot_seconds': 172800,
            'old_timers': ['cerebro-despertar-relogio.timer'],
            'native_sessions': []}


def observe(obs, history, *, now, monotonic, boot, settings):
    """Advance evidence only. No terminal I/O or changes to incident delivery state."""
    space = obs['space']
    incident = digest([obs.get('binding'), space, obs.get('step')])
    base = {'space': space, 'incident': incident, 'kind': 'idle',
            'action': 'wait', 'reason': 'collecting_evidence', 'observation': obs}
    previous = history.get(space, {})
    history.pop(space, None)
    episode = obs.get('episode', previous.get('episode', 0))
    if 'episode' not in obs and previous.get('reacted') and obs.get('status') != 'working':
        episode += 1
    base['incident'] = digest([obs.get('binding'), space, obs.get('step'), 'idle', episode])
    if obs.get('error') or not obs.get('binding'):
        return dict(base, reason=obs.get('error', 'identity_unproven'))
    if obs.get('state') == 'human':
        history[space] = {'episode': episode, 'reacted': True}
        return dict(base, incident=digest([obs['binding'], space, obs.get('step'), 'human']), action='human', kind='human', reason='human_wait')
    if obs.get('paused') or obs.get('state') not in ('running', 'attention'):
        return dict(base, reason='declared_wait')
    if obs.get('status') == 'working':
        history[space] = {'episode': episode, 'reacted': True}
        return dict(base, action='reaction', reason='working_observed')
    if obs.get('status') == 'unknown' and obs.get('kind') != 'codex':
        return dict(base, reason='unknown_kind_unsupported')
    if obs.get('status') not in ('idle', 'done', 'unknown') or not obs.get('screen'):
        return dict(base, reason='availability_unproven')
    availability = 'unknown' if obs['status'] == 'unknown' else 'stopped'
    same = (previous.get('availability') == availability and previous.get('boot') == boot and previous.get('binding') == obs['binding']
            and previous.get('step') == obs.get('step')
            and previous.get('screen') == obs['screen']
            and 0 <= monotonic - previous.get('last', monotonic) <= settings['interval_seconds'] * 2)
    prior = previous if same else {}
    # Multiple immediate invocations never substitute for a full timer interval.
    interval = same and monotonic - previous['mono'] >= settings['interval_seconds']
    current = {'availability': availability, 'boot': boot, 'binding': obs['binding'], 'step': obs.get('step'),
               'screen': obs['screen'], 'episode': episode, 'last': monotonic, 'mono': monotonic if interval or not same else previous['mono'],
               'since': prior.get('since', monotonic),
               'intervals': int((monotonic - prior.get('since', monotonic)) // settings['interval_seconds'])}
    review = obs.get('review')
    if review and digest([obs['binding'], space, digest([review['id'], review['digest']])]) in obs.get('consumed_reviews', []):
        review = None
    if review:
        key = digest([review['id'], review['digest']])
        current['review'] = key
        current['review_since'] = prior.get('review_since', monotonic) if prior.get('review') == key else monotonic
        base.update(kind='review', incident=digest([obs['binding'], space, key]))
    history[space] = current
    if obs['status'] == 'unknown' and current['intervals'] < settings['stable_intervals']:
        return dict(base, reason='unknown_collecting_screen_evidence')
    if review:
        if monotonic - current['review_since'] >= settings['review_seconds']:
            return dict(base, action='touch', reason='review_ready')
    elif monotonic - current['since'] > settings['idle_seconds']:
        return dict(base, action='touch', reason='idle_over_threshold')
    return base


def message(candidate):
    obs = candidate['observation']
    if candidate['kind'] == 'review':
        review = obs['review']
        paths = '\n'.join(review['paths'])
        return (f'[aviso automático do despertador] A rodada {review["id"]} tem pareceres disponíveis. '
                f'Cobertura registrada: {review.get("coverage", "não informada")}. '
                f'Confira e consolide a rodada conforme seu protocolo.\n{paths}\n'
                'Se houver impedimento, registre o motivo e o responsável na fonte de estado do space.')
    return ('[aviso automático do despertador] O seu space declara trabalho pendente e foi observado parado. '
            f'Confira o próximo ato registrado: {obs.get("next") or obs.get("current") or "revisar o estado do plano"}. '
            'Retome dentro do mandato vigente ou registre a espera e seu responsável na fonte de estado do space.')
