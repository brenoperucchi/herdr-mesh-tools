"""One-shot observation only. No authority, persistence, delivery or recovery."""
import hashlib
import json
import re
import stat
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from _herdr_message_ledger import MessageError, endpoint, encode

FIELDS = ('name', 'agent', 'pane_id', 'workspace_id', 'terminal_id', 'cwd', 'agent_session')
SESSION = ('kind', 'source', 'value')
UNPROVEN = {
    'brokered_execution_requires_client_binding', 'session_claimed_by_multiple_panes',
    'incomplete endpoint', 'session missing', 'caller missing, changed or ambiguous',
    'ambiguous foreground ancestry', 'invalid foreground ownership', 'invalid process order',
    'process identity changed', 'process ancestry changed', 'indirect_foreground_ancestry',
    'caller changed', 'caller endpoint changed', 'process context changed',
    'process changed', 'foreign process owner', 'process ancestry too deep',
    'opencode service chain incomplete', 'opencode service not proven',
    'opencode service not under the user manager', 'opencode session not proven',
    'opencode binaries not installed paths', 'opencode service outside the herdr unit',
    'more than one opencode pane', 'opencode pane not connected to the service',
}
UNAVAILABLE = {'herdr_read_failed', 'endpoint_missing', 'process ancestry unavailable',
               'process observation unavailable', 'invalid agent list', 'malformed process info',
               'shell not observed', 'malformed foreground processes', 'foreground not observed',
               'process command unavailable', 'invalid agent observation',
               'process environment unavailable', 'process cgroup unavailable',
               'process sockets unavailable',
               'process executable unavailable'}


class InputError(ValueError):
    pass


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


LIMITS = {'name': 512, 'agent': 128, 'pane_id': 128, 'workspace_id': 128,
          'terminal_id': 256, 'cwd': 4096}
SESSION_LIMITS = {'kind': 32, 'source': 128, 'value': 4096}


def text_quality(value, limit):
    if not isinstance(value, str): return 'wrong_type'
    if not value: return 'empty'
    if not value.isprintable(): return 'unsafe_text'
    if len(value.encode('utf-8')) > limit: return 'too_large'
    return None


def safe_text(value, limit=512):
    return text_quality(value, limit) is None


def project_quality(info):
    fields, missing, invalid = {}, [], {}
    for key in FIELDS:
        if key not in info:
            missing.append(key)
            continue
        value = info[key]
        if key == 'agent_session':
            if (not isinstance(value, dict) or any(k not in value for k in SESSION)
                    or any(text_quality(value[k], SESSION_LIMITS[k]) for k in SESSION)):
                invalid[key] = 'invalid_session'
            else:
                fields[key] = {k: value[k] for k in SESSION}
        else:
            error = text_quality(value, LIMITS[key])
            if error: invalid[key] = error
            else: fields[key] = value
    return dict(fields=fields, fields_missing=missing, fields_invalid=invalid)


def project(info):
    return project_quality(info)['fields']


def normalized_error(exc):
    value = str(exc)
    if value.startswith('identity_unproven: '):
        value = value[len('identity_unproven: '):]
    if value in UNPROVEN:
        return 'unproven', value
    if value in UNAVAILABLE:
        return 'unknown', value
    return 'unknown', 'observation_unavailable'


def no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate')
        result[key] = value
    return result


def reference(raw):
    result = dict(provenance='operator_claim', accepted=False,
                  sha256=hashlib.sha256(raw).hexdigest() if isinstance(raw, bytes) else None)
    try:
        if not isinstance(raw, bytes) or not raw or len(raw) > 32768:
            raise ValueError('size')
        doc = json.loads(raw.decode('utf-8'), object_pairs_hook=no_duplicates)
        if (not isinstance(doc, dict) or set(doc) != {'schema_version', 'endpoint'}
                or type(doc['schema_version']) is not int or doc['schema_version'] != 1):
            raise ValueError('schema')
        item = doc['endpoint']
        if (not isinstance(item, dict) or set(item) != set(FIELDS)
                or not isinstance(item.get('agent_session'), dict)
                or set(item['agent_session']) != set(SESSION)
                or len(project(item)) != len(FIELDS)):
            raise ValueError('endpoint')
        endpoint(item)
        result.update(accepted=True, endpoint=project(item))
    except (ValueError, UnicodeError, TypeError, MessageError):
        result['rejected_reason'] = 'invalid_reference'
    return result


