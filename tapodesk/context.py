"""Shared application state handed to every view."""
from __future__ import annotations

import concurrent.futures
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

from .asyncrunner import AsyncRunner
from .cloud import TapoCloud
from .mediabridge import MediaBridge
from .tapocare import TapoCare


class AppContext:
    def __init__(self, runner: AsyncRunner) -> None:
        self.runner = runner
        self.cloud: TapoCloud | None = None
        self.care: TapoCare | None = None
        self.bridge = MediaBridge(self._live, self._playback)
        runner.run_sync(self.bridge.start())

    def set_cloud(self, cloud: TapoCloud | None) -> None:
        self.cloud = cloud
        self.care = TapoCare(cloud) if cloud else None

    def _require(self) -> TapoCloud:
        if self.cloud is None:
            raise RuntimeError("niet ingelogd")
        return self.cloud

    def _live(self, device_id: str, resolution: str) -> AsyncIterator[bytes]:
        return self._require().live_chunks(device_id, resolution)

    def _playback(self, device_id: str, start: int, end: int) -> AsyncIterator[bytes]:
        return self._require().playback_chunks(device_id, start, end)

    def run(
        self,
        coro: Coroutine[Any, Any, Any],
        ok: Callable[[Any], None] | None = None,
        err: Callable[[BaseException], None] | None = None,
    ) -> concurrent.futures.Future[Any]:
        return self.runner.submit(coro, ok, err)
