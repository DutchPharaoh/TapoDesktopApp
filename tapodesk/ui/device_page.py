"""Right-hand side: one camera (tabs) or another kind of device (info)."""
from __future__ import annotations

import json

from PySide6.QtCore import Qt, QUrl

from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..cloud import CameraInfo, Thing, friendly_error
from ..context import AppContext
from .cloud_tab import CloudTab
from .fmt import sd_summary
from .live_tab import LiveTab
from .sd_tab import SdTab

FEATURE_LABELS = {
    "ptz": "Draaien/kantelen",
    "sdCard": "SD-kaart",
    "detection": "Bewegingsdetectie",
    "personDetection": "Persoonsdetectie",
    "petDetection": "Huisdierdetectie",
    "vehicleDetection": "Voertuigdetectie",
    "audioEvent": "Geluidsdetectie",
    "babyCryDetection": "Huildetectie",
    "lensMask": "Privacymodus",
    "nightVisionMode": "Nachtzicht",
    "whitelamp": "Spotlight",
    "targetTrack": "Volgen",
    "tamperDetection": "Sabotagedetectie",
    "linecrossingDetection": "Lijnoverschrijding",
    "intrusionDetection": "Gebiedsdetectie",
    "battery": "Batterij",
    "speaker": "Luidspreker",
    "microphone": "Microfoon",
}


def _table(rows: list[tuple[str, str]]) -> QTableWidget:
    t = QTableWidget(len(rows), 2)
    t.setHorizontalHeaderLabels(["Eigenschap", "Waarde"])
    t.verticalHeader().hide()
    t.horizontalHeader().setStretchLastSection(True)
    t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    for i, (k, v) in enumerate(rows):
        t.setItem(i, 0, QTableWidgetItem(k))
        t.setItem(i, 1, QTableWidgetItem(v))
    t.resizeColumnToContents(0)
    return t


def _header(thing: Thing) -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(4, 0, 4, 6)
    title = QLabel(thing.name)
    title.setObjectName("Title")
    sub = QLabel(f"{thing.type_label} · {thing.model}")
    sub.setObjectName("Subtitle")
    lay.addWidget(title)
    lay.addWidget(sub)
    return w


