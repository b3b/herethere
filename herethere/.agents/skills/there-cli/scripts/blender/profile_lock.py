"""Serialize profile creation and cache publication across Linux processes."""

import errno
import fcntl
import os
import stat
import time
from contextlib import contextmanager


def write_denied(error):
    return isinstance(error, PermissionError) or error.errno == errno.EROFS


def private_directory(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise PermissionError(f"Blender runtime directory is not private: {path}")


def open_private(path, mode, *, errors=None):
    def opener(name, flags):
        # Check the opened inode before truncating a file for a new launch.
        fd = os.open(name, (flags & ~os.O_TRUNC) | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
            ):
                raise PermissionError(f"Unsafe Blender runtime file: {name}")  # noqa: TRY301
            if flags & os.O_TRUNC:
                os.ftruncate(fd, 0)
        except BaseException:
            os.close(fd)
            raise
        return fd

    return open(path, mode, encoding="utf-8", errors=errors, opener=opener)


@contextmanager
def locked(path, timeout):
    with open_private(path, "a") as handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for {path}") from None
                time.sleep(0.1)
        yield
