"""Read-only native observations and the existing guarded submission primitive."""
import json
import os
from pathlib import Path
import subprocess
import stat

from _herdr_message_runtime import Runtime
from _herdr_wake_sources import schedule_state, read_json
from _herdr_wake_policy import digest


class WakeRuntime(Runtime):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        directory = Path('/run/user') / str(os.getuid())
        try:
            st = directory.stat()
            bus = (directory / 'bus').stat()
            if (stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()
                    and stat.S_ISSOCK(bus.st_mode) and bus.st_uid == os.getuid()):
                self.env.setdefault('XDG_RUNTIME_DIR', str(directory))
                self.env.setdefault('DBUS_SESSION_BUS_ADDRESS', 'unix:path=' + str(directory / 'bus'))
        except OSError:
            pass

    def read_screen(self, info):
        proc = subprocess.run(self.argv('pane', 'read', info['pane_id'], '--source', 'detection', '--lines', '40'),
                              env=self.env, capture_output=True, text=True, timeout=10)
        if proc.returncode or not proc.stdout.strip() or len(proc.stdout.encode()) > 65536:
            raise ValueError('screen_unavailable')
        # Keep significant output and input unchanged. No spinner/clock stripping
        # that could hide real work. Only the digest is persisted.
        return proc.stdout

    def guard_unknown(self, info):
        """Require native can-send 0; allow its unknown label only with caller evidence."""
        guard = Path(__file__).resolve().with_name('herdr-can-send')
        try:
            result = subprocess.run([str(guard), info['pane_id'], '--json'], env=self.env,
                                    capture_output=True, text=True, timeout=35)
            data = json.loads(result.stdout)
            if (result.returncode or not isinstance(data, dict) or data.get('codigo') != 0
                    or data.get('pode_enviar') is not True or data.get('pane') != info['pane_id']
                    or data.get('status') not in ('idle', 'done', 'unknown')):
                return False, 'guard_refused'
            return True, None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False, 'guard_unreadable'

    def prepare_candidate(self, observation):
        """Wake-specific unknown evidence; never changes the shared Runtime rules."""
        expected = observation['endpoint']
        observed = self.get(expected['pane_id'])
        from _herdr_message_ledger import same_endpoint
        if not same_endpoint(expected, observed):
            return False, 'endpoint_changed', observed
        if observed.get('agent_status') != 'unknown':
            return self.prepare(expected)
        if observation.get('status') != 'unknown':
            return False, 'availability_class_changed', observed
        if observed.get('agent') != 'codex' or observed.get('interactive_ready') is False:
            return False, 'target_busy', observed
        from _herdr_codex_status import codex_ocioso_pela_tela
        text = self.read_screen(observed)
        if digest(text) != observation.get('screen') or not codex_ocioso_pela_tela(text):
            return False, 'unknown_screen_changed_or_busy', observed
        allowed, reason = self.guard_unknown(observed)
        if not allowed:
            return False, reason, observed
        again = self.get(expected['pane_id'])
        if (not same_endpoint(expected, again) or any(observed.get(k) != again.get(k)
                for k in ('agent_status', 'state_change_seq', 'revision'))
                or digest(self.read_screen(again)) != observation['screen']):
            return False, 'preflight_changed', again
        return True, None, again

    def project_root(self, cwd):
        import _herdr_dispatch as core
        return core.project_root(cwd)

    def exclusivity(self, settings, registry, agents, target=None):
        reasons = []
        units = [u for timer in settings['old_timers'] for u in (timer, timer.removesuffix('.timer') + '.service')]
        for unit in units:
            try:
                proc = subprocess.run(['systemctl', '--user', 'show', unit, '-p', 'LoadState', '-p', 'ActiveState'],
                                      env=self.env, capture_output=True, text=True, timeout=5)
                values = dict(line.split('=', 1) for line in proc.stdout.splitlines() if '=' in line)
                if proc.returncode or values.get('LoadState') not in ('loaded', 'not-found', 'masked'):
                    reasons.append('old_timer_unobservable')
                elif values['LoadState'] in ('loaded', 'masked') and values.get('ActiveState') not in ('inactive', 'failed'):
                    reasons.append('old_timer_active')
            except (OSError, ValueError, subprocess.TimeoutExpired):
                reasons.append('old_timer_unobservable')
        if target is not None:
            try:
                current = self.read('agent', 'list')['agents']
                expected = [a for a in agents if a.get('name') == registry.get('coordenador')]
                actual = [a for a in current if a.get('name') == registry.get('coordenador')]
                from _herdr_message_ledger import endpoint
                if (len(expected) > 1 or len(actual) > 1 or len(expected) != len(actual)
                        or (expected and endpoint(expected[0]) != endpoint(actual[0]))):
                    reasons.append('coordinator_incarnation_changed_or_unproven')
                agents = current
            except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                reasons.append('coordinator_reobservation_failed')
        sources = set(settings['native_sessions'])
        # Native cron and /loop share the Claude scheduling tools. The configured
        # coordinator source survives a closed coordinator UI; active executors
        # are additionally observed from their native session transcripts.
        relevant = {registry.get('coordenador')}
        if target is not None:
            relevant.add(target.get('name'))
        coordinator_found = any(a.get('agent') == 'claude' and a.get('name') == registry.get('coordenador') for a in agents)
        if not coordinator_found and not settings['native_sessions']:
            reasons.append('coordinator_schedule_source_unconfigured')
        for agent in agents:
            if agent.get('agent') != 'claude' or agent.get('name') not in relevant:
                continue
            session = (agent.get('agent_session') or {}).get('value')
            if not isinstance(session, str) or any(c not in '0123456789abcdef-' for c in session):
                reasons.append('native_schedule_session_unproven')
                continue
            matches = list((Path.home() / '.claude/projects').glob('*/' + session + '.jsonl'))
            if len(matches) != 1:
                reasons.append('native_schedule_source_missing')
            else:
                sources.add(str(matches[0]))
        if not sources:
            reasons.append('native_schedule_coverage_missing')
        for path in sorted(sources):
            try:
                observed = schedule_state(path)
                if not observed['clear']:
                    reasons.append('native_cron_or_loop_active')
            except (OSError, ValueError, TypeError, KeyError):
                reasons.append('native_schedule_unobservable')
        return {'clear': not reasons, 'reasons': sorted(set(reasons)), 'sources_checked': len(sources)}

    def validate_declaration(self, observation, registry):
        try:
            current = read_json(registry['_source_path'])
            state = read_json(observation['state_path'])
            if observation.get('review'):
                from _herdr_wake_sources import latest_review
                event = latest_review(self.project_root(observation['endpoint']['cwd']), observation['space'], state)
                if event != observation['review']:
                    return False
            return (digest(current) == registry['_source_digest']
                    and digest(state) == observation['state_digest']
                    and state.get('state') in ('running', 'attention'))
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def notify(self, title, text):
        try:
            proc = subprocess.run(['notify-send', '--app-name=herdr-spaces-wake', '--', title, text],
                                  env=self.env, capture_output=True, text=True, timeout=5)
            return 'submitted' if proc.returncode == 0 else 'unknown'
        except (OSError, subprocess.TimeoutExpired):
            return 'unknown'
