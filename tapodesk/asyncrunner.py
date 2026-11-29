"""Run asyncio work on a background thread and deliver results on the Qt thread."""
from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
from collections.abc import Callable, Coroutine
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot

log = logging.getLogger(__name__)


class AsyncRunner(QObject):
    """Owns one asyncio loop in a daemon thread.

    ``submit(coro, on_ok, on_err)`` schedules ``coro`` on that loop; the callbacks
    run later on the Qt GUI thread (via a queued signal).
    """

    _deliver = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name="tapodesk-async", daemon=True)
        self._deliver.connect(self._on_deliver)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def submit(
        self,
        coro: Coroutine[Any, Any, Any],
        on_ok: Callable[[Any], None] | None = None,
        on_err: Callable[[BaseException], None] | None = None,
    ) -> concurrent.futures.Future[Any]:
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)

        def done(f: concurrent.futures.Future[Any]) -> None:
            if f.cancelled():
                return
            exc = f.exception()
            if exc is not None:
                log.debug("async task failed", exc_info=exc)
                if on_err is not None:
                    self._deliver.emit(lambda: on_err(exc))
                else:
                    log.warning("unhandled async error: %r", exc)
            elif on_ok is not None:
                result = f.result()
                self._deliver.emit(lambda: on_ok(result))

        fut.add_done_callback(done)
        return fut

    def call_soon(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` on the Qt thread (safe to call from the async thread)."""
        self._deliver.emit(fn)

    @Slot(object)
    def _on_deliver(self, cb: Callable[[], None]) -> None:
        try:
            cb()
        except RuntimeError as exc:  # widget already deleted
            log.debug("callback dropped: %s", exc)
        except Exception:
            log.exception("callback failed")

    def run_sync(self, coro: Coroutine[Any, Any, Any], timeout: float = 10) -> Any:
        """Block the caller until ``coro`` finishes (use sparingly, e.g. on exit)."""
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def shutdown(self) -> None:
        if self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=3)
