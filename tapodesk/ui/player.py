"""Video player widget: live streams, SD playback and local files."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import storage


def fmt_secs(s: float) -> str:
    s = max(int(s), 0)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


class _VideoSurface(QVideoWidget):
    doubleClicked = Signal()

    def mouseDoubleClickEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        self.doubleClicked.emit()

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        # never let QVideoWidget go into its own (broken on Windows) full screen mode
        if e.key() == Qt.Key.Key_Escape:
            e.ignore()
            return
        super().keyPressEvent(e)


class VideoPlayer(QWidget):
    """QMediaPlayer + controls. ``live=True`` hides the seek bar."""

    failed = Signal(str)
    ended = Signal()
    started = Signal()

    STREAM_PROBE_BYTES = 128 * 1024

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._live = False
        self._seeking = False
        self._offset_label: datetime | None = None

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        settings = storage.load_settings()
        self.audio.setVolume(float(settings.get("volume", 0.8)))
        self.audio.setMuted(bool(settings.get("muted", False)))
        self.player.setAudioOutput(self.audio)

        self.video = _VideoSurface()
        self.video.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.video.setMinimumSize(QSize(320, 180))
        self.video.setStyleSheet("background: black;")
        self.video.doubleClicked.connect(self.toggle_fullscreen)
        self.player.setVideoOutput(self.video)

        self.message = QLabel("Selecteer iets om af te spelen")
        self.message.setObjectName("Message")
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message.setWordWrap(True)
        self.message.setStyleSheet("background: black; border-radius: 8px; padding: 20px;")

        self.stack = QStackedWidget()
        self.stack.addWidget(self.message)
        self.stack.addWidget(self.video)

        # controls
        self.btn_play = QToolButton(text="⏸")
        self.btn_play.setToolTip("Afspelen / pauzeren")
        self.btn_play.clicked.connect(self.toggle_play)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.slider.sliderReleased.connect(self._seek_release)
        self.time_label = QLabel("")
        self.time_label.setProperty("muted", True)
        self.status = QLabel("")
        self.status.setProperty("muted", True)
        self.btn_mute = QToolButton()
        self.btn_mute.setToolTip("Geluid aan/uit (M)")
        self.btn_mute.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_mute.clicked.connect(self.toggle_mute)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(int(self.audio.volume() * 100))
        self.volume.setFixedWidth(90)
        self.volume.setToolTip("Volume")
        self.volume.valueChanged.connect(self._on_volume)
        self._update_mute_button()
        self.btn_snap = QToolButton(text="📸")
        self.btn_snap.setToolTip("Momentopname opslaan")
        self.btn_snap.clicked.connect(self.save_snapshot)
        self.btn_full = QToolButton(text="⛶")
        self.btn_full.setToolTip("Volledig scherm (dubbelklik op het beeld; Esc of dubbelklik om terug te gaan)")
        self.btn_full.clicked.connect(self.toggle_fullscreen)

        bar = QHBoxLayout()
        bar.setContentsMargins(0, 6, 0, 0)
        bar.addWidget(self.btn_play)
        bar.addWidget(self.slider, 1)
        bar.addWidget(self.time_label)
        bar.addWidget(self.status, 1)
        bar.addWidget(self.btn_mute)
        bar.addWidget(self.volume)
        bar.addWidget(self.btn_snap)
        bar.addWidget(self.btn_full)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stack, 1)
        lay.addLayout(bar)

        self.player.positionChanged.connect(self._on_position)
        self.player.durationChanged.connect(self._on_duration)
        self.player.mediaStatusChanged.connect(self._on_status)
        self.player.errorOccurred.connect(self._on_error)
        self.player.playbackStateChanged.connect(self._on_state)
        self._set_live_ui(False)

        self._stall = QTimer(self)
        self._stall.setInterval(1000)
        self._stall.timeout.connect(self._tick)
        self._elapsed = 0

    # -- public API --------------------------------------------------------

    def play_live(self, url: str) -> None:
        self._live = True
        self._set_live_ui(True)
        self._apply_latency(True)
        self._start(QUrl(url), "Verbinden met camera…")

    def play_stream(self, url: str, label_start: datetime | None = None) -> None:
        """SD playback: a non-seekable stream, shows elapsed time from ``label_start``."""
        self._live = True  # not seekable
        self._offset_label = label_start
        self._set_live_ui(True)
        self._apply_latency(False)
        self._start(QUrl(url), "Opname ophalen van SD-kaart…")

    def play_file(self, path: Path) -> None:
        self._live = False
        self._offset_label = None
        self._set_live_ui(False)
        self._apply_latency(False)
        self._start(QUrl.fromLocalFile(str(path)), "Laden…")

    def stop(self) -> None:
        self.exit_fullscreen()
        self._stall.stop()
        self.player.stop()
        self.player.setSource(QUrl())
        self.status.setText("")

    def show_message(self, text: str) -> None:
        self.stop()
        self.message.setText(text)
        self.stack.setCurrentWidget(self.message)

    def is_showing_video(self) -> bool:
        return self.stack.currentWidget() is self.video

    def set_progress(self, text: str) -> None:
        """Update the 'connecting…' text while no picture is shown yet."""
        if not self.is_showing_video() and self._stall.isActive():
            self.message.setText(text)
            self.status.setText(text.split("\n")[0])

    def grab_image(self) -> QImage:
        frame = self.video.videoSink().videoFrame()
        return frame.toImage() if frame.isValid() else QImage()

    # -- actions ------------------------------------------------------------

    def toggle_play(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def toggle_mute(self) -> None:
        self.audio.setMuted(not self.audio.isMuted())
        self._update_mute_button()
        self._save_audio()

    def _update_mute_button(self) -> None:
        self.btn_mute.setText("🔇 Geluid uit" if self.audio.isMuted() else "🔊 Geluid aan")

    def _on_volume(self, v: int) -> None:
        self.audio.setVolume(v / 100)
        if v > 0 and self.audio.isMuted():
            self.audio.setMuted(False)
            self._update_mute_button()
        self._save_audio()

    def _save_audio(self) -> None:
        s = storage.load_settings()
        s["muted"] = self.audio.isMuted()
        s["volume"] = round(self.audio.volume(), 2)
        try:
            storage.save_settings(s)
        except OSError:
            pass

    # -- full screen ------------------------------------------------------------
    # QVideoWidget.setFullScreen() opens a separate, not-quite-fullscreen window
    # on Windows. Instead we make the whole app window full screen and hide
    # everything around the video, then restore it all on Esc / double-click.

    def is_fullscreen(self) -> bool:
        return getattr(self, "_fs_state", None) is not None

    def toggle_fullscreen(self) -> None:
        if self.is_fullscreen():
            self.exit_fullscreen()
        else:
            self.enter_fullscreen()

    def enter_fullscreen(self) -> None:
        if self.is_fullscreen():
            return
        from PySide6.QtGui import QKeySequence, QShortcut

        win = self.window()
        hidden: list[QWidget] = []
        layouts: list[tuple[object, tuple[int, int, int, int], int]] = []
        w: QWidget = self.stack
        while w is not win and w.parentWidget() is not None:
            parent = w.parentWidget()
            for sib in parent.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
                if sib is not w and not sib.isWindow() and sib.isVisible():
                    sib.hide()
                    hidden.append(sib)
            lay = parent.layout()
            if lay is not None:
                m = lay.contentsMargins()
                layouts.append((lay, (m.left(), m.top(), m.right(), m.bottom()), lay.spacing()))
                lay.setContentsMargins(0, 0, 0, 0)
                lay.setSpacing(0)
            w = parent
        was_max = win.isMaximized()
        shortcuts = []
        for key in ("Escape", "F11"):
            sc = QShortcut(QKeySequence(key), win)
            sc.activated.connect(self.exit_fullscreen)
            shortcuts.append(sc)
        self._fs_state = (hidden, layouts, was_max, shortcuts)
        win.showFullScreen()

    def exit_fullscreen(self) -> None:
        state = getattr(self, "_fs_state", None)
        if state is None:
            return
        self._fs_state = None
        hidden, layouts, was_max, shortcuts = state
        for sc in shortcuts:
            sc.setEnabled(False)
            sc.deleteLater()
        for lay, (l, t, r, b), sp in layouts:
            lay.setContentsMargins(l, t, r, b)
            lay.setSpacing(sp)
        for wdg in hidden:
            try:
                wdg.show()
            except RuntimeError:
                pass
        win = self.window()
        if was_max:
            win.showMaximized()
        else:
            win.showNormal()

    def save_snapshot(self) -> None:
        img = self.grab_image()
        if img.isNull():
            self.status.setText("Nog geen beeld om vast te leggen")
            return
        folder = storage.default_export_dir()
        folder.mkdir(parents=True, exist_ok=True)
        name = datetime.now().strftime("snapshot_%Y-%m-%d_%H-%M-%S.png")
        path, _ = QFileDialog.getSaveFileName(
            self, "Momentopname opslaan", str(folder / name), "Afbeeldingen (*.png *.jpg)"
        )
        if path:
            img.save(path)
            self.status.setText(f"Opgeslagen: {Path(path).name}")

    # -- internals ------------------------------------------------------------

    def _apply_latency(self, low: bool) -> None:
        try:
            from PySide6.QtMultimedia import QPlaybackOptions

            opts = QPlaybackOptions()
            if low:
                opts.setPlaybackIntent(QPlaybackOptions.PlaybackIntent.LowLatencyStreaming)
            if self._live:
                # FFmpeg reads 5 MB before showing anything by default; over the cloud
                # relay that is ~30 s for a 2K camera. 128 KB brings it down to ~3 s.
                opts.setProbeSize(self.STREAM_PROBE_BYTES)
            self.player.setPlaybackOptions(opts)
        except Exception:  # older Qt without QPlaybackOptions
            pass

    def _start(self, url: QUrl, status: str) -> None:
        self.player.stop()
        self.message.setText(status)
        self.stack.setCurrentWidget(self.message)
        self.status.setText(status)
        self._elapsed = 0
        self.player.setSource(url)
        self.player.play()
        self._stall.start()

    def _set_live_ui(self, live: bool) -> None:
        self.slider.setVisible(not live)
        self.time_label.setVisible(True)
        self.time_label.setText("")

    def _tick(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._elapsed += 1
            if self._live and self._offset_label is not None:
                t = self._offset_label.timestamp() + self.player.position() / 1000
                self.time_label.setText(datetime.fromtimestamp(t, self._offset_label.tzinfo).strftime("%H:%M:%S"))
            elif self._live:
                self.time_label.setText("● LIVE")

    def _seek_release(self) -> None:
        self._seeking = False
        self.player.setPosition(self.slider.value())

    def _on_position(self, pos: int) -> None:
        if not self._live and not self._seeking:
            self.slider.setValue(pos)
            self.time_label.setText(f"{fmt_secs(pos / 1000)} / {fmt_secs(self.player.duration() / 1000)}")

    def _on_duration(self, dur: int) -> None:
        if not self._live:
            self.slider.setRange(0, max(dur, 0))

    def _on_state(self, state: QMediaPlayer.PlaybackState) -> None:
        self.btn_play.setText("⏸" if state == QMediaPlayer.PlaybackState.PlayingState else "▶")

    def _on_status(self, st: QMediaPlayer.MediaStatus) -> None:
        S = QMediaPlayer.MediaStatus
        if st in (S.BufferedMedia, S.BufferingMedia) and self.stack.currentWidget() is not self.video:
            self.stack.setCurrentWidget(self.video)
            self.status.setText("")
            self.started.emit()
        elif st == S.BufferingMedia:
            self.status.setText("Bufferen…")
        elif st == S.BufferedMedia:
            self.status.setText("")
        elif st == S.EndOfMedia:
            self._stall.stop()
            self.ended.emit()

    def _on_error(self, err: QMediaPlayer.Error, text: str) -> None:
        if err == QMediaPlayer.Error.NoError:
            return
        self._stall.stop()
        self.failed.emit(text)
