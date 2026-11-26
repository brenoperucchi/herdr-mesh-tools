"""Nonblocking cooperative pane lock; not an identity or authorization proof."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import stat

from _herdr_message_ledger import MessageError


def physical_path(directory, pane):
    if not isinstance(pane, str) or not pane:
        raise MessageError('identity_unproven: pane missing')
    raw = json.dumps(['pane', pane], separators=(',', ':')).encode()
    return directory/('physical-'+hashlib.sha256(raw).hexdigest()+'.lock')


@contextmanager
def physical_lock(directory, pane):
    try:
        fd = os.open(physical_path(directory, pane), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise MessageError('reservation_unavailable') from exc
    try:
        try: st = os.fstat(fd)
        except OSError as exc: raise MessageError('reservation_unavailable') from exc
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1 or st.st_mode & 0o077:
            raise MessageError('unsafe_lock_file')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise MessageError('reservation_busy') from exc
        except OSError as exc:
            raise MessageError('reservation_unavailable') from exc
        yield
    finally:
        os.close(fd)