class CameraPage(QWidget):
    def __init__(self, ctx: AppContext, thing: Thing, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.thing = thing
        self.info: CameraInfo | None = None

        self.live = LiveTab(ctx, thing)
        self.sd = SdTab(ctx, thing)
        self.cloud = CloudTab(ctx, thing)
        self.details = QWidget()
        self.details_lay = QVBoxLayout(self.details)
        self.details_status = QLabel("Gegevens laden…")
        self.details_status.setProperty("muted", True)
        self.details_lay.addWidget(self.details_status)

        diag_row = QHBoxLayout()
        self.btn_diag = QPushButton("🔍 Stream-diagnose (geluid)")
        self.btn_diag.setToolTip(
            "Kijkt 8 seconden mee met de live stream en beschrijft technisch hoe de camera "
            "beeld en geluid verstuurt. Er wordt geen beeld opgeslagen."
        )
        self.btn_diag.clicked.connect(self._diagnose)
        self.btn_copy = QPushButton("Kopiëren")
        self.btn_copy.setEnabled(False)
        self.btn_copy.clicked.connect(self._copy_diag)
        diag_row.addWidget(self.btn_diag)
        diag_row.addWidget(self.btn_copy)
        diag_row.addStretch(1)
        self.details_lay.addLayout(diag_row)
        self.diag_text = QPlainTextEdit()
        self.diag_text.setReadOnly(True)
        self.diag_text.setPlaceholderText(
            "Hoor je geen geluid bij live beeld of SD-opnames? Klik op ‘Stream-diagnose’, "
            "en stuur de tekst die hier verschijnt naar de ontwikkelaar."
        )
        self.diag_text.setStyleSheet("font-family: Consolas, monospace; font-size: 9pt;")
        self.diag_text.setMaximumHeight(260)
        self.details_lay.addWidget(self.diag_text)

        self.tabs = QTabWidget()
        self.tabs.addTab(self.live, "Live")
        self.tabs.addTab(self.sd, "Afspelen (SD-kaart)")
        self.tabs.addTab(self.cloud, "Cloudvideo's (Tapo Care)")
        self.tabs.addTab(self.details, "Apparaatinfo")
        self.tabs.currentChanged.connect(self._on_tab)
        self._prev = 0

        head = QHBoxLayout()
        head.addWidget(_header(thing), 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.addLayout(head)
        lay.addWidget(self.tabs, 1)

        self.live.start()
        self._load_info()

    def _load_info(self) -> None:
        cloud = self.ctx.cloud
        if cloud is None:
            return

        def ok(info: CameraInfo) -> None:
            self.info = info
            self.live.set_info(info)
            self.sd.set_info(info)
            self.cloud.set_info(info)
            self._fill_details(info)
            if not info.sd_card.present:
                self.tabs.setTabToolTip(1, "Geen SD-kaart in deze camera")

        def err(e: BaseException) -> None:
            self.details_status.setText("Kon camera-gegevens niet ophalen: " + friendly_error(e))

        self.ctx.run(cloud.camera_info(self.thing.device_id), ok, err)

    def _fill_details(self, info: CameraInfo) -> None:
        self.details_status.hide()
        feats = sorted(FEATURE_LABELS.get(f, f) for f in info.features if f in FEATURE_LABELS)
        tz_h, tz_m = divmod(abs(info.timezone_offset_minutes), 60)
        sign = "+" if info.timezone_offset_minutes >= 0 else "-"
        rows = [
            ("Naam", self.thing.name),
            ("Model", info.model or self.thing.model),
            ("Firmware", info.firmware or self.thing.firmware or "onbekend"),
            ("SD-kaart", sd_summary(info.sd_card)),
            ("Draaien/kantelen", "ja" if info.has_ptz else "nee"),
            ("Tijdzone camera", f"UTC{sign}{tz_h:02d}:{tz_m:02d}"),
            ("Functies", ", ".join(feats) or "–"),
            ("Apparaat-ID", self.thing.device_id),
        ]
        table = _table(rows)
        table.setMinimumHeight(260)
        self.details_lay.insertWidget(0, table, 1)

    def _diagnose(self) -> None:
        cloud = self.ctx.cloud
        if cloud is None:
            return
        from ..diagnose import diagnose_live

        self.btn_diag.setEnabled(False)
        self.btn_copy.setEnabled(False)
        self.diag_text.setPlainText("Diagnose loopt (ongeveer 45 seconden)…")
        self.ctx.run(self.ctx.bridge.stop_device(self.thing.device_id))

        def ok(res: tuple[str, bytes]) -> None:
            text, raw = res
            from .. import __version__, storage
            from ..diagnose import fix_report

            model = self.info.model if self.info else self.thing.model
            fw = self.info.firmware if self.info else ""
            fixed_text, fixed = fix_report(raw)
            self._diag_lines = [f"TapoDesk v{__version__} · Camera: {model} · firmware {fw}", text, fixed_text]
            self.diag_text.setPlainText("\n".join(self._diag_lines) + "\n\nGeluidstest 1/2 (opgenomen fragment)…")
            path = storage.cache_dir() / "diag_fixed.ts"
            path.write_bytes(fixed)
            self._run_check("test 1 (fragment, omgezet)", QUrl.fromLocalFile(str(path)), 8, None, self._diag_live)

        def err(e: BaseException) -> None:
            self.btn_diag.setEnabled(True)
            self.diag_text.setPlainText("Diagnose mislukt: " + friendly_error(e))

        self.ctx.run(diagnose_live(cloud, self.thing.device_id), ok, err)

    def _run_check(self, label, url, secs, probe, then) -> None:  # noqa: ANN001
        from .audiocheck import AudioCheck

        chk = AudioCheck(label, url, secs, probe)
        self._check = chk

        def done(result: str) -> None:
            self._diag_lines.append(result)
            chk.deleteLater()
            then()

        chk.finished.connect(done)
        chk.start()

    def _diag_live(self) -> None:
        from .player import VideoPlayer

        self.diag_text.setPlainText("\n".join(self._diag_lines) + "\n\nGeluidstest 2/2 (live via app)…")
        url = QUrl(self.ctx.bridge.live_url(self.thing.device_id, "HD"))
        self._run_check("test 2 (live, zoals in de app)", url, 14, VideoPlayer.STREAM_PROBE_BYTES, self._diag_done)

    def _diag_done(self) -> None:
        self.ctx.run(self.ctx.bridge.stop_device(self.thing.device_id))
        self.diag_text.setPlainText("\n".join(self._diag_lines))
        self.btn_diag.setEnabled(True)
        self.btn_copy.setEnabled(True)
        self.btn_copy.setText("Kopiëren")

    def _copy_diag(self) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(self.diag_text.toPlainText())
        self.btn_copy.setText("Gekopieerd ✓")

    def _on_tab(self, idx: int) -> None:
        prev = self.tabs.widget(self._prev)
        self._prev = idx
        if prev is self.live:
            self.live.stop()
        elif hasattr(prev, "deactivate"):
            prev.deactivate()
        cur = self.tabs.widget(idx)
        if cur is self.live:
            self.live.start()
        elif hasattr(cur, "activate"):
            cur.activate()

    def shutdown(self) -> None:
        self.live.stop()
        self.sd.deactivate()
        self.cloud.deactivate()
        self.ctx.run(self.ctx.bridge.stop_device(self.thing.device_id))


class OtherDevicePage(QWidget):
    def __init__(self, ctx: AppContext, thing: Thing, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.addWidget(_header(thing))
        note = QLabel(
            "Dit apparaat is geen camera. TapoDesk toont hiervan alleen de gegevens uit de "
            "Tapo-cloud."
        )
        note.setProperty("muted", True)
        note.setWordWrap(True)
        lay.addWidget(note)
        rows: list[tuple[str, str]] = [
            ("Type", thing.type_label),
            ("Model", thing.model),
            ("Online", {True: "ja", False: "nee", None: "onbekend"}[thing.online]),
            ("Apparaat-ID", thing.device_id),
        ]
        skip = {"nickname", "thingName", "deviceId", "model", "deviceType"}
        for k, v in sorted(thing.raw.items()):
            if k in skip or k.lower().endswith(("token", "key", "password")):
                continue
            rows.append((k, v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)))
        lay.addWidget(_table(rows), 1)

    def shutdown(self) -> None:
        pass


class WelcomePage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        self.msg = QLabel("Kies links een camera om live mee te kijken.")
        self.msg.setObjectName("Message")
        self.status = QLabel("")
        self.status.setProperty("muted", True)
        self.retry = QPushButton("Opnieuw proberen")
        self.retry.hide()
        lay.addStretch(1)
        for w in (self.msg, self.status):
            w.setWordWrap(True)
            w.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(w)
        lay.addWidget(self.retry, 0, Qt.AlignmentFlag.AlignCenter)
        lay.addStretch(2)

    def shutdown(self) -> None:
        pass
