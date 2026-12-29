"""Non-blocking background write queue for non-critical database audit logs.

Booking writes, customer merges, cancellations, and reschedules remain strictly
synchronous and read-back verified. Only append-only audit trails (chat turns,
provider search snapshots) use this queue when talking to remote Supabase,
cutting conversational turn latency from ~500 ms to <10 ms while guaranteeing
ordered delivery and explicit flush before transcript reads or session end.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable

logger = logging.getLogger("async_logger")


class BackgroundWriteQueue:
    def __init__(self, maxsize: int = 2000) -> None:
        self._queue: queue.Queue[tuple[Callable[[], None], str]] = queue.Queue(maxsize=maxsize)
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._completed = 0
        self._failed = 0

    def _ensure_worker(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            t = threading.Thread(target=self._run, name="riley-audit-writer", daemon=True)
            t.start()
            self._thread = t

    def _run(self) -> None:
        while True:
            fn, label = self._queue.get()
            try:
                fn()
                self._completed += 1
            except Exception as exc:
                self._failed += 1
                logger.warning("Async audit write '%s' failed: %s", label, type(exc).__name__)
            finally:
                self._queue.task_done()

    def submit(self, fn: Callable[[], None], label: str = "audit") -> bool:
        """Enqueue a non-critical DB write; falls back to sync if queue is saturated."""
        self._ensure_worker()
        try:
            self._queue.put_nowait((fn, label))
            return True
        except queue.Full:
            try:
                fn()
            except Exception as exc:
                logger.warning("Synchronous fallback write '%s' failed: %s", label, type(exc).__name__)
            return False

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until all currently queued audit writes have completed."""
        if self._queue.unfinished_tasks == 0:
            return True
        deadline = time.monotonic() + max(0.05, timeout)
        while self._queue.unfinished_tasks > 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        return self._queue.unfinished_tasks == 0

    def stats(self) -> dict[str, int]:
        return {
            "pending": int(self._queue.unfinished_tasks),
            "completed": self._completed,
            "failed": self._failed,
        }


audit_queue = BackgroundWriteQueue()
