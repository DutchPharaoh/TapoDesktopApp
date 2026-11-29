"""A 24-hour timeline like the Tapo app's playback scrubber."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen, QWheelEvent
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import theme

DAY = 24 * 3600


@dataclass(slots=True)
class Segment:
    start: int  # seconds since local midnight
    end: int
    color: str  # e.g. theme.ACCENT for continuous recording


class DayTimeline(QWidget):
    """Shows recording segments; click to jump, scroll to zoom, drag to pan."""

    timeClicked = Signal(int)  # seconds since midnight

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self.segments: list[Segment] = []
        self.cursor_pos: int | None = None
        self.view_start = 0.0
        self.view_span = float(DAY)
        self._hover: int | None = None
        self._drag_x: float | None = None
        self._drag_moved = False
        self.setToolTip("Klik om af te spelen vanaf dat moment · scroll om in te zoomen · sleep om te schuiven")

    def set_segments(self, segments: list[Segment]) -> None:
        self.segments = segments
        self.cursor_pos = None
        if segments:
            # Zoom to the part of the day that has footage.
            first = min(s.start for s in segments)
            last = max(s.end for s in segments)
            pad = max((last - first) * 0.05, 600)
            self.view_start = max(0.0, first - pad)
            self.view_span = min(float(DAY), max(last - first + 2 * pad, 3600.0))
            if self.view_start + self.view_span > DAY:
                self.view_start = DAY - self.view_span
        else:
            self.view_start, self.view_span = 0.0, float(DAY)
        self.update()

    def set_cursor(self, secs: int | None) -> None:
        self.cursor_pos = secs
        self.update()

    # -- geometry ------------------------------------------------------------

    def _x(self, secs: float) -> float:
        return (secs - self.view_start) / self.view_span * self.width()

    def _secs(self, x: float) -> int:
        return int(max(0, min(DAY - 1, self.view_start + x / max(self.width(), 1) * self.view_span)))

    # -- painting ------------------------------------------------------------

    def paintEvent(self, e: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor(theme.PANEL))
        bar = QRectF(0, 22, w, h - 30)
        p.fillRect(bar, QColor(theme.PANEL_2))

        # hour ticks
        step = 3600
        if self.view_span <= 3 * 3600:
            step = 900
        if self.view_span <= 3600:
            step = 300
        if self.view_span >= 16 * 3600:
            step = 7200
        p.setPen(QPen(QColor(theme.MUTED)))
        t = int(self.view_start // step * step)
        while t <= self.view_start + self.view_span:
            x = self._x(t)
            if 0 <= x <= w:
                p.drawLine(QPointF(x, 16), QPointF(x, 22))
                label = f"{t // 3600:02d}:{t % 3600 // 60:02d}"
                lx = min(max(x - 25, 0), w - 50)
                p.drawText(QRectF(lx, 0, 50, 15), Qt.AlignmentFlag.AlignCenter, label)
            t += step

        # continuous footage first, events drawn on top of it
        for s in sorted(self.segments, key=lambda seg: seg.color != theme.ACCENT):
            x1, x2 = self._x(s.start), self._x(s.end)
            if x2 < 0 or x1 > w:
                continue
            color = QColor(s.color)
            p.fillRect(QRectF(x1, bar.top(), max(x2 - x1, 2), bar.height()), color)

        if self.cursor_pos is not None:
            x = self._x(self.cursor_pos)
            p.setPen(QPen(QColor("#ffffff"), 2))
            p.drawLine(QPointF(x, 14), QPointF(x, h))
        if self._hover is not None:
            x = self._x(self._hover)
            p.setPen(QPen(QColor(theme.TEXT), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(x, 22), QPointF(x, h))
            txt = f"{self._hover // 3600:02d}:{self._hover % 3600 // 60:02d}:{self._hover % 60:02d}"
            p.fillRect(QRectF(x + 4, bar.top() + 2, 62, 16), QColor(0, 0, 0, 170))
            p.setPen(QColor("#ffffff"))
            p.drawText(QRectF(x + 4, bar.top() + 2, 62, 16), Qt.AlignmentFlag.AlignCenter, txt)
        p.end()

    # -- interaction ---------------------------------------------------------

    def wheelEvent(self, e: QWheelEvent) -> None:  # noqa: N802
        anchor_secs = self.view_start + e.position().x() / max(self.width(), 1) * self.view_span
        factor = 0.8 if e.angleDelta().y() > 0 else 1.25
        span = min(float(DAY), max(600.0, self.view_span * factor))
        frac = e.position().x() / max(self.width(), 1)
        self.view_span = span
        self.view_start = min(max(0.0, anchor_secs - frac * span), DAY - span)
        self.update()

    def mousePressEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag_x = e.position().x()
            self._drag_moved = False

    def mouseMoveEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if self._drag_x is not None and e.buttons() & Qt.MouseButton.LeftButton:
            dx = e.position().x() - self._drag_x
            if abs(dx) > 3:
                self._drag_moved = True
            self._drag_x = e.position().x()
            shift = -dx / max(self.width(), 1) * self.view_span
            self.view_start = min(max(0.0, self.view_start + shift), DAY - self.view_span)
        self._hover = self._secs(e.position().x())
        self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton and not self._drag_moved:
            secs = self._secs(e.position().x())
            self.set_cursor(secs)
            self.timeClicked.emit(secs)
        self._drag_x = None

    def leaveEvent(self, e: object) -> None:  # noqa: N802
        self._hover = None
        self.update()
