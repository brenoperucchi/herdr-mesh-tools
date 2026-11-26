"""Pure candidate for a receipt successor; caller must independently prove all inputs."""
import hashlib
import json
import re
import uuid

from _herdr_message_ledger import MessageError, endpoint, same_endpoint
from _herdr_project_cerebro import Refused, validate_record
from _herdr_role_transition import classify_rename


class CandidateRefused(ValueError):
    pass


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result: raise CandidateRefused('duplicate_receipt_key')
        result[key] = value
    return result


def candidate(raw, before, after, expected_name, *, scope):
    """Compare caller-supplied observations; never claim authority or write a receipt."""
    if not isinstance(scope, str) or not re.fullmatch(r'[0-9a-f]{64}', scope):
        raise CandidateRefused('scope_invalid')
    if not isinstance(raw, bytes) or not raw or len(raw) > 32768:
        raise CandidateRefused('invalid_predecessor')
    try:
        record = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object)
        validate_record(record)
        if record['phase'] not in ('target_ready', 'queued'):
            raise CandidateRefused('predecessor_phase_unusable')
        if record['phase'] == 'queued':
            try:
                message = uuid.UUID(record['message'])
                if message.version != 4 or str(message) != record['message']:
                    raise ValueError('invalid message id')
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                raise CandidateRefused('predecessor_message_unproven') from exc
        identifier = uuid.UUID(record['id'])
        if identifier.version != 4 or str(identifier) != record['id']:
            raise ValueError('invalid id')
        target, started, process = record['target'], record.get('started'), record['process']
        if not same_endpoint(target, before):
            raise CandidateRefused('predecessor_target_unproven')
        # A past tab move does not replace a pane/process. The rename's
        # own before/after observation still requires a stable tab.
        if 'started' in record:
            if (not isinstance(started, dict) or not same_endpoint(started, before)
                    or not isinstance(started.get('tab_id'), str) or not started['tab_id']):
                raise CandidateRefused('predecessor_target_unproven')
        observed = before['process']
        mapping = {'pid':'pid', 'starttime':'start', 'boot_id':'boot', 'executable':'exe'}
        if (not isinstance(process, dict) or not isinstance(observed, dict)
                or any(process.get(old) != observed.get(new) or observed.get(new) is None
                       for old, new in mapping.items())):
            raise CandidateRefused('predecessor_process_unproven')
        if classify_rename(before, after, expected_name) != 'observed':
            raise CandidateRefused('rename_unproven')
        new_target = endpoint(after)
    except CandidateRefused:
        raise
    except (UnicodeError, ValueError, TypeError, KeyError, AttributeError, MessageError, Refused) as exc:
        raise CandidateRefused('invalid_predecessor') from exc
    return dict(predecessor_id=record['id'], predecessor_phase=record['phase'],
                predecessor_sha256=hashlib.sha256(raw).hexdigest(),
                target=new_target, scope=scope, route_verification='not_observed',
                authority='none_read_only', effects=[])
