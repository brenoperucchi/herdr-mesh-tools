"""Read exact private receipt bytes; this observation never authenticates a receipt."""
import hashlib
import os
from pathlib import Path
import stat


class ReceiptRefused(ValueError):
    pass


def _stamp(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns,
            st.st_uid, st.st_mode, st.st_nlink)


def _open_directory_no_symlinks(directory):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open('/', flags)
    try:
        for component in directory.parts[1:]:
            next_fd = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_receipt(path):
    """Only read a canonical private file; callers must prove route and ownership separately."""
    path = Path(path)
    if not path.is_absolute(): raise ReceiptRefused('unsafe_path')
    try:
        if path.resolve(strict=True) != path:
            raise ReceiptRefused('unsafe_path')
        directory = path.parent
        expected_dir = directory.lstat()
        if (not stat.S_ISDIR(expected_dir.st_mode) or expected_dir.st_uid != os.getuid()
                or expected_dir.st_mode & 0o077):
            raise ReceiptRefused('unsafe_directory')
        directory_fd = _open_directory_no_symlinks(directory)
        try:
            if _stamp(os.fstat(directory_fd)) != _stamp(expected_dir):
                raise ReceiptRefused('directory_changed')
            before = os.stat(path.name, dir_fd=directory_fd, follow_symlinks=False)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                    or before.st_nlink != 1 or before.st_mode & 0o077 or before.st_size > 32768):
                raise ReceiptRefused('unsafe_receipt')
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY,
                         dir_fd=directory_fd)
            with os.fdopen(fd, 'rb') as stream:
                if _stamp(os.fstat(stream.fileno())) != _stamp(before):
                    raise ReceiptRefused('receipt_changed')
                raw = stream.read(32769)
                if (len(raw) > 32768 or len(raw) != before.st_size
                        or _stamp(os.fstat(stream.fileno())) != _stamp(before)):
                    raise ReceiptRefused('receipt_changed')
            if (_stamp(os.stat(path.name, dir_fd=directory_fd, follow_symlinks=False)) != _stamp(before)
                    or _stamp(directory.lstat()) != _stamp(expected_dir)):
                raise ReceiptRefused('receipt_changed')
        finally:
            os.close(directory_fd)
    except ReceiptRefused:
        raise
    except (OSError, ValueError) as exc:
        raise ReceiptRefused('receipt_unavailable') from exc
    return dict(bytes=raw, sha256=hashlib.sha256(raw).hexdigest(),
                authority='none_read_only', effects=[])
