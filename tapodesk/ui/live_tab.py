"""Live view: video, quality, pan/tilt and presets."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..cloud import CameraInfo, Thing, friendly_error, set_privacy
from ..context import AppContext
from .player import VideoPlayer


class LiveTab(QWidget):
    MAX_RETRIES = 5

    def __init__(self, ctx: AppContext, thing: Thing, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.thing = thing
        self.active = False
        self._retries = 0
        self._user_stopped = False

        self.player = VideoPlayer()
        self.player.failed.connect(self._on_failed)
        self.player.ended.connect(self._on_ended)
        self.player.started.connect(lambda: setattr(self, "_retries", 0))

        self.quality = QComboBox()
        self.quality.addItem("HD", "HD")
        self.quality.addItem("SD (sneller)", "VGA")
        self.quality.currentIndexChanged.connect(lambda _: self.start())
        self.btn_reconnect = QPushButton("↻ Opnieuw verbinden")
        self.btn_reconnect.clicked.connect(self.start)
        self.btn_stop = QPushButton("■ Stop")
        self.btn_stop.clicked.connect(self.stop_by_user)
        self.btn_privacy = QPushButton("🔒 Privacymodus")
        self.btn_privacy.setCheckable(True)
        self.btn_privacy.setToolTip("Lens afdekken: de camera neemt niets op en toont geen beeld")
        self.btn_privacy.setMinimumWidth(200)
        self.btn_privacy.hide()
        self.btn_privacy.clicked.connect(self._toggle_privacy)
        self.privacy_on: bool | None = None

        top = QHBoxLayout()
        top.addWidget(QLabel("Kwaliteit:"))
        top.addWidget(self.quality)
        top.addStretch(1)
        top.addWidget(self.btn_privacy)
        top.addWidget(self.btn_reconnect)
        top.addWidget(self.btn_stop)

        # PTZ panel (hidden until we know the camera can pan/tilt)
        self.ptz = QWidget()
        self.ptz.setObjectName("Panel")
        grid = QGridLayout(self.ptz)
        grid.setContentsMargins(10, 10, 10, 10)
        title = QLabel("Draaien / kantelen")
        title.setProperty("muted", True)
        grid.addWidget(title, 0, 0, 1, 3)
        self.step = QSlider(Qt.Orientation.Horizontal)
        self.step.setRange(5, 120)
        self.step.setValue(30)
        self.step.setToolTip("Stapgrootte")
        for (r, c, txt, dx, dy) in [
            (1, 1, "▲", 0, 1),
            (2, 0, "◀", -1, 0),
            (2, 2, "▶", 1, 0),
            (3, 1, "▼", 0, -1),
        ]:
            b = QToolButton(text=txt)
            b.setFixedSize(42, 42)
            b.setAutoRepeat(True)
            b.setAutoRepeatDelay(400)
            b.setAutoRepeatInterval(600)
            b.clicked.connect(lambda _=False, dx=dx, dy=dy: self._move(dx, dy))
            grid.addWidget(b, r, c, Qt.AlignmentFlag.AlignCenter)
        grid.addWidget(QLabel("Stap"), 4, 0)
        grid.addWidget(self.step, 4, 1, 1, 2)
        self.presets = QComboBox()
        self.presets.setPlaceholderText("Kies standpunt…")
        self.btn_preset = QPushButton("Ga naar standpunt")
        self.btn_preset.clicked.connect(self._goto_preset)
        grid.addWidget(QLabel("Standpunten"), 5, 0, 1, 3)
        grid.addWidget(self.presets, 6, 0, 1, 3)
        grid.addWidget(self.btn_preset, 7, 0, 1, 3)
        self.ptz_status = QLabel("")
        self.ptz_status.setProperty("muted", True)
        self.ptz_status.setWordWrap(True)
        grid.addWidget(self.ptz_status, 8, 0, 1, 3)
        grid.setRowStretch(9, 1)
        self.ptz.setFixedWidth(220)
        self.ptz.hide()

        body = QHBoxLayout()
        body.addWidget(self.player, 1)
        body.addWidget(self.ptz)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addLayout(body, 1)

        self._progress = QTimer(self)
        self._progress.setInterval(400)
        self._progress.timeout.connect(self._show_progress)

        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._reconnect)

    def set_info(self, info: CameraInfo) -> None:
        self.ptz.setVisible(info.has_ptz)
        self.presets.clear()
        for pid, name in info.presets:
            self.presets.addItem(name or f"Standpunt {pid}", pid)
        self.presets.setEnabled(bool(info.presets))
        self.btn_preset.setEnabled(bool(info.presets))
        self.btn_privacy.setVisible(info.privacy is not None)
        self._apply_privacy(info.privacy)

    # -- privacy ------------------------------------------------------------

    def _apply_privacy(self, on: bool | None) -> None:
        self.privacy_on = on
        self.btn_privacy.setChecked(bool(on))
        self.btn_privacy.setText("🔒 Privacymodus: aan" if on else "🔓 Privacymodus: uit")
        if on:
            self.stop()
            self.player.show_message(
                "Privacymodus staat aan.\n\nDe lens is afgedekt, dus er is geen beeld. "
                "Zet de privacymodus uit met de knop rechtsboven."
            )
        elif on is False and not self.active and not self._user_stopped:
            self.start()

    def _toggle_privacy(self) -> None:
        cloud = self.ctx.cloud
        if cloud is None or self.privacy_on is None:
            return
        want = not self.privacy_on
        self.btn_privacy.setEnabled(False)
        self.btn_privacy.setChecked(bool(self.privacy_on))
        self.btn_privacy.setText("Privacymodus omzetten…")

        def ok(state: bool) -> None:
            self.btn_privacy.setEnabled(True)
            self._apply_privacy(state)

        def err(e: BaseException) -> None:
            self.btn_privacy.setEnabled(True)
            self._apply_privacy(self.privacy_on)
            self.player.status.setText("")
            from PySide6.QtWidgets import QMessageBox

            QMessageBox.warning(self, "Privacymodus", friendly_error(e))

        self.ctx.run(set_privacy(cloud, self.thing.device_id, want), ok, err)

    # -- streaming ----------------------------------------------------------

    def _show_progress(self) -> None:
        if not self.active or self.player.is_showing_video():
            return
        cloud = self.ctx.cloud
        stage = cloud.stage.get(self.thing.device_id, "") if cloud else ""
        if stage:
            self.player.set_progress(stage)

    def start(self) -> None:
        if self.privacy_on:
            return
        if self.ctx.cloud is not None:
            self.ctx.cloud.stage.pop(self.thing.device_id, None)
        self._progress.start()
        self.active = True
        self._user_stopped = False
        self._retry_timer.stop()
        url = self.ctx.bridge.live_url(self.thing.device_id, self.quality.currentData())
        self.player.play_live(url)

    def stop(self) -> None:
        self._progress.stop()
        self.active = False
        self._retry_timer.stop()
        self.player.stop()

    def stop_by_user(self) -> None:
        self._user_stopped = True
        self.stop()
        self.player.show_message("Live beeld gestopt. Klik op ‘Opnieuw verbinden’ om verder te kijken.")

    def _reason(self, fallback: str) -> str:
        exc = self.ctx.bridge.last_error.get(self.thing.device_id)
        return friendly_error(exc) if exc else fallback

    def _on_failed(self, text: str) -> None:
        if not self.active:
            return
        exc = self.ctx.bridge.last_error.get(self.thing.device_id)
        if exc is not None or self._retries >= self.MAX_RETRIES:
            self.active = False
            self.player.show_message(
                "Live beeld niet beschikbaar.\n\n" + self._reason(text or "Onbekende fout")
            )
            return
        self._schedule_retry()

    def _on_ended(self) -> None:
        # The relay closed the stream (they time out after a while): reconnect.
        if self.active and not self._user_stopped:
            self._schedule_retry()

    def _schedule_retry(self) -> None:
        self._retries += 1
        if self._retries > self.MAX_RETRIES:
            self.active = False
            self.player.show_message("De verbinding valt steeds weg.\n\n" + self._reason(""))
            return
        self.player.status.setText(f"Opnieuw verbinden ({self._retries})…")
        self._retry_timer.start(min(1000 * self._retries, 5000))

    def _reconnect(self) -> None:
        if self.active:
            url = self.ctx.bridge.live_url(self.thing.device_id, self.quality.currentData())
            self.player.play_live(url)

    # -- PTZ ---------------------------------------------------------------

    def _move(self, dx: int, dy: int) -> None:
        cloud = self.ctx.cloud
        if cloud is None:
            return
        s = self.step.value()
        self.ptz_status.setText("Bewegen…")
        self.ctx.run(
            cloud.move(self.thing.device_id, dx * s, dy * s),
            lambda _: self.ptz_status.setText(""),
            lambda e: self.ptz_status.setText(friendly_error(e)),
        )

    def _goto_preset(self) -> None:
        cloud = self.ctx.cloud
        pid = self.presets.currentData()
        if cloud is None or pid is None:
            return
        self.ptz_status.setText("Naar standpunt…")
        self.ctx.run(
            cloud.goto_preset(self.thing.device_id, str(pid)),
            lambda _: self.ptz_status.setText(""),
            lambda e: self.ptz_status.setText(friendly_error(e)),
        )
