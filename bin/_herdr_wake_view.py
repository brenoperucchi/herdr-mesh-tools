"""Read-only projection, evaluated by the panel even when the cycle is stopped."""
import os
from pathlib import Path
import time

from _herdr_wake_sources import read_json, clean


def project(directory, now=None, boot=None):
    now = time.time() if now is None else now
    directory = Path(directory)
    result = {'schema': 'herdr-spaces-wake-view-v1', 'healthy': False,
              'reason': 'no_cycle_observed', 'summary': None, 'itens': []}
    try:
        summary = read_json(directory / 'summary.json')
        if summary.get('schema') != 'herdr-spaces-wake-summary-v1':
            raise ValueError('summary_schema_invalid')
        finished = summary['finished_at']
        if type(finished) not in (int, float):
            raise ValueError('summary_time_invalid')
        age = now - finished
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip() if boot is None else boot
        healthy = 0 <= age <= 900 and summary.get('boot') == boot
        failure = directory / 'failure.json'
        if failure.exists():
            failed_at = read_json(failure).get('at')
            if type(failed_at) not in (int, float):
                raise ValueError('failure_time_invalid')
            if failed_at >= finished:
                healthy = False
        result.update(healthy=healthy, reason='recent_cycle' if healthy else 'no_cycle_over_15min_or_reboot',
                      age_seconds=age, summary=summary)
        alerts = read_json(directory / 'escalations.json')
        if alerts.get('schema') != 'herdr-spaces-wake-alerts-v1' or not isinstance(alerts.get('itens'), list):
            raise ValueError('alerts_schema_invalid')
        # Simulated proposals stay visible through status, never as real decisions.
        result['proposals'] = alerts['itens'] if summary.get('mode') == 'dry-run' else []
        result['itens'] = [] if summary.get('mode') == 'dry-run' else alerts['itens']
    except (OSError, ValueError, KeyError, TypeError):
        result.update(healthy=False, reason='wake_source_unavailable')
    if not result['healthy']:
        result['itens'].append({'id': 'wake-cycle-unavailable', 'space_id': 'herdr-mesh-tools',
                               'space': 'pedido por: despertador · sobre: saúde do ciclo',
                               'pergunta': 'O despertador precisa de conferência?',
                               'contexto': result['reason'],
                               'recomendacao': 'Conferir status, agenda e journal do serviço.'})
    return result


def hook_text(directory):
    value = project(directory)
    summary = value.get('summary') or {}
    lines = ['Despertador dos spaces: ' + value['reason']]
    for row in summary.get('rows', []):
        lines.append(clean(row.get('space', '?')) + ' — ' + clean(row.get('action', '?')) + ' — ' + clean(row.get('reason', '?')))
    return '\n'.join(lines)
