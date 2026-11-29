"""Tapo Care cloud clips, laid out like the SD-card tab.

Calendar (days with clips highlighted) → list of that day's clips, newest first,
each labelled like the Tapo app (Persoon, Huisdier, …) → 24 h timeline → player.

The event label comes from the clip itself when Tapo Care says what it was, and
otherwise from the camera's own detection list at the same moment.
"""
from __future__ import annotations

import asyncio
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from PySide6.QtCore import QDate, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPixmap, QTextCharFormat
from PySide6.QtWidgets import (
    QCalendarWidget,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from .. import storage
from ..cloud import EVENT_PRIORITY, CameraInfo, Detection, Thing, event_label, friendly_error
from ..context import AppContext
from ..tapocare import CareEvent, TapoCareUnavailable, care_event_codes
from . import theme
from .fmt import long_dt
from .player import VideoPlayer, fmt_secs
from .sd_tab import event_color
from .timeline import DayTimeline, Segment

HISTORY_DAYS = 30  # Tapo Care keeps clips 7 or 30 days, depending on the plan


def _rank(code: int) -> int:
    return EVENT_PRIORITY.index(code) if code in EVENT_PRIORITY else len(EVENT_PRIORITY)


class CloudTab(QWidget):
    def __init__(self, ctx: AppContext, thing: Thing, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.thing = thing
        self.tz = timezone(timedelta(hours=1))
        self.events: list[CareEvent] = []  # everything fetched, newest first
        self.codes: dict[str, int] = {}  # event uuid -> event code
        self.day_events: list[CareEvent] = []  # selected day, oldest first
        self._loaded = False
        self._generation = 0
        self._current: CareEvent | None = None
        self._current_file: Path | None = None
        self._thumb_sem: asyncio.Semaphore | None = None
        self._thumbs: dict[str, Path] = {}

        self.status_label = QLabel("Tapo Care-cloudvideo's")
        self.status_label.setProperty("muted", True)
        self.status_label.setWordWrap(True)

        self.calendar = QCalendarWidget()
        self.calendar.setGridVisible(False)
        self.calendar.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        self.calendar.setFirstDayOfWeek(Qt.DayOfWeek.Monday)
        self.calendar.setMaximumDate(QDate.currentDate())
        self.calendar.setMinimumDate(QDate.currentDate().addDays(-HISTORY_DAYS))
        self.calendar.selectionChanged.connect(self._show_day)

        self.btn_refresh = QPushButton("↻ Vernieuwen")
        self.btn_refresh.clicked.connect(self.reload)
        top = QHBoxLayout()
        top.addWidget(self.status_label, 1)
        top.addWidget(self.btn_refresh)

        self.list_status = QLabel("")
        self.list_status.setProperty("muted", True)
        self.list_status.setWordWrap(True)
        self.list = QListWidget()
        self.list.setIconSize(QSize(96, 54))
        self.list.itemClicked.connect(self._on_item)
        self.list.itemActivated.connect(self._on_item)

        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addLayout(top)
        ll.addWidget(self.calendar)
        ll.addWidget(self.list_status)
        ll.addWidget(self.list, 1)
        left.setMinimumWidth(330)

        self.player = VideoPlayer()
        self.player.failed.connect(lambda t: self.player.show_message("Afspelen mislukt.\n\n" + t))
        self.player.show_message("Kies een dag en een cloudclip, of klik op de tijdlijn.")
        self.timeline = DayTimeline()
        self.timeline.timeClicked.connect(self._on_time)
        legend = QLabel(
            "&nbsp;&nbsp;".join(
                f"<span style='color:{col}'>■</span> {name}"
                for col, name in (
                    (theme.MOTION, "beweging"), (theme.PERSON, "persoon"), (theme.PET, "huisdier"),
                    (theme.VEHICLE, "voertuig"), (theme.ZONE, "lijn/gebied"),
                )
            )
        )
        legend.setProperty("muted", True)
        self.info = QLabel("")
        self.info.setStyleSheet("font-weight: 600;")
        self.btn_save = QPushButton("💾 Clip opslaan…")
        self.btn_save.setEnabled(False)
        self.btn_save.clicked.connect(self._save)
        bottom = QHBoxLayout()
        bottom.addWidget(legend)
        bottom.addStretch(1)
        bottom.addWidget(self.btn_save)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.info)
        rl.addWidget(self.player, 1)
        rl.addWidget(self.timeline)
        rl.addLayout(bottom)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([340, 880])
        lay = QVBoxLayout(self)
        lay.addWidget(split)

    # -- lifecycle ---------------------------------------------------------------

    def set_info(self, info: CameraInfo) -> None:
        self.tz = timezone(timedelta(minutes=info.timezone_offset_minutes))

    def activate(self) -> None:
        if not self._loaded:
            self.reload()

    def deactivate(self) -> None:
        self.player.stop()

    def _cache(self) -> Path:
        return storage.cache_dir() / "care" / self.thing.device_id

    # -- loading -----------------------------------------------------------------

    def reload(self) -> None:
        care = self.ctx.care
        cloud = self.ctx.cloud
        if care is None or cloud is None:
            return
        self._loaded = True
        self._generation += 1
        gen = self._generation
        now = datetime.now()
        start = (now - timedelta(days=HISTORY_DAYS)).replace(hour=0, minute=0, second=0, microsecond=0)
        end = now + timedelta(minutes=5)
        self.status_label.setText("Cloudclips ophalen…")
        self.btn_refresh.setEnabled(False)
        tz = self.tz
        device_id = self.thing.device_id

        async def fetch_all() -> tuple[list[CareEvent], dict[str, int]]:
            events: list[CareEvent] = []
            page = 0
            while True:
                res = await care.list_events(device_id, start, end, page=page, page_size=100)
                events.extend(res.events)
                if not res.events or len(events) >= res.total or page >= 40:
                    break
                page += 1
            codes: dict[str, int] = {}
            missing: list[CareEvent] = []
            for ev in events:
                own = care_event_codes(ev.raw)
                if own:
                    codes[ev.uuid] = min(own, key=_rank)
                else:
                    missing.append(ev)
            if missing:
                # Ask the camera what it detected at those moments (needs an SD card).
                ts = [ev.when.replace(tzinfo=tz).timestamp() for ev in missing]
                try:
                    dets = await cloud.detections(device_id, int(min(ts)) - 120, int(max(ts)) + 600)
                except Exception:  # no SD card / not supported: fall back to "Beweging"
                    dets = []
                for ev, t in zip(missing, ts, strict=True):
                    codes[ev.uuid] = _match(dets, t, ev.duration)
            return events, codes

        def ok(res: tuple[list[CareEvent], dict[str, int]]) -> None:
            if gen != self._generation:
                return
            events, codes = res
            self.btn_refresh.setEnabled(True)
            self.events = sorted(events, key=lambda e: e.when, reverse=True)
            self.codes = codes
            self._mark_calendar()
            if not events:
                self.status_label.setText(
                    "Geen cloudclips in de afgelopen 30 dagen. (Tapo Care bewaart clips 7 of 30 dagen, "
                    "afhankelijk van je abonnement.)"
                )
            else:
                self.status_label.setText(f"{len(events)} cloudclips in de afgelopen {HISTORY_DAYS} dagen")
                newest = self.events[0].when.date()
                sel = self.calendar.selectedDate()
                if not any(e.when.date() == date(sel.year(), sel.month(), sel.day()) for e in self.events):
                    self.calendar.setSelectedDate(QDate(newest.year, newest.month, newest.day))
            self._show_day()

        def err(e: BaseException) -> None:
            if gen != self._generation:
                return
            self.btn_refresh.setEnabled(True)
            if isinstance(e, TapoCareUnavailable):
                self.status_label.setText(
                    "Tapo Care niet beschikbaar voor deze camera. Heb je een Tapo Care-abonnement "
                    f"dat aan deze camera gekoppeld is?\n\nDetails: {e}"
                )
            else:
                self.status_label.setText(friendly_error(e))

        self.ctx.run(fetch_all(), ok, err)

    def _mark_calendar(self) -> None:
        self.calendar.setDateTextFormat(QDate(), QTextCharFormat())  # clear all
        f = QTextCharFormat()
        f.setFontWeight(QFont.Weight.Bold)
        f.setForeground(QColor(theme.ACCENT))
        for d in {e.when.date() for e in self.events}:
            self.calendar.setDateTextFormat(QDate(d.year, d.month, d.day), f)

    # -- one day -------------------------------------------------------------------

    def code_of(self, ev: CareEvent) -> int:
        return self.codes.get(ev.uuid, 2)

    def _show_day(self) -> None:
        qd = self.calendar.selectedDate()
        day = date(qd.year(), qd.month(), qd.day())
        self.day_events = sorted((e for e in self.events if e.when.date() == day), key=lambda e: e.when)
        self.list.clear()
        if not self._loaded:
            return
        if not self.day_events:
            self.list_status.setText("Geen cloudclips op deze dag.")
            self.timeline.set_segments([])
            return
        counts: dict[str, int] = {}
        for ev in self.day_events:
            lbl = event_label(self.code_of(ev))
            counts[lbl] = counts.get(lbl, 0) + 1
        summary = ", ".join(f"{n}× {lbl.lower()}" for lbl, n in sorted(counts.items(), key=lambda kv: -kv[1]))
        self.list_status.setText(f"{len(self.day_events)} cloudclips\n{summary}")
        for ev in reversed(self.day_events):  # newest first
            code = self.code_of(ev)
            end = ev.when + timedelta(seconds=ev.duration or 0)
            text = f"{ev.when:%H:%M:%S} – {end:%H:%M:%S}\n{event_label(code)}"
            if ev.duration:
                text += f"  ·  {fmt_secs(ev.duration)}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, ev)
            item.setForeground(QColor(event_color(code)))
            item.setSizeHint(QSize(0, 62))
            if ev.uuid in self._thumbs:
                item.setIcon(QIcon(QPixmap(str(self._thumbs[ev.uuid]))))
            self.list.addItem(item)
        midnight = datetime(day.year, day.month, day.day)
        self.timeline.set_segments(
            [
                Segment(
                    int((ev.when - midnight).total_seconds()),
                    int((ev.when - midnight).total_seconds() + max(ev.duration or 10, 10)),
                    event_color(self.code_of(ev)),
                )
                for ev in self.day_events
            ]
        )
        self._load_thumbs()

    def _load_thumbs(self) -> None:
        care = self.ctx.care
        if care is None:
            return
        gen = self._generation
        cache = self._cache()
        todo = [ev for ev in self.day_events if ev.uuid not in self._thumbs and ev.image and ev.image.uri]

        async def one(ev: CareEvent) -> tuple[CareEvent, Path | None]:
            if self._thumb_sem is None:
                self._thumb_sem = asyncio.Semaphore(4)
            async with self._thumb_sem:
                try:
                    assert ev.image is not None
                    return ev, await care.fetch(ev.image, cache / f"{_safe(ev.uuid)}.jpg")
                except Exception:
                    return ev, None

        def show(res: tuple[CareEvent, Path | None]) -> None:
            ev, path = res
            if gen != self._generation or path is None:
                return
            self._thumbs[ev.uuid] = path
            for row in range(self.list.count()):
                item = self.list.item(row)
                if item.data(Qt.ItemDataRole.UserRole) is ev:
                    pm = QPixmap(str(path))
                    if not pm.isNull():
                        item.setIcon(QIcon(pm))
                    break

        for ev in todo[:200]:
            self.ctx.run(one(ev), show, lambda _e: None)

    def _on_time(self, secs: int) -> None:
        if not self.day_events:
            return
        qd = self.calendar.selectedDate()
        t = datetime(qd.year(), qd.month(), qd.day()) + timedelta(seconds=secs)
        # the clip around that moment, else the next one, else the last one
        pick = next(
            (e for e in self.day_events if e.when <= t < e.when + timedelta(seconds=max(e.duration, 10))),
            None,
        ) or next((e for e in self.day_events if e.when > t), self.day_events[-1])
        for row in range(self.list.count()):
            item = self.list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) is pick:
                self.list.setCurrentRow(row)
                self.list.scrollToItem(item)
                self._on_item(item)
                return

    # -- playback ----------------------------------------------------------------

    def _on_item(self, item: QListWidgetItem) -> None:
        care = self.ctx.care
        ev: CareEvent = item.data(Qt.ItemDataRole.UserRole)
        if care is None or ev.video is None or not ev.video.uri:
            self.player.show_message("Deze gebeurtenis heeft geen video.")
            return
        self._current = ev
        self._current_file = None
        self.btn_save.setEnabled(False)
        self.info.setText(f"{event_label(self.code_of(ev))} · {long_dt(ev.when)}")
        midnight = ev.when.replace(hour=0, minute=0, second=0, microsecond=0)
        self.timeline.set_cursor(int((ev.when - midnight).total_seconds()))
        self.player.show_message("Clip downloaden en ontsleutelen…")
        target = self._cache() / f"{_safe(ev.uuid)}.mp4"

        def progress(done: int, total: int) -> None:
            if total:
                self.ctx.runner.call_soon(
                    lambda: self.player.message.setText(f"Clip downloaden… {done * 100 // total}%")
                )

        def ok(p: Path) -> None:
            if self._current is not ev:
                return
            self._current_file = p
            self.btn_save.setEnabled(True)
            self.player.play_file(p)

        def err(e: BaseException) -> None:
            if self._current is ev:
                self.player.show_message("Clip ophalen mislukt.\n\n" + friendly_error(e))

        self.ctx.run(care.fetch(ev.video, target, progress), ok, err)

    def _save(self) -> None:
        if self._current_file is None or self._current is None:
            return
        folder = storage.default_export_dir() / self.thing.name
        folder.mkdir(parents=True, exist_ok=True)
        label = event_label(self.code_of(self._current)).lower().replace(" ", "-")
        name = f"{self.thing.name}_{self._current.when:%Y-%m-%d_%H-%M-%S}_{label}.mp4"
        path, _ = QFileDialog.getSaveFileName(self, "Clip opslaan", str(folder / name), "MP4-video (*.mp4)")
        if path:
            shutil.copyfile(self._current_file, path)
            self.info.setText(f"Opgeslagen: {Path(path).name}")


def _match(dets: list[Detection], t: float, duration: float) -> int:
    """Event code for a cloud clip that starts at unix time ``t``."""
    lo, hi = t - 15, t + max(duration, 10) + 5
    hits = [d for d in dets if d.start <= hi and d.end >= lo]
    if not hits:
        return 2
    return min((d.alarm_type for d in hits), key=_rank)


def _safe(s: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in s)[:80]
