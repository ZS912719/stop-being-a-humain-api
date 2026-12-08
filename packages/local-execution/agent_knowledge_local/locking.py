"""A workstation-wide process lock, independent of database transactions."""

import hashlib
import os
import tempfile
import threading
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS = {}


@contextmanager
def _thread_store_lock(key):
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
    lock.acquire()
    try:
        yield
    finally:
        lock.release()


@contextmanager
def workstation_lock(location):
    location = str(location)
    if not location.startswith(("postgres://", "postgresql://")):
        location = os.path.normcase(str(Path(location).resolve()))
    key = hashlib.sha256(location.encode()).hexdigest()
    path = Path(tempfile.gettempdir()) / f"agent-knowledge-{key}.lock"
    with _thread_store_lock(key):
        with path.open("a+b") as handle:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                if path.stat().st_size == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)


def serialized(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with workstation_lock(self.store.location):
            return method(self, *args, **kwargs)
    return wrapped


@contextmanager
def scheduler_lock(location):
    """Fail fast on a second scheduler; never hold the service mutation lock."""
    from .errors import Conflict
    key = hashlib.sha256(os.path.normcase(str(Path(location).resolve())).encode()).hexdigest()
    path = Path(tempfile.gettempdir()) / f"agent-knowledge-scheduler-{key}.lock"
    with path.open("a+b") as handle:
        if path.stat().st_size == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise Conflict("Another scheduler is active for this SQLite database") from error
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)
