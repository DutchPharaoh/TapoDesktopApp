"""Login dialog with the e-mail verification (MFA) step."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import storage
from ..cloud import MFA_APP, MFA_EMAIL, REGIONS, MfaPending, TapoCloud, friendly_error
from ..context import AppContext


class LoginDialog(QDialog):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None, message: str = "") -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.cloud: TapoCloud | None = None
        self._pending: TapoCloud | None = None
        self.setWindowTitle("TapoDesk – inloggen")
        self.setMinimumWidth(420)
        settings = storage.load_settings()

        brand = QLabel("TapoDesk")
        brand.setObjectName("Brand")
        sub = QLabel("Log in met je TP-Link ID (hetzelfde account als in de Tapo-app).")
        sub.setObjectName("Subtitle")
        sub.setWordWrap(True)

        # page 1: credentials
        self.email = QLineEdit(settings.get("email", ""))
        self.email.setPlaceholderText("naam@voorbeeld.nl")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("Wachtwoord")
        self.password.returnPressed.connect(self._login)
        self.region = QComboBox()
        self.region.addItem("Automatisch", None)
        for code, label in REGIONS.items():
            self.region.addItem(f"{label} ({code})", code)
        idx = self.region.findData(settings.get("region"))
        self.region.setCurrentIndex(max(idx, 0))
        self.btn_login = QPushButton("Inloggen")
        self.btn_login.setObjectName("Primary")
        self.btn_login.clicked.connect(self._login)

        form = QFormLayout()
        form.addRow("E-mail", self.email)
        form.addRow("Wachtwoord", self.password)
        form.addRow("Regio", self.region)
        p1 = QWidget()
        l1 = QVBoxLayout(p1)
        l1.setContentsMargins(0, 0, 0, 0)
        l1.addLayout(form)
        l1.addWidget(self.btn_login)

        # page 2: verification code
        self.mfa_info = info = QLabel("")
        info.setWordWrap(True)
        self.code = QLineEdit()
        self.code.setPlaceholderText("6-cijferige code")
        self.code.setMaxLength(12)
        self.code.returnPressed.connect(self._verify)
        self.btn_verify = QPushButton("Bevestigen")
        self.btn_verify.setObjectName("Primary")
        self.btn_verify.clicked.connect(self._verify)
        self.btn_resend = QPushButton("Opnieuw sturen")
        self.btn_resend.clicked.connect(lambda: self._resend(None))
        self.btn_other = QPushButton("")
        self.btn_other.clicked.connect(self._switch_method)
        self.btn_back = QPushButton("Terug")
        self.btn_back.clicked.connect(lambda: self.pages.setCurrentIndex(0))
        p2 = QWidget()
        l2 = QVBoxLayout(p2)
        l2.setContentsMargins(0, 0, 0, 0)
        l2.addWidget(info)
        l2.addWidget(self.code)
        row = QHBoxLayout()
        row.addWidget(self.btn_back)
        row.addWidget(self.btn_resend)
        row.addStretch(1)
        row.addWidget(self.btn_verify)
        l2.addLayout(row)
        l2.addWidget(self.btn_other)

        self.pages = QStackedWidget()
        self.pages.addWidget(p1)
        self.pages.addWidget(p2)

        self.error = QLabel(message)
        self.error.setObjectName("Error")
        self.error.setWordWrap(True)
        self.busy = QLabel("")
        self.busy.setProperty("muted", True)
        note = QLabel(
            "Je wachtwoord wordt niet opgeslagen. TapoDesk bewaart alleen een sessietoken, "
            "versleuteld met je Windows-account. TapoDesk is geen officiële TP-Link-app."
        )
        note.setProperty("muted", True)
        note.setWordWrap(True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 20)
        lay.setSpacing(12)
        lay.addWidget(brand, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(sub)
        lay.addWidget(self.pages)
        lay.addWidget(self.busy)
        lay.addWidget(self.error)
        lay.addStretch(1)
        lay.addWidget(note)

        if self.email.text():
            self.password.setFocus()

    def _set_busy(self, text: str) -> None:
        self.busy.setText(text)
        busy = bool(text)
        for w in (self.btn_login, self.btn_verify, self.btn_resend, self.btn_other,
                  self.email, self.password, self.code):
            w.setEnabled(not busy)
        if busy:
            self.error.setText("")

    def _login(self) -> None:
        email, pw = self.email.text().strip(), self.password.text()
        if not email or not pw:
            self.error.setText("Vul je e-mailadres en wachtwoord in.")
            return
        region = self.region.currentData()
        settings = storage.load_settings()
        settings.update(email=email, region=region)
        storage.save_settings(settings)
        self._set_busy("Inloggen bij TP-Link…")

        def ok(cloud: TapoCloud) -> None:
            self._set_busy("")
            self.cloud = cloud
            self.password.clear()
            self.accept()

        def err(e: BaseException) -> None:
            self._set_busy("")
            if isinstance(e, MfaPending):
                self._pending = e.cloud
                self._show_method(e.method)
                self.password.clear()
                self.pages.setCurrentIndex(1)
                self.code.setFocus()
                return
            self.error.setText(friendly_error(e))

        self.ctx.run(TapoCloud.login(email, pw, region), ok, err)

    def _verify(self) -> None:
        if self._pending is None:
            return
        code = self.code.text().strip()
        if not code:
            self.error.setText("Vul de verificatiecode in.")
            return
        pending = self._pending
        self._set_busy("Code controleren…")

        def ok(_: object) -> None:
            self._set_busy("")
            self.cloud = pending
            self.accept()

        def err(e: BaseException) -> None:
            self._set_busy("")
            self.error.setText(friendly_error(e))

        self.ctx.run(pending.complete_mfa(code), ok, err)

    def _show_method(self, method: int) -> None:
        self._method = method
        if method == MFA_APP:
            self.mfa_info.setText(
                "TP-Link heeft een verificatiecode naar de <b>Tapo-app</b> gestuurd. Open de "
                "Tapo-app op je telefoon; de code staat in een melding of bij Ik → Berichten. "
                "Vul hem hieronder in."
            )
            self.btn_other.setText("Geen melding? Stuur de code liever per e-mail")
        else:
            self.mfa_info.setText(
                "TP-Link heeft een verificatiecode naar je <b>e-mailadres</b> gestuurd "
                "(afzender TP-Link, kijk ook in je spam). Vul hem hieronder in."
            )
            self.btn_other.setText("Geen mail? Stuur de code liever naar de Tapo-app")

    def _switch_method(self) -> None:
        self._resend(MFA_EMAIL if getattr(self, "_method", MFA_EMAIL) == MFA_APP else MFA_APP)

    def _resend(self, method: int | None) -> None:
        if self._pending is None:
            return
        method = method or getattr(self, "_method", MFA_EMAIL)
        self._set_busy("Code aanvragen…")

        def ok(_: object) -> None:
            self._set_busy("")
            self._show_method(method)
            self.busy.setText("Nieuwe code verstuurd.")

        def err(e: BaseException) -> None:
            self._set_busy("")
            self.error.setText(friendly_error(e))

        self.ctx.run(self._pending.send_mfa(method), ok, err)
