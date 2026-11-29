"""Dark theme with the Tapo teal accent."""
from __future__ import annotations

from PySide6.QtCore import QLocale
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

ACCENT = "#1fb6c1"
ACCENT_DARK = "#14939c"
MOTION = "#f29d38"
PERSON = "#e86fb0"
PET = "#7cc85a"
VEHICLE = "#5b9cf2"
ZONE = "#e5534b"
OTHER_EVENT = "#d6b74a"
BG = "#15181c"
PANEL = "#1d2126"
PANEL_2 = "#252a31"
BORDER = "#323840"
TEXT = "#e8ebee"
MUTED = "#8d959f"
DANGER = "#e5534b"
OK = "#3fb950"

QSS = f"""
* {{ font-family: "Segoe UI", "Inter", sans-serif; font-size: 10pt; color: {TEXT}; }}
QMainWindow, QDialog {{ background: {BG}; }}
QWidget#Sidebar {{ background: {PANEL}; border-right: 1px solid {BORDER}; }}
QWidget#Panel {{ background: {PANEL}; border-radius: 10px; }}
QLabel#Title {{ font-size: 15pt; font-weight: 600; }}
QLabel#Subtitle, QLabel[muted="true"] {{ color: {MUTED}; }}
QLabel#Brand {{ font-size: 17pt; font-weight: 700; color: {ACCENT}; }}
QLabel#Error {{ color: {DANGER}; }}
QLabel#Message {{ color: {MUTED}; font-size: 11pt; }}
QLineEdit, QComboBox, QSpinBox, QDateEdit {{
    background: {PANEL_2}; border: 1px solid {BORDER}; border-radius: 6px; padding: 6px 8px;
    selection-background-color: {ACCENT};
}}
QLineEdit:focus, QComboBox:focus {{ border-color: {ACCENT}; }}
QComboBox QAbstractItemView {{ background: {PANEL_2}; selection-background-color: {ACCENT_DARK}; }}
QPushButton {{
    background: {PANEL_2}; border: 1px solid {BORDER}; border-radius: 6px; padding: 6px 12px;
}}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:pressed {{ background: {BORDER}; }}
QPushButton:disabled {{ color: {MUTED}; border-color: {PANEL_2}; }}
QPushButton#Primary {{ background: {ACCENT}; border: none; color: #0b1215; font-weight: 600; }}
QPushButton#Primary:hover {{ background: {ACCENT_DARK}; }}
QPushButton#Primary:disabled {{ background: {BORDER}; color: {MUTED}; }}
QToolButton {{
    background: {PANEL_2}; border: 1px solid {BORDER}; border-radius: 6px; padding: 5px 8px;
}}
QToolButton:hover {{ border-color: {ACCENT}; }}
QToolButton:checked {{ background: {ACCENT_DARK}; border-color: {ACCENT}; }}
QListWidget {{ background: transparent; border: none; outline: none; }}
QListWidget::item {{ border-radius: 8px; padding: 2px; margin: 2px 4px; }}
QListWidget::item:selected {{ background: {PANEL_2}; border: 1px solid {ACCENT}; color: {TEXT}; }}
QListWidget::item:hover:!selected {{ background: #20252b; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{
    background: transparent; padding: 8px 16px; margin-right: 4px; color: {MUTED};
    border-bottom: 2px solid transparent;
}}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QTabBar::tab:hover {{ color: {TEXT}; }}
QSlider::groove:horizontal {{ height: 4px; background: {BORDER}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {TEXT}; width: 12px; margin: -5px 0; border-radius: 6px; }}
QProgressBar {{ background: {PANEL_2}; border: none; border-radius: 4px; height: 8px; text-align: center; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; }}
QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: 5px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QCalendarWidget QWidget {{ alternate-background-color: {PANEL_2}; }}
QCalendarWidget QAbstractItemView {{
    background: {PANEL}; selection-background-color: {ACCENT}; selection-color: #0b1215;
}}
QCalendarWidget QToolButton {{ border: none; background: transparent; font-weight: 600; }}
QCalendarWidget #qt_calendar_navigationbar {{ background: {PANEL_2}; border-radius: 6px; }}
QSplitter::handle {{ background: {BORDER}; }}
QTableWidget {{ background: {PANEL}; gridline-color: {BORDER}; border: none; }}
QHeaderView::section {{ background: {PANEL_2}; border: none; padding: 6px; color: {MUTED}; }}
QToolTip {{ background: {PANEL_2}; border: 1px solid {BORDER}; color: {TEXT}; }}
"""


def apply(app: QApplication) -> None:
    QLocale.setDefault(QLocale(QLocale.Language.Dutch, QLocale.Country.Netherlands))
    app.setStyle("Fusion")
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(BG))
    pal.setColor(QPalette.ColorRole.Base, QColor(PANEL))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(PANEL_2))
    pal.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Button, QColor(PANEL_2))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#0b1215"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(MUTED))
    app.setPalette(pal)
    app.setStyleSheet(QSS)
