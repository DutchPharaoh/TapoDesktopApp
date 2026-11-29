"""Tapo Care cloud clips: event list with thumbnails, play, save."""
from __future__ import annotations

import asyncio
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from .. import storage
from ..cloud import Thing, friendly_error
from ..context import AppContext
from ..tapocare import CareEvent, TapoCareUnavailable
from .fmt import long_dt, short_dt
from .player import VideoPlayer, fmt_secs

RANGES = [
    ("Vandaag", 0),
    ("Gisteren", 1),
    ("Laatste 7 dagen", 7),
    ("Laatste 30 dagen", 30),
]


class CloudTab(QWidget):
    def __init__(self, ctx: AppContext, thing: Thing, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.thing = thing
        self.events: list[CareEvent] = []
        self._loaded = False
        self._generation = 0
        self._current: CareEvent | None = None
        self._current_file: Path | None = None
        self._thumb_sem: asyncio.Semaphore | None = None

        self.range = QComboBox()
        for label, days in RANGES:
            self.range.addItem(label, days)
        self.range.setCurrentIndex(2)
        self.range.currentIndexChanged.connect(lambda _: self.reload())
        self.btn_refresh = QPushButton("↻ Vernieuwen")
        self.btn_refresh.clicked.connect(self.reload)
        self.status = QLabel("")
        self.status.setProperty("muted", True)
        self.status.setWordWrap(True)

        self.list = QListWidget()
        self.list.setViewMode(QListView.ViewMode.ListMode)
        self.list.setIconSize(QSize(144, 81))
        self.list.setSpacing(2)
        self.list.itemClicked.connect(self._on_item)
        self.list.itemActivated.connect(self._on_item)

        top = QHBoxLayout()
        top.addWidget(self.range, 1)
        top.addWidget(self.btn_refresh)

        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addLayout(top)
        ll.addWidget(self.status)
        ll.addWidget(self.list, 1)
        left.setMinimumWidth(330)

        self.player = VideoPlayer()
        self.player.failed.connect(lambda t: self.player.show_message("Afspelen mislukt.\n\n" + t))
        self.player.show_message("Kies een cloudclip om af te spelen.")
        self.btn_save = QPushButton("💾 Clip opslaan…")
        self.btn_save.setEnabled(False)
        self.btn_save.clicked.connect(self._save)
        self.info = QLabel("")
        self.info.setProperty("muted", True)
        bottom = QHBoxLayout()
        bottom.addWidget(self.info, 1)
        bottom.addWidget(self.btn_save)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.player, 1)
        rl.addLayout(bottom)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([360, 860])
        lay = QVBoxLayout(self)
        lay.addWidget(split)

    def activate(self) -> None:
        if not self._loaded:
            self.reload()

    def deactivate(self) -> None:
        self.player.stop()

    def _cache(self) -> Path:
        return storage.cache_dir() / "care" / self.thing.device_id

    # -- listing -------------------------------------------------------------------

    def reload(self) -> None:
        care = self.ctx.care
        if care is None:
            return
        self._loaded = True
        self._generation += 1
        gen = self._generation
        days = int(self.range.currentData())
        now = datetime.now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if days == 1:
            start, end = midnight - timedelta(days=1), midnight - timedelta(seconds=1)
        else:
            start, end = midnight - timedelta(days=days), now + timedelta(minutes=5)
        self.list.clear()
        self.status.setText("Cloudclips ophalen…")
        self.btn_refresh.setEnabled(False)

        async def fetch_all() -> list[CareEvent]:
            events: list[CareEvent] = []
            page = 0
            while True:
                res = await care.list_events(self.thing.device_id, start, end, page=page, page_size=100)
                events.extend(res.events)
                if not res.events or len(events) >= res.total or page >= 30:
                    return events
                page += 1

        def ok(events: list[CareEvent]) -> None:
            if gen != self._generation:
                return
            self.btn_refresh.setEnabled(True)
            self.events = sorted(events, key=lambda e: e.when, reverse=True)
            if not events:
                self.status.setText(
                    "Geen cloudclips in deze periode. (Tapo Care bewaart clips 7 of 30 dagen, "
                    "afhankelijk van je abonnement.)"
                )
                return
            self.status.setText(f"{len(events)} cloudclips")
            for ev in self.events:
                item = QListWidgetItem(self._label(ev))
                item.setData(Qt.ItemDataRole.UserRole, ev)
                item.setSizeHint(QSize(0, 90))
                self.list.addItem(item)
            self._load_thumbs(gen)

        def err(e: BaseException) -> None:
            if gen != self._generation:
                return
            self.btn_refresh.setEnabled(True)
            if isinstance(e, TapoCareUnavailable):
                self.status.setText(
                    "Tapo Care niet beschikbaar voor deze camera.\n"
                    "Heb je een Tapo Care-abonnement dat aan deze camera gekoppeld is?\n\n"
                    f"Details: {e}"
                )
            else:
                self.status.setText(friendly_error(e))

        self.ctx.run(fetch_all(), ok, err)

    @staticmethod
    def _label(ev: CareEvent) -> str:
        parts = [short_dt(ev.when)]
        if ev.duration:
            parts.append(fmt_secs(ev.duration))
        if ev.tags:
            parts.append(", ".join(ev.tags[:3]))
        return "\n".join(parts)

    def _load_thumbs(self, gen: int) -> None:
        care = self.ctx.care
        if care is None:
            return
        cache = self._cache()

        async def one(row: int, ev: CareEvent) -> tuple[int, Path | None]:
            if ev.image is None or not ev.image.uri:
                return row, None
            if self._thumb_sem is None:
                self._thumb_sem = asyncio.Semaphore(4)
            async with self._thumb_sem:
                try:
                    p = await care.fetch(ev.image, cache / f"{_safe(ev.uuid)}.jpg")
                    return row, p
                except Exception:
                    return row, None

        def show(res: tuple[int, Path | None]) -> None:
            row, path = res
            if gen != self._generation or path is None or row >= self.list.count():
                return
            pm = QPixmap(str(path))
            if not pm.isNull():
                self.list.item(row).setIcon(QIcon(pm))

        for row, ev in enumerate(self.events[:200]):
            self.ctx.run(one(row, ev), show, lambda _e: None)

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
        self.info.setText(long_dt(ev.when))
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
        name = f"{self.thing.name}_cloud_{self._current.when:%Y-%m-%d_%H-%M-%S}.mp4"
        path, _ = QFileDialog.getSaveFileName(self, "Clip opslaan", str(folder / name), "MP4-video (*.mp4)")
        if path:
            shutil.copyfile(self._current_file, path)
            self.info.setText(f"Opgeslagen: {Path(path).name}")


def _safe(s: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in s)[:80]