def reference_file(path):
    # No-follow, nonblocking and bounded: never hang on FIFO or follow a symlink.
    if not isinstance(path, str) or not Path(path).is_absolute():
        return dict(provenance='operator_claim', accepted=False, rejected_reason='absolute_reference_required')
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError('not regular')
        return reference(os.read(fd, 32769))
    except OSError:
        return dict(provenance='operator_claim', accepted=False, rejected_reason='reference_unavailable')
    finally:
        if fd is not None:
            os.close(fd)


def diagnose(runtime, *, case, selector, operator_reference=None):
    if not isinstance(case, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9:._/-]{0,127}', case):
        raise InputError('invalid_case')
    if not isinstance(runtime.scope, str) or not re.fullmatch(r'[a-f0-9]{64}', runtime.scope):
        raise InputError('invalid_scope')
    if (not isinstance(selector, dict) or set(selector) != {'kind', 'value'}
            or selector['kind'] not in ('name', 'pane') or not safe_text(selector['value'], 128)):
        raise InputError('invalid_selector')
    kind, value = selector['kind'], selector['value']
    pattern = r'w[A-Za-z0-9]+:p[A-Za-z0-9]+' if kind == 'pane' else r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}'
    if not re.fullmatch(pattern, value):
        raise InputError('invalid_selector')
    result = dict(schema_version=1, cause_taxonomy_version=1, case_id=case,
                  diagnostic_id=digest(['herdr-identity-diagnostic/v1', runtime.scope, case]),
                  routing_scope=runtime.scope, sample_id=str(uuid.uuid4()),
                  observed_at=datetime.now(timezone.utc).isoformat(),
                  authority='none_read_only', admission='not_evaluated_by_diagnostic',
                  grants=[], effects=[], continuity='not_provable_by_this_tool',
                  root_cause='unknown', complete=True)
    caller = dict(proof='unknown', cause_completeness='first_refusal_only')
    try:
        observed = endpoint(runtime.caller())
        quality = project_quality(observed)
        caller.update(proof='proven', endpoint=quality['fields'], cause=None, fields_invalid=quality['fields_invalid'])
        if quality['fields_invalid']: result['complete'] = False
    except (MessageError, OSError, ValueError, TypeError, KeyError) as exc:
        state, cause = normalized_error(exc)
        caller.update(proof=state, cause=cause)
        if state == 'unknown': result['complete'] = False
    result['caller'] = caller
    target = dict(selector=dict(selector), evidence='metadata_only', lookup='unknown',
                  sources=[], fields={}, fields_missing=list(FIELDS), fields_invalid={}, causes=[],
                  same_session_panes=[], same_session_quality='not_observed', read_errors=[])
    observed = None
    try:
        data = runtime.read('agent', 'get', value)
        if not isinstance(data, dict) or not isinstance(data.get('agent'), dict):
            raise MessageError('herdr_read_failed')
        observed = data['agent']; target['sources'].append('agent get')
        if observed.get('pane_id' if kind == 'pane' else 'name') != value:
            raise MessageError('herdr_read_failed')
        target['lookup'] = 'observed'
    except (MessageError, OSError, ValueError, TypeError, KeyError) as exc:
        observed = None
        if isinstance(exc, MessageError) and str(exc) == 'endpoint_missing':
            target['lookup'] = 'not_found_for_selector'
            if kind == 'pane':
                try:
                    data = runtime.read('pane', 'get', value)
                    observed = data.get('pane') if isinstance(data, dict) else None
                    if not isinstance(observed, dict) or observed.get('pane_id') != value:
                        raise MessageError('herdr_read_failed')
                    target['sources'].append('pane get'); target['lookup'] = 'pane_only'
                except (MessageError, OSError, ValueError, TypeError, KeyError):
                    observed = None; target['lookup'] = 'unknown'
                    target['read_errors'].append('pane_observation_unavailable')
        else:
            target['read_errors'].append('agent_observation_unavailable')
        if target['lookup'] == 'unknown': result['complete'] = False
    if observed is not None:
        quality = project_quality(observed)
        target.update(quality)
        target['fields_source'] = target['sources'][-1]
        if quality['fields_invalid']:
            result['complete'] = False
            target['same_session_quality'] = 'unknown'
            target['causes'].append('fields_not_representable')
        target['native_status'] = observed.get('agent_status') if observed.get('agent_status') in ('working','idle','done','blocked','unknown') else 'unknown'
        if 'name' in target['fields_missing']:
            target['causes'].append('name_missing_in_observation')
        if 'agent_session' in target['fields']:
            try:
                listed = runtime.read('agent', 'list').get('agents')
                if not isinstance(listed, list) or any(not isinstance(item, dict) for item in listed):
                    raise MessageError('herdr_read_failed')
                matches = []
                for item in listed:
                    fields = project(item)
                    if (fields.get('agent') == target['fields'].get('agent')
                            and fields.get('agent_session') == target['fields']['agent_session']
                            and 'pane_id' in fields): matches.append(fields['pane_id'])
                target['same_session_panes'] = sorted(set(matches))
                target['same_session_quality'] = 'observed'
                target['sources'].append('agent list (independent observation)')
                peers = [project_quality(item) for item in listed if item.get('pane_id') == target['fields'].get('pane_id')]
                if quality['fields_invalid'] or any(peer['fields_invalid'] for peer in peers):
                    target['same_session_quality'] = 'unknown'
                    target['causes'].append('source_comparison_unavailable')
                    result['complete'] = False
                elif len(peers) != 1 or peers[0]['fields'] != target['fields']:
                    target['lookup'] = 'incoherent'
                    target['same_session_quality'] = 'unknown'
                    target['causes'].append('target_not_consistent_across_sources')
                    result['complete'] = False
            except (MessageError, OSError, ValueError, TypeError, KeyError):
                target['read_errors'].append('agent_list_unavailable'); target['same_session_quality'] = 'unknown'; result['complete'] = False
    result['target'] = target
    if operator_reference is None:
        ref = dict(provenance='operator_claim', accepted=False, rejected_reason='not_supplied')
    elif not isinstance(operator_reference, dict):
        ref = dict(provenance='operator_claim', accepted=False, rejected_reason='invalid_reference')
    elif operator_reference.get('accepted') is True:
        # A caller-provided dict is not authentication; revalidate a closed endpoint.
        try:
            raw = encode(dict(schema_version=1, endpoint=operator_reference.get('endpoint'))).encode()
            ref = reference(raw)
        except (ValueError, TypeError):
            ref = dict(provenance='operator_claim', accepted=False, rejected_reason='invalid_reference')
    else:
        reason = operator_reference.get('rejected_reason')
        allowed = {'invalid_reference', 'absolute_reference_required', 'reference_unavailable'}
        ref = dict(provenance='operator_claim', accepted=False,
                   rejected_reason=reason if reason in allowed else 'invalid_reference')
    if isinstance(operator_reference, dict):
        supplied_hash = operator_reference.get('sha256')
        ref['sha256'] = supplied_hash if isinstance(supplied_hash, str) and re.fullmatch(r'[a-f0-9]{64}', supplied_hash) else None
    result['operator_reference'] = ref
    result['comparison'] = {}
    if ref.get('accepted'):
        for key in FIELDS:
            if target['lookup'] not in ('observed', 'pane_only'): state = 'unknown'
            elif key in target['fields_invalid']: state = 'unknown'
            elif key in target['fields_missing']: state = 'absent_now'
            elif key not in target['fields']: state = 'unknown'
            else: state = 'equal' if ref['endpoint'][key] == target['fields'][key] else 'differs'
            result['comparison'][key] = state
        if result['comparison']['terminal_id'] == 'differs':
            target['causes'].append('terminal_id_differs_from_claimed_reference')
        if kind == 'name' and result['comparison']['pane_id'] == 'differs':
            target['causes'].append('name_resolves_to_other_pane_than_claimed')
    elif ref.get('rejected_reason') != 'not_supplied':
        result['complete'] = False
    result['observation_digest'] = digest(dict(caller=caller, target=target,
                                              reference=ref, comparison=result['comparison']))
    return result
