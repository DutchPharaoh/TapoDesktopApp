"""A tiny HTTP server on 127.0.0.1 that turns relay streams into URLs.

Qt's media player (FFmpeg backend) can play an ``http://`` MPEG-TS stream, but
not a Python async iterator. So the player opens
``http://127.0.0.1:<port>/<secret>/live/<device>`` and this server pipes the
cloud relay chunks into that response. The random secret in the path keeps
other programs on the PC from using it.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from collections.abc import AsyncIterator, Callable
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger(__name__)

ChunkSource = Callable[..., AsyncIterator[bytes]]


class MediaBridge:
    def __init__(
        self,
        live_source: ChunkSource,
        playback_source: ChunkSource,
        on_error: Callable[[str, BaseException], None] | None = None,
    ) -> None:
        self._live = live_source
        self._playback = playback_source
        self._on_error = on_error
        self.secret = secrets.token_urlsafe(18)
        self.port = 0
        self._server: asyncio.base_events.Server | None = None
        # One active SD playback per camera (the camera only serves one).
        self._playback_tasks: dict[str, asyncio.Task[None]] = {}
        self._live_tasks: dict[str, set[asyncio.Task[None]]] = {}
        self.last_error: dict[str, BaseException] = {}
        self.bytes_sent: dict[str, int] = {}

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        for t in list(self._playback_tasks.values()):
            t.cancel()
        for ts in self._live_tasks.values():
            for t in ts:
                t.cancel()
        if self._server:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()

    def _base(self) -> str:
        return f"http://127.0.0.1:{self.port}/{self.secret}"

    def live_url(self, device_id: str, resolution: str = "HD") -> str:
        return f"{self._base()}/live/{device_id}?res={resolution}&n={secrets.token_hex(3)}"

    def playback_url(self, device_id: str, start: int, end: int) -> str:
        return f"{self._base()}/play/{device_id}?start={start}&end={end}&n={secrets.token_hex(3)}"

    async def stop_device(self, device_id: str) -> None:
        """Close any open streams for one camera (e.g. when switching cameras)."""
        tasks = list(self._live_tasks.get(device_id, ()))
        if device_id in self._playback_tasks:
            tasks.append(self._playback_tasks[device_id])
        for t in tasks:
            t.cancel()

    @staticmethod
    async def _respond(writer: asyncio.StreamWriter, status: str, body: bytes = b"") -> None:
        writer.write(
            f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n".encode()
            + body
        )
        with contextlib.suppress(Exception):
            await writer.drain()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        device_id = ""
        try:
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
                return
            request_line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = request_line.split(" ")
            if len(parts) < 2:
                await self._respond(writer, "400 Bad Request")
                return
            method, target = parts[0].upper(), parts[1]
            url = urlsplit(target)
            segs = [s for s in url.path.split("/") if s]
            if len(segs) != 3 or not secrets.compare_digest(segs[0], self.secret):
                await self._respond(writer, "404 Not Found")
                return
            kind, device_id = segs[1], segs[2]
            q = {k: v[0] for k, v in parse_qs(url.query).items()}

            if kind == "live":
                source = self._live(device_id, q.get("res", "HD"))
            elif kind == "play":
                try:
                    start, end = int(q["start"]), int(q["end"])
                except (KeyError, ValueError):
                    await self._respond(writer, "400 Bad Request")
                    return
                source = self._playback(device_id, start, end)
            else:
                await self._respond(writer, "404 Not Found")
                return

            if method == "HEAD":
                await self._respond(writer, "200 OK")
                return

            me = asyncio.current_task()
            assert me is not None
            if kind == "play":
                prev = self._playback_tasks.get(device_id)
                if prev is not None and prev is not me and not prev.done():
                    prev.cancel()
                    with contextlib.suppress(BaseException):
                        await asyncio.wait_for(asyncio.shield(prev), timeout=5)
                self._playback_tasks[device_id] = me
            else:
                self._live_tasks.setdefault(device_id, set()).add(me)

            await self._pipe(writer, source, device_id)
        except asyncio.CancelledError:
            pass
        finally:
            me = asyncio.current_task()
            if self._playback_tasks.get(device_id) is me:
                self._playback_tasks.pop(device_id, None)
            if device_id in self._live_tasks:
                self._live_tasks[device_id].discard(me)  # type: ignore[arg-type]
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _pipe(
        self, writer: asyncio.StreamWriter, source: AsyncIterator[bytes], device_id: str
    ) -> None:
        self.last_error.pop(device_id, None)
        self.bytes_sent[device_id] = 0
        started = False
        try:
            async for chunk in source:
                if not started:
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n"
                        b"Cache-Control: no-cache\r\nConnection: close\r\n\r\n"
                    )
                    started = True
                writer.write(chunk)
                self.bytes_sent[device_id] += len(chunk)
                await writer.drain()
            if not started:
                await self._respond(writer, "204 No Content")
        except (ConnectionError, BrokenPipeError):
            pass  # the player went away; normal when switching/stopping
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.info("stream for %s failed: %r", device_id, exc)
            self.last_error[device_id] = exc
            if self._on_error:
                self._on_error(device_id, exc)
            if not started:
                await self._respond(writer, "502 Bad Gateway", str(exc).encode()[:300])
        finally:
            aclose = getattr(source, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(BaseException):
                    await aclose()
