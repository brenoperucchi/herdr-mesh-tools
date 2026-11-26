"""Observe a registered executor; does not establish human delegation or permit effects."""
import os
import re

from _herdr_message_ledger import MessageError, endpoint, same_endpoint


class OperatorRefused(ValueError):
    pass


def observe_operator(runtime, catalog, slug):
    if (not isinstance(runtime.scope, str) or not re.fullmatch(r'[0-9a-f]{64}', runtime.scope)
            or not isinstance(catalog, dict) or catalog.get('scope') != runtime.scope
            or catalog.get('observation') != 'unobserved'):
        raise OperatorRefused('scope_or_catalog_unproven')
    try:
        entry = catalog['spaces'][slug]
        executor = entry['executor']
        name, root = executor['name'], entry['root']
        if (not isinstance(name, str) or not name or not isinstance(root, str)
                or not os.path.isabs(root) or os.path.realpath(root) != root):
            raise OperatorRefused('operator_registration_invalid')
        first = endpoint(runtime.caller())
        if first['name'] != name or os.path.realpath(first['cwd']) != root:
            raise OperatorRefused('operator_not_registered_executor')
        observed = runtime.get(first['pane_id'])
        final = runtime.caller()
        if not same_endpoint(first, observed) or not same_endpoint(first, final):
            raise OperatorRefused('operator_changed')
    except OperatorRefused:
        raise
    except (KeyError, TypeError, ValueError, OSError, MessageError) as exc:
        raise OperatorRefused('operator_unproven') from exc
    return dict(operator=first, scope=runtime.scope, delegation='unproven', effects=[])
