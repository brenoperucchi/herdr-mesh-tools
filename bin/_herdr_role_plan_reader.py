"""Read-only collection for a rename plan. Observations never authorize effects."""
from pathlib import Path
import os

from _herdr_message_ledger import endpoint, same_endpoint
from _herdr_message_runtime import process_observation, unique_caller_session
from _herdr_role_transition import PlanRefused, plan_names


def collect(runtime, steps, *, observe_process=process_observation, boot_reader=None):
    if not isinstance(steps, list) or not steps or len(steps) > 32:
        raise PlanRefused('invalid_plan')
    if boot_reader is None:
        boot_reader = lambda: Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    boot = boot_reader()
    if not isinstance(boot, str) or not boot:
        raise PlanRefused('boot_unproven')
    agents = runtime.read('agent', 'list').get('agents')
    if not isinstance(agents, list) or any(not isinstance(a, dict) for a in agents):
        raise PlanRefused('registry_unavailable')
    occupied = {}
    for agent in agents:
        name, pane = agent.get('name'), agent.get('pane_id')
        if name:
            if not isinstance(name, str) or not isinstance(pane, str) or not pane or name in occupied:
                raise PlanRefused('registry_ambiguous')
            occupied[name] = pane
    snapshots, evidence = [], []
    for step in steps:
        if not isinstance(step, dict) or set(step) != {'old_name', 'pane_id', 'new_name'}:
            raise PlanRefused('invalid_step')
        old, pane = step['old_name'], step['pane_id']
        if occupied.get(old) != pane:
            raise PlanRefused('target_changed')
        info = runtime.get(pane)
        if info.get('name') != old:
            raise PlanRefused('target_changed')
        unique_caller_session(endpoint(info), agents)
        process_info = runtime.read('pane', 'process-info', '--pane', pane).get('process_info')
        if not isinstance(process_info, dict) or process_info.get('pane_id') != pane:
            raise PlanRefused('process_unproven')
        foreground = process_info.get('foreground_processes')
        if not isinstance(foreground, list) or any(not isinstance(p, dict) for p in foreground):
            raise PlanRefused('process_unproven')
        candidates = [p for p in foreground if p.get('name') == info['agent']]
        if len(candidates) != 1 or type(candidates[0].get('pid')) is not int or candidates[0]['pid'] <= 0:
            raise PlanRefused('process_unproven')
        pid = candidates[0]['pid']
        proc = observe_process(pid)
        if not isinstance(proc, dict) or not proc.get('start') or not proc.get('exe'):
            raise PlanRefused('process_unproven')
        if (not isinstance(candidates[0].get('cwd'), str)
                or os.path.realpath(candidates[0]['cwd']) != os.path.realpath(info['cwd'])
                or not isinstance(candidates[0].get('argv'), list)
                or candidates[0]['argv'] != proc.get('argv')):
            raise PlanRefused('process_changed')
        again = runtime.get(pane)
        process_again = runtime.read('pane', 'process-info', '--pane', pane).get('process_info')
        if (not same_endpoint(info, again) or info.get('tab_id') != again.get('tab_id')
                or process_again != process_info or observe_process(pid) != proc or boot_reader() != boot):
            raise PlanRefused('observation_changed')
        snapshot = endpoint(again)
        snapshot['tab_id'] = again.get('tab_id')
        snapshot['process'] = dict(pid=pid, start=proc['start'], boot=boot, exe=proc['exe'])
        snapshots.append(snapshot)
        evidence.append((proc, process_info))
    final = runtime.read('agent', 'list').get('agents')
    if not isinstance(final, list) or any(not isinstance(a, dict) for a in final):
        raise PlanRefused('registry_unavailable')
    final_names = {a.get('name'): a.get('pane_id') for a in final if a.get('name')}
    if final_names != occupied or len(final_names) != sum(bool(a.get('name')) for a in final):
        raise PlanRefused('registry_changed')
    by_pane = {}
    for agent in final:
        pane = agent.get('pane_id')
        if not isinstance(pane, str) or not pane or pane in by_pane:
            raise PlanRefused('registry_ambiguous')
        by_pane[pane] = agent
    for snapshot, (proc, prior_process_info) in zip(snapshots, evidence):
        pane = snapshot['pane_id']
        registered = by_pane.get(pane)
        if (registered is None or not same_endpoint(snapshot, registered)
                or snapshot['tab_id'] != registered.get('tab_id')):
            raise PlanRefused('observation_changed')
        unique_caller_session(snapshot, final)
        current = runtime.get(pane)
        current_process_info = runtime.read('pane', 'process-info', '--pane', pane).get('process_info')
        if (not same_endpoint(snapshot, current) or snapshot['tab_id'] != current.get('tab_id')
                or current_process_info != prior_process_info
                or observe_process(snapshot['process']['pid']) != proc or boot_reader() != boot):
            raise PlanRefused('observation_changed')
    result = plan_names(snapshots, [step['new_name'] for step in steps], occupied)
    result['scope'] = runtime.scope
    result['route_verification'] = 'not_observed'
    result['authority'] = 'none_read_only'
    return result
