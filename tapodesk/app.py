"""Application entry point and login flow."""
from __future__ import annotations

import locale
import logging
import sys
from logging.handlers import RotatingFileHandler

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QDialog

from . import __version__, resource_path, storage
from .asyncrunner import AsyncRunner
from .cloud import TapoCloud
from .context import AppContext
from .ui import theme
from .ui.login import LoginDialog
from .ui.main_window import MainWindow

log = logging.getLogger("tapodesk")


def _setup_logging() -> None:
    handler = RotatingFileHandler(
        storage.config_dir() / "tapodesk.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    # Never log request bodies/headers (they contain tokens).
    logging.getLogger("httpx").setLevel(logging.WARNING)


class TapoDeskApp:
    def __init__(self, app: QApplication) -> None:
        self.app = app
        self.runner = AsyncRunner()
        self.ctx = AppContext(self.runner)
        self.window = MainWindow(self.ctx)
        self.window.logoutRequested.connect(self.logout)
        self.window.sessionExpired.connect(
            lambda: self.ask_login("Je sessie is verlopen. Log opnieuw in.")
        )
        icon = resource_path("assets/tapodesk.ico")
        if icon.exists():
            app.setWindowIcon(QIcon(str(icon)))

    def start(self) -> bool:
        saved = storage.load_session()
        if saved and saved.get("token"):
            self.ctx.set_cloud(TapoCloud.from_dict(saved))
            self.window.show()
            self.window.load_devices()
            return True
        return self.ask_login()

    def ask_login(self, message: str = "") -> bool:
        self.window.reset()
        dlg = LoginDialog(self.ctx, self.window if self.window.isVisible() else None, message)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.cloud is None:
            if not self.window.isVisible():
                return False
            self.app.quit()
            return False
        old = self.ctx.cloud
        self.ctx.set_cloud(dlg.cloud)
        if old is not None and old is not dlg.cloud:
            self.ctx.run(old.aclose())
        storage.save_session(dlg.cloud.to_dict())
        self.window.show()
        self.window.load_devices()
        return True

    def logout(self) -> None:
        storage.clear_session()
        old = self.ctx.cloud
        self.ctx.set_cloud(None)
        if old is not None:
            self.ctx.run(old.aclose())
        self.window.hide()
        if not self.ask_login():
            self.app.quit()

    def shutdown(self) -> None:
        try:
            if self.ctx.cloud is not None:
                storage.save_session(self.ctx.cloud.to_dict())
            self.runner.run_sync(self.ctx.bridge.stop(), timeout=3)
        except Exception:
            pass
        self.runner.shutdown()


def main() -> int:
    try:
        locale.setlocale(locale.LC_TIME, "")
    except locale.Error:
        pass
    _setup_logging()
    log.info("TapoDesk %s starting", __version__)
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("TapoDesk")
    app.setOrganizationName("TapoDesk")
    theme.apply(app)
    desk = TapoDeskApp(app)
    if not desk.start():
        desk.shutdown()
        return 0
    code = app.exec()
    desk.shutdown()
    return code
