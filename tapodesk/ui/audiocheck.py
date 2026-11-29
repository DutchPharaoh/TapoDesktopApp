"""In-app audio check: does the player actually decode sound from a stream?

Plays a source through a hidden QMediaPlayer with a QAudioBufferOutput and
counts the decoded audio, so problems can be pinned down on the user's own PC
(real camera stream, real Windows/Qt/FFmpeg build) instead of guessed.
"""
from __future__ import annotations

import array
import time

from PySide6.QtCore import QObject, QTimer, QUrl, Signal, qInstallMessageHandler
from PySide6.QtMultimedia import QAudioBufferOutput, QMediaPlayer, QVideoSink

_captured: list[str] = []
_prev_handler = None


def _handler(mode, ctx, msg):  # noqa: ANN001
    if any(k in msg for k in ("mpegts", "codec", "audio", "Audio", "pcm", "ffmpeg", "FFmpeg")):
        if len(_captured) < 12:
            _captured.append(msg.strip()[:220])
    if _prev_handler is not None:
        _prev_handler(mode, ctx, msg)


class AudioCheck(QObject):
    """Plays ``url`` for ``seconds`` and emits a one-paragraph result."""

    finished = Signal(str)

    def __init__(self, label: str, url: QUrl, seconds: float = 10.0, probe_bytes: int | None = None) -> None:
        super().__init__()
        self.label = label
        self.player = QMediaPlayer(self)
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.abuf = QAudioBufferOutput(self)
        self.player.setAudioBufferOutput(self.abuf)
        if probe_bytes:
            try:
                from PySide6.QtMultimedia import QPlaybackOptions

                o = QPlaybackOptions()
                o.setProbeSize(probe_bytes)
                self.player.setPlaybackOptions(o)
            except Exception:
                pass
        self.frames = 0
        self.video_frames = 0
        self.peak = 0
        self.fmt = ""
        self.errors: list[str] = []
        self.abuf.audioBufferReceived.connect(self._on_audio)
        self.sink.videoFrameChanged.connect(self._on_video)
        self.player.errorOccurred.connect(lambda e, t: self.errors.append(t))
        self.url = url
        self.seconds = seconds
        self._t0 = 0.0

    def start(self) -> None:
        global _prev_handler
        _captured.clear()
        _prev_handler = qInstallMessageHandler(_handler)
        self._t0 = time.monotonic()
        self.player.setSource(self.url)
        self.player.play()
        QTimer.singleShot(int(self.seconds * 1000), self._done)

    def _on_video(self, _f) -> None:  # noqa: ANN001
        self.video_frames += 1

    def _on_audio(self, b) -> None:  # noqa: ANN001
        f = b.format()
        self.frames += b.frameCount()
        self.fmt = f"{f.sampleRate()} Hz, {f.channelCount()} kan."
        if f.bytesPerSample() == 2:
            data = bytes(b.constData())[:8000]
            a = array.array("h", data[: len(data) // 2 * 2])
            if a:
                self.peak = max(self.peak, max(abs(x) for x in a))
        elif f.bytesPerSample() == 4 and f.sampleFormat().name.lower().startswith("float"):
            data = bytes(b.constData())[:8000]
            a = array.array("f", data[: len(data) // 4 * 4])
            if a:
                self.peak = max(self.peak, int(max(abs(x) for x in a) * 32767))

    def _done(self) -> None:
        qInstallMessageHandler(_prev_handler)
        p = self.player
        rate = 48000
        try:
            rate = self.abuf.format().sampleRate() or 48000
        except Exception:
            pass
        secs = self.frames / rate if self.frames else 0.0
        lines = [
            f"{self.label}: video-frames {self.video_frames}, hasAudio={p.hasAudio()}, "
            f"audiosporen {len(p.audioTracks())}, gedecodeerde audio {secs:.1f}s"
            + (f" ({self.fmt}, piek {self.peak})" if self.frames else ""),
        ]
        if self.errors:
            lines.append("  spelerfout: " + "; ".join(self.errors)[:300])
        for m in _captured:
            lines.append("  qt: " + m)
        p.stop()
        self.finished.emit("\n".join(lines))
