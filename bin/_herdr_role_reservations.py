"""Cooperative locks for transition plans; never authorizes or sends effects."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import stat
import tempfile

import _herdr_dispatch as core
from _herdr_message_runtime import file_lock
from _herdr_physical_lock import physical_lock, physical_path
from _herdr_role_transition import reduce_trace


@contextmanager
def reserve_plan(plan, *, scope):
    # A pure unscoped plan must never be promoted into a runtime reservation.
    reduce_trace(plan, [], scope=scope)
    directory = Path(tempfile.gettempdir())/'herdr-dispatch-locks'
    directory.mkdir(mode=0o700, exist_ok=True)
    st = directory.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError('unsafe_reservation_directory')
    names, physical = set(), set()
    for step in plan['steps']:
        before = step['before']
        for name in (step['old_name'], step['new_name']):
            key = core._lock_component(before['workspace_id'])+'-'+core._lock_component(name)
            names.add(directory/(key+'.lock'))
        # Pane IDs can be reused across sessions and a server can have route
        # aliases. Conservatively contend across routes in the same lock dir;
        # route, terminal and process are checked separately before effects.
        physical.add(before['pane_id'])
    # Never wait for a lock while holding an incomplete set. Other mesh tools
    # continue to collide through their existing workspace/name lock files.
    with ExitStack() as stack:
        for path in sorted(names): stack.enter_context(file_lock(path))
        for pane in sorted(physical, key=lambda value: str(physical_path(directory, value))):
            stack.enter_context(physical_lock(directory, pane))
        yield dict(authority='none', locks_acquired=True, rename_submitted=False,
                   lock_directory=str(directory))
