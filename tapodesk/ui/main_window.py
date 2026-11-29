"""Main window: device list on the left, the selected device on the right."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, storage
from ..cloud import REGIONS, Thing, Unauthorized, friendly_error
from ..context import AppContext
from . import theme
from .device_page import CameraPage, OtherDevicePage, WelcomePage

ICONS = {
    "SMART.IPCAMERA": "📷",
    "SMART.TAPODOORBELL": "🔔",
    "SMART.TAPOPLUG": "🔌",
    "SMART.KASAPLUG": "🔌",
    "SMART.TAPOBULB": "💡",
    "SMART.TAPOHUB": "📡",
    "SMART.TAPOSWITCH": "🎚",
    "SMART.TAPOSENSOR": "🌡",
}


class DeviceItem(QWidget):
    def __init__(self, thing: Thing) -> None:
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        icon = QLabel(ICONS.get(thing.device_type, "▫"))
        icon.setStyleSheet("font-size: 20pt;")
        icon.setFixedWidth(40)
        text = QVBoxLayout()
        text.setSpacing(0)
        name = QLabel(thing.name)
        name.setStyleSheet("font-weight: 600;")
        sub = QLabel(f"{thing.type_label} · {thing.model}")
        sub.setProperty("muted", True)
        text.addWidget(name)
        text.addWidget(sub)
        dot = QLabel("●")
        color = {True: theme.OK, False: theme.DANGER, None: theme.BORDER}[thing.online]
        dot.setStyleSheet(f"color: {color}; font-size: 9pt;")
        dot.setToolTip({True: "Online", False: "Offline", None: "Status onbekend"}[thing.online])
        lay.addWidget(icon)
        lay.addLayout(text, 1)
        lay.addWidget(dot)


class MainWindow(QMainWindow):
    logoutRequested = Signal()
    sessionExpired = Signal()

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.things: list[Thing] = []
        self.page: QWidget | None = None
        self.setWindowTitle("TapoDesk")
        self.resize(1360, 840)

        # sidebar
        brand = QLabel("TapoDesk")
        brand.setObjectName("Brand")
        self.account = QLabel("")
        self.account.setProperty("muted", True)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Zoek apparaat…")
        self.search.textChanged.connect(self._filter)
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._on_select)
        self.list_status = QLabel("")
        self.list_status.setProperty("muted", True)
        self.list_status.setWordWrap(True)
        self.btn_refresh = QPushButton("↻ Vernieuwen")
        self.btn_refresh.clicked.connect(self.load_devices)
        self.btn_logout = QPushButton("Uitloggen")
        self.btn_logout.clicked.connect(self.logoutRequested.emit)
        foot = QHBoxLayout()
        foot.addWidget(self.btn_refresh)
        foot.addWidget(self.btn_logout)
        version = QLabel(f"v{__version__} · onofficieel")
        version.setProperty("muted", True)

        side = QWidget()
        side.setObjectName("Sidebar")
        side.setMinimumWidth(260)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(12, 14, 12, 12)
        sl.addWidget(brand)
        sl.addWidget(self.account)
        sl.addSpacing(8)
        sl.addWidget(self.search)
        sl.addWidget(self.list_status)
        sl.addWidget(self.list, 1)
        sl.addLayout(foot)
        sl.addWidget(version)

        self.stack = QStackedWidget()
        self.welcome = WelcomePage()
        self.welcome.retry.clicked.connect(self.load_devices)
        self.stack.addWidget(self.welcome)

        split = QSplitter()
        split.addWidget(side)
        split.addWidget(self.stack)
        split.setStretchFactor(1, 1)
        split.setSizes([290, 1070])
        split.setChildrenCollapsible(False)
        self.setCentralWidget(split)

    # -- devices -------------------------------------------------------------

    def load_devices(self) -> None:
        cloud = self.ctx.cloud
        if cloud is None:
            return
        self.account.setText(cloud.email or "")
        self.list_status.setText("Apparaten ophalen…")
        self.btn_refresh.setEnabled(False)
        self.welcome.retry.hide()

        def ok(things: list[Thing]) -> None:
            self.btn_refresh.setEnabled(True)
            storage.save_session(cloud.to_dict())
            region = REGIONS.get(cloud.region, cloud.region)
            self.account.setText(f"{cloud.email}  ·  {region}".strip(" ·"))
            self.things = things
            current = self._current_id()
            self.list.blockSignals(True)
            self.list.clear()
            for t in things:
                item = QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole, t)
                w = DeviceItem(t)
                item.setSizeHint(QSize(0, w.sizeHint().height()))
                self.list.addItem(item)
                self.list.setItemWidget(item, w)
            self.list.blockSignals(False)
            cams = sum(t.is_camera for t in things)
            self.list_status.setText(
                f"{cams} camera's, {len(things) - cams} andere apparaten" if things else
                "Geen apparaten gevonden op dit account."
            )
            self._filter(self.search.text())
            # keep the selection, or open the first camera
            for i, t in enumerate(things):
                if t.device_id == current:
                    self.list.setCurrentRow(i)
                    return
            if current is None:
                for i, t in enumerate(things):
                    if t.is_camera:
                        self.list.setCurrentRow(i)
                        return

        def err(e: BaseException) -> None:
            self.btn_refresh.setEnabled(True)
            if isinstance(e, Unauthorized):
                self.sessionExpired.emit()
                return
            self.list_status.setText(friendly_error(e))
            self.welcome.status.setText("Apparaten ophalen mislukt: " + friendly_error(e))
            self.welcome.retry.show()

        self.ctx.run(cloud.things(), ok, err)

    def _current_id(self) -> str | None:
        item = self.list.currentItem()
        if item is None:
            return None
        t: Thing = item.data(Qt.ItemDataRole.UserRole)
        return t.device_id

    def _filter(self, text: str) -> None:
        text = text.lower().strip()
        for i in range(self.list.count()):
            item = self.list.item(i)
            t: Thing = item.data(Qt.ItemDataRole.UserRole)
            item.setHidden(bool(text) and text not in f"{t.name} {t.model}".lower())

    def _on_select(self, item: QListWidgetItem | None, _prev: QListWidgetItem | None = None) -> None:
        if item is None:
            return
        thing: Thing = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(self.page, CameraPage | OtherDevicePage) and getattr(self.page, "thing", None) is thing:
            return
        self._close_page()
        page: QWidget = CameraPage(self.ctx, thing) if thing.is_camera else OtherDevicePage(self.ctx, thing)
        page.thing = thing  # type: ignore[attr-defined]
        self.page = page
        self.stack.addWidget(page)
        self.stack.setCurrentWidget(page)

    def _close_page(self) -> None:
        if self.page is not None:
            self.page.shutdown()  # type: ignore[attr-defined]
            self.stack.removeWidget(self.page)
            self.page.deleteLater()
            self.page = None
        self.stack.setCurrentWidget(self.welcome)

    def reset(self) -> None:
        self._close_page()
        self.list.clear()
        self.things = []

    def closeEvent(self, e: QCloseEvent) -> None:  # noqa: N802
        self._close_page()
        if self.ctx.cloud is not None:
            try:
                storage.save_session(self.ctx.cloud.to_dict())
            except OSError:
                pass
        super().closeEvent(e)
