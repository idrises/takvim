from __future__ import annotations

import threading
from contextlib import contextmanager

_GOOGLE_SYNC_EXECUTION_LOCK = threading.RLock()


@contextmanager
def google_sync_execution_lock(timeout_seconds: float | None = None):
    if timeout_seconds is None:
        acquired = _GOOGLE_SYNC_EXECUTION_LOCK.acquire()
    else:
        acquired = _GOOGLE_SYNC_EXECUTION_LOCK.acquire(timeout=timeout_seconds)
    try:
        yield acquired
    finally:
        if acquired:
            _GOOGLE_SYNC_EXECUTION_LOCK.release()
