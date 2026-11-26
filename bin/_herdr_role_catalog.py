"""Validate declared role names; declarations neither prove identity nor start agents."""
import os
import re
import copy
import math


class CatalogError(ValueError):
    pass


def _name(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', value):
        raise CatalogError('invalid_role_name')
    return value


def _json_value(value, depth=0):
    if depth > 32:
        return False
    if value is None or type(value) in (str, int, bool):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_json_value(item, depth+1) for item in value)
    if type(value) is dict:
        return all(type(key) is str and _json_value(item, depth+1) for key, item in value.items())
    return False


def catalog(entries, global_role, scope, *, reviewer_roles=None):
    if not isinstance(scope, str) or not re.fullmatch(r'[0-9a-f]{64}', scope):
        raise CatalogError('invalid_scope')
    if not isinstance(entries, (tuple, list)):
        raise CatalogError('invalid_spaces')
    if reviewer_roles is not None and not isinstance(reviewer_roles, dict):
        raise CatalogError('invalid_reviewers')
    spaces, used, labels = {}, set(), set()
    for entry in entries:
        if not isinstance(entry, (tuple, list)) or len(entry) < 4:
            raise CatalogError('invalid_space')
        label, root, exec_role, scout = entry[:4]
        slug = entry[4] if len(entry) > 4 else str(label).lower()
        _name(slug)
        if (not isinstance(label, str) or not label or label in labels or slug in spaces or not isinstance(root, str)
                or not os.path.isabs(root) or os.path.normpath(root) != root or os.path.realpath(root) != root):
            raise CatalogError('invalid_space_binding')
        labels.add(label)
        options = entry[5] if len(entry) > 5 else {}
        if not isinstance(options, dict):
            raise CatalogError('invalid_options')
        if not _json_value(options):
            raise CatalogError('invalid_options')
        supervisor = options.get('supervisor')
        if 'supervisor' in options:
            if not isinstance(supervisor, dict) or set(supervisor) != {'name', 'kind'}:
                raise CatalogError('invalid_supervisor')
            if _name(supervisor['name']) != slug+'-sup' or not isinstance(supervisor['kind'], str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', supervisor['kind']):
                raise CatalogError('invalid_supervisor')
            # The declaration is a startup preference, not the live agent kind.
            supervisor = dict(name=supervisor['name'], preferred_kind=supervisor['kind'])
        ref = options.get('global_coordinator')
        if 'global_coordinator' in options and ref != 'coordenador':
            raise CatalogError('invalid_global_reference')
        if supervisor is not None and ref != 'coordenador':
            raise CatalogError('supervisor_parent_missing')
        local_names, declared = [], []
        for item in (exec_role, scout):
            if item is not None:
                if not isinstance(item, (tuple, list)) or len(item) < 2:
                    raise CatalogError('invalid_agent_declaration')
                local_names.append(_name(item[0]))
                if not isinstance(item[1], str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', item[1]):
                    raise CatalogError('invalid_agent_kind')
                declared.append(dict(name=item[0], preferred_kind=item[1]))
            else:
                declared.append(None)
        if supervisor:
            local_names.append(supervisor['name'])
        reviewers = None
        if reviewer_roles is not None and slug in reviewer_roles:
            supplied = reviewer_roles[slug]
            if not isinstance(supplied, dict) or set(supplied) != {'rev-1', 'rev-2'}:
                raise CatalogError('invalid_reviewers')
            reviewers = {}
            for role, item in supplied.items():
                if (not isinstance(item, dict) or set(item) != {'name', 'kind'}
                        or not isinstance(item['kind'], str)
                        or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', item['kind'])):
                    raise CatalogError('invalid_reviewer')
                local_names.append(_name(item['name']))
                reviewers[role] = dict(name=item['name'], preferred_kind=item['kind'])
        if len(set(local_names)) != len(local_names) or used.intersection(local_names):
            raise CatalogError('duplicate_role_name')
        used.update(local_names)
        spaces[slug] = dict(label=label, root=root, executor=declared[0], scout=declared[1],
                            supervisor=supervisor, global_reference=ref, reviewers=reviewers, options=copy.deepcopy(options),
                            controller_candidate=declared[0]['name'] if declared[0] else None)
    if reviewer_roles is not None and set(reviewer_roles) - set(spaces):
        raise CatalogError('reviewer_space_unknown')
    if global_role is not None:
        if (not isinstance(global_role, dict) or set(global_role) not in ({'name', 'hosting_space'}, {'name', 'hosting_space', 'preferred_kind'})
                or global_role['name'] != 'coordenador' or global_role['hosting_space'] not in spaces
                or global_role['name'] in used):
            raise CatalogError('invalid_global_role')
        if 'preferred_kind' in global_role and (not isinstance(global_role['preferred_kind'], str)
                or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', global_role['preferred_kind'])):
            raise CatalogError('invalid_global_kind')
        global_role = dict(global_role)
    return dict(schema='herdr.role-catalog/1', scope=scope, spaces=spaces, observation='unobserved',
                **{'global': global_role, 'effects': []})
