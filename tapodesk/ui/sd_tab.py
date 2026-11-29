"""SD-card playback: calendar, clip list, timeline, play and save."""
from __future__ import annotations

import asyncio
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ontapo import Clip
from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor, QFont, QTextCharFormat
from PySide6.QtWidgets import (
    QCalendarWidget,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from .. import storage
from ..cloud import CameraInfo, Thing, friendly_error
from ..context import AppContext
from . import theme
from .fmt import sd_summary
from .player import VideoPlayer, fmt_secs
from .timeline import DayTimeline, Segment


def _clip_label(c: Clip) -> str:
    kind = "Beweging" if c.video_type == 2 else "Doorlopend"
    return f"{c.start:%H:%M:%S} – {c.end:%H:%M:%S}   ·   {kind}   ·   {fmt_secs(c.duration_seconds)}"


class SdTab(QWidget):
    def __init__(self, ctx: AppContext, thing: Thing, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.thing = thing
        self.tz = timezone.utc
        self.clips: list[Clip] = []
        self._loaded_months: set[tuple[int, int]] = set()
        self._day: QDate | None = None
        self._export_task = None
        self._current: tuple[int, int] | None = None  # (start, end) unix secs

        self.sd_label = QLabel("SD-kaart: onbekend")
        self.sd_label.setProperty("muted", True)
        self.sd_label.setWordWrap(True)

        self.calendar = QCalendarWidget()
        self.calendar.setGridVisible(False)
        self.calendar.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        self.calendar.setMaximumDate(QDate.currentDate())
        self.calendar.setFirstDayOfWeek(Qt.DayOfWeek.Monday)
        self.calendar.selectionChanged.connect(self._on_day)
        self.calendar.currentPageChanged.connect(lambda y, m: self._load_month(y, m))

        self.clip_list = QListWidget()
        self.clip_list.itemActivated.connect(self._on_clip)
        self.clip_list.itemClicked.connect(self._on_clip)
        self.list_status = QLabel("")
        self.list_status.setProperty("muted", True)
        self.list_status.setWordWrap(True)

        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(self.sd_label)
        ll.addWidget(self.calendar)
        ll.addWidget(self.list_status)
        ll.addWidget(self.clip_list, 1)
        left.setMinimumWidth(300)

        self.timeline = DayTimeline()
        self.timeline.timeClicked.connect(self._on_time)
        legend = QLabel(
            f"<span style='color:{theme.ACCENT}'>■</span> doorlopend &nbsp;&nbsp;"
            f"<span style='color:{theme.MOTION}'>■</span> beweging"
        )
        legend.setProperty("muted", True)

        self.player = VideoPlayer()
        self.player.failed.connect(self._on_failed)
        self.player.ended.connect(lambda: self.player.status.setText("Einde van de opname"))
        self.player.show_message("Kies een dag en een opname, of klik op de tijdlijn.")
        from PySide6.QtCore import QTimer

        self._progress = QTimer(self)
        self._progress.setInterval(400)
        self._progress.timeout.connect(self._show_progress)
        self._progress.start()

        self.btn_save = QPushButton("💾 Opname opslaan…")
        self.btn_save.setEnabled(False)
        self.btn_save.clicked.connect(self._save)
        self.btn_cancel = QPushButton("Annuleren")
        self.btn_cancel.hide()
        self.btn_cancel.clicked.connect(self._cancel_export)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.hide()
        self.export_status = QLabel("")
        self.export_status.setProperty("muted", True)

        actions = QHBoxLayout()
        actions.addWidget(legend)
        actions.addStretch(1)
        actions.addWidget(self.export_status)
        actions.addWidget(self.progress)
        actions.addWidget(self.btn_cancel)
        actions.addWidget(self.btn_save)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.player, 1)
        rl.addWidget(self.timeline)
        rl.addLayout(actions)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([320, 900])
        lay = QVBoxLayout(self)
        lay.addWidget(split)

    # -- setup ---------------------------------------------------------------

    def set_info(self, info: CameraInfo) -> None:
        self.tz = timezone(timedelta(minutes=info.timezone_offset_minutes))
        sd = info.sd_card
        if not sd.present:
            self.sd_label.setText("Geen SD-kaart gevonden in deze camera.")
        else:
            self.sd_label.setText(f"SD-kaart: {sd_summary(sd)}")
        today = datetime.now(self.tz).date()
        self.calendar.setMaximumDate(QDate(today.year, today.month, today.day))

    def activate(self) -> None:
        """Called when the tab becomes visible the first time."""
        if not self._loaded_months:
            d = self.calendar.selectedDate()
            self._load_month(d.year(), d.month())
            self._on_day()

    def deactivate(self) -> None:
        self.player.stop()

    # -- calendar ------------------------------------------------------------

    def _load_month(self, year: int, month: int) -> None:
        cloud = self.ctx.cloud
        if cloud is None or (year, month) in self._loaded_months:
            return
        self._loaded_months.add((year, month))
        first = QDate(year, month, 1)
        last = first.addMonths(1).addDays(-1)
        fmt = "yyyyMMdd"

        def ok(dates: list[str]) -> None:
            f = QTextCharFormat()
            f.setFontWeight(QFont.Weight.Bold)
            f.setForeground(QColor(theme.ACCENT))
            for d in dates:
                qd = QDate.fromString(d, fmt)
                if qd.isValid():
                    self.calendar.setDateTextFormat(qd, f)

        def err(e: BaseException) -> None:
            self._loaded_months.discard((year, month))
            self.list_status.setText(friendly_error(e))

        self.ctx.run(
            cloud.recording_dates(self.thing.device_id, first.toString(fmt), last.toString(fmt)),
            ok,
            err,
        )

    def _on_day(self) -> None:
        cloud = self.ctx.cloud
        if cloud is None:
            return
        day = self.calendar.selectedDate()
        self._day = day
        self.clip_list.clear()
        self.timeline.set_segments([])
        self.list_status.setText("Opnames zoeken…")
        key = day.toString("yyyyMMdd")

        def ok(clips: list[Clip]) -> None:
            if self._day != day:
                return
            self.clips = clips
            if not clips:
                self.list_status.setText("Geen opnames op deze dag.")
                return
            total = sum(c.duration_seconds for c in clips)
            self.list_status.setText(f"{len(clips)} opnames · {fmt_secs(total)} in totaal")
            for c in clips:
                item = QListWidgetItem(_clip_label(c))
                item.setData(Qt.ItemDataRole.UserRole, c)
                if c.video_type == 2:
                    item.setForeground(QColor(theme.MOTION))
                self.clip_list.addItem(item)
            midnight = clips[0].start.replace(hour=0, minute=0, second=0, microsecond=0)
            self.timeline.set_segments(
                [
                    Segment(
                        int((c.start - midnight).total_seconds()),
                        int((c.end - midnight).total_seconds()),
                        c.video_type == 2,
                    )
                    for c in clips
                ]
            )

        def err(e: BaseException) -> None:
            if self._day == day:
                self.list_status.setText(friendly_error(e))

        self.ctx.run(cloud.clips_of_day(self.thing.device_id, key), ok, err)

    # -- playback --------------------------------------------------------------

    def _play(self, start: datetime, end: datetime) -> None:
        s, e = int(start.timestamp()), int(end.timestamp())
        if e <= s:
            return
        self._current = (s, e)
        self.btn_save.setEnabled(True)
        midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
        self.timeline.set_cursor(int((start - midnight).total_seconds()))
        if self.ctx.cloud is not None:
            self.ctx.cloud.stage.pop(self.thing.device_id, None)
        url = self.ctx.bridge.playback_url(self.thing.device_id, s, e)
        self.player.play_stream(url, label_start=start)

    def _show_progress(self) -> None:
        cloud = self.ctx.cloud
        if cloud is None or self.player.is_showing_video():
            return
        stage = cloud.stage.get(self.thing.device_id, "")
        if stage:
            self.player.set_progress(stage)

    def _on_clip(self, item: QListWidgetItem) -> None:
        c: Clip = item.data(Qt.ItemDataRole.UserRole)
        self._play(c.start, c.end)

    def _on_time(self, secs: int) -> None:
        if not self.clips:
            return
        midnight = self.clips[0].start.replace(hour=0, minute=0, second=0, microsecond=0)
        t = midnight + timedelta(seconds=secs)
        for i, c in enumerate(self.clips):
            if c.start <= t < c.end:
                self.clip_list.setCurrentRow(i)
                self._play(t, c.end)
                return
        # Not inside a clip: jump to the next one.
        for i, c in enumerate(self.clips):
            if c.start > t:
                self.clip_list.setCurrentRow(i)
                self._play(c.start, c.end)
                return
        self.player.status.setText("Geen opname na dit tijdstip")

    def _on_failed(self, text: str) -> None:
        exc = self.ctx.bridge.last_error.get(self.thing.device_id)
        msg = friendly_error(exc) if exc else (text or "Onbekende fout")
        self.player.show_message("Afspelen mislukt.\n\n" + msg)

    # -- export ------------------------------------------------------------------

    def _save(self) -> None:
        cloud = self.ctx.cloud
        if cloud is None or self._current is None:
            return
        s, e = self._current
        start = datetime.fromtimestamp(s, self.tz)
        folder = storage.default_export_dir() / self.thing.name
        folder.mkdir(parents=True, exist_ok=True)
        has_ffmpeg = shutil.which("ffmpeg") is not None
        ext = "mp4" if has_ffmpeg else "ts"
        name = f"{self.thing.name}_{start:%Y-%m-%d_%H-%M-%S}.{ext}"
        filters = "MP4-video (*.mp4);;MPEG-TS (*.ts)" if has_ffmpeg else "MPEG-TS-video (*.ts)"
        path, _ = QFileDialog.getSaveFileName(self, "Opname opslaan", str(folder / name), filters)
        if not path:
            return
        # The camera serves one playback at a time: stop the player first.
        self.player.stop()
        self.ctx.run(self.ctx.bridge.stop_device(self.thing.device_id))
        self.progress.setValue(0)
        self.progress.show()
        self.btn_cancel.show()
        self.btn_save.setEnabled(False)
        self.export_status.setText("Downloaden…")
        span = max(e - s, 1)

        def progress(done_secs: float, nbytes: int) -> None:
            self.progress.setValue(min(int(done_secs / span * 100), 100))
            self.export_status.setText(f"{fmt_secs(done_secs)} / {fmt_secs(span)} · {nbytes / 1e6:.1f} MB")

        async def job() -> Path:
            out = Path(path)
            ts_path = out if out.suffix.lower() == ".ts" else out.with_suffix(".download.ts")
            from ontapo.stream import PTSTracker

            pts = PTSTracker()
            n = 0
            with open(ts_path, "wb") as f:
                async for chunk in cloud.playback_chunks(self.thing.device_id, s, e):
                    f.write(chunk)
                    n += len(chunk)
                    pts.update(chunk)
                    secs, nb = pts.seconds(), n
                    self.ctx.runner.call_soon(lambda secs=secs, nb=nb: progress(secs, nb))
            if ts_path != out:
                ff = shutil.which("ffmpeg")
                assert ff
                proc = await asyncio.create_subprocess_exec(
                    ff, "-v", "error", "-y", "-i", str(ts_path), "-c", "copy",
                    "-bsf:a", "aac_adtstoasc", str(out),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                )
                _, errout = await proc.communicate()
                if proc.returncode != 0:
                    # Audio may not be AAC: retry copying video only + re-encode audio.
                    proc = await asyncio.create_subprocess_exec(
                        ff, "-v", "error", "-y", "-i", str(ts_path), "-c:v", "copy",
                        "-c:a", "aac", str(out),
                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                    )
                    _, errout = await proc.communicate()
                if proc.returncode == 0:
                    ts_path.unlink(missing_ok=True)
                else:
                    ts_path.replace(out.with_suffix(".ts"))
                    return out.with_suffix(".ts")
            return out

        def done(p: Path) -> None:
            self._export_finished()
            self.export_status.setText(f"Opgeslagen: {p.name}")

        def failed(exc: BaseException) -> None:
            self._export_finished()
            if isinstance(exc, asyncio.CancelledError):
                self.export_status.setText("Geannuleerd")
            else:
                self.export_status.setText(friendly_error(exc))

        self._export_task = self.ctx.run(job(), done, failed)

    def _cancel_export(self) -> None:
        if self._export_task is not None:
            self._export_task.cancel()
            self._export_finished()
            self.export_status.setText("Geannuleerd")

    def _export_finished(self) -> None:
        self._export_task = None
        self.progress.hide()
        self.btn_cancel.hide()
        self.btn_save.setEnabled(self._current is not None)
