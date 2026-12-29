"""The transparent, click-through HUD box."""
from __future__ import annotations

from PyQt6.QtCore import QPoint, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from .matcher import Detection
from .prices import PriceBook

WIDTH = 380
_TEXT, _DIM, _ACCENT = "#e8f1f5", "#93a4af", "#4fd1e8"
_GREEN, _RED, _AMBER = "#58d68d", "#ff6b6b", "#ffc857"


def format_scu(scu: float) -> str:
    return f"{scu:,.2f}".rstrip("0").rstrip(".")


class Overlay(QWidget):
    moved = pyqtSignal(int, int)

    def __init__(self, x: int, y: int, opacity: float, show_when_off: bool,
                 locations_shown: int) -> None:
        # WindowTransparentForInput sets WS_EX_TRANSPARENT | WS_EX_LAYERED, so
        # clicks go to the game. WindowDoesNotAcceptFocus sets WS_EX_NOACTIVATE.
        super().__init__(None, Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool
                         | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedWidth(WIDTH)
        self._opacity = opacity
        self._show_when_off = show_when_off
        self._locations_shown = locations_shown
        self._scanning = False
        self._moving = False
        self._drag_from: QPoint | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(4)
        self._status = _label("", _DIM, 11, bold=True)
        self._message = _label("", _AMBER, 11, wrap=True)
        self._results = QWidget()
        self._results_layout = QVBoxLayout(self._results)
        self._results_layout.setContentsMargins(0, 4, 0, 0)
        self._results_layout.setSpacing(6)
        for widget in (self._status, self._message, self._results):
            layout.addWidget(widget)

        self.set_message("")
        self.set_scanning(False)
        self.move(self._keep_on_screen(QPoint(x, y)))

    # -- content ---------------------------------------------------------------
    def set_scanning(self, scanning: bool) -> None:
        self._scanning = scanning
        self._status.setText(f"● SCANNER: {'ON' if scanning else 'OFF'}")
        _colour(self._status, _GREEN if scanning else _DIM)
        self._clear_results()
        self._results.setVisible(scanning)
        self._refresh()

    def set_message(self, text: str) -> None:
        self._message.setText(text)
        self._message.setVisible(bool(text))
        self._refresh()

    def set_results(self, detections: list[Detection], prices: PriceBook) -> None:
        self._clear_results()
        if not detections:
            self._add_result(_label("No cargo recognised yet", _DIM, 12))
        total, incomplete = 0.0, False
        for det in detections:
            info = prices.get(det.name)
            best = info.offers[0] if info.offers else None
            value = best.price * det.scu if best and det.scu is not None else None
            total += value or 0
            incomplete |= value is None

            title = det.name + (f"  ·  {format_scu(det.scu)} SCU" if det.scu is not None else "")
            self._add_row(_label(title, _RED if info.illegal else _TEXT, 13, bold=True, wrap=True),
                          _label(f"{value:,.0f}" if value is not None else "—", _TEXT, 13, bold=True))
            if best:
                for offer in info.offers[:self._locations_shown]:
                    self._add_row(_label(offer.location, _DIM, 11, wrap=True),
                                  _label(f"{offer.price:,.0f} / SCU", _ACCENT, 11))
            else:
                reason = "No sell price reported" if prices.has_prices else "Prices not loaded"
                self._add_row(_label(reason, _DIM, 11), None)
        if total:
            label = "EST. VALUE (partial)" if incomplete else "EST. VALUE"
            self._add_row(_label(label, _DIM, 11, bold=True),
                          _label(f"{total:,.0f} aUEC", _GREEN, 14, bold=True))
        self._refresh()

    def _add_row(self, left: QLabel, right: QLabel | None) -> None:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(left, 1)
        if right:
            layout.addWidget(right, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        self._add_result(row)

    def _add_result(self, widget: QWidget) -> None:
        self._results_layout.addWidget(widget)
        # Show now: the layout ignores hidden widgets when the box is resized.
        widget.show()

    def _clear_results(self) -> None:
        while (item := self._results_layout.takeAt(0)) is not None:
            item.widget().hide()
            item.widget().deleteLater()

    def _refresh(self) -> None:
        self.setVisible(self._scanning or self._moving or self._show_when_off
                        or bool(self._message.text()))
        self._results_layout.activate()
        self.layout().activate()
        height = self.layout().heightForWidth(WIDTH)
        self.setFixedHeight(height if height > 0 else self.sizeHint().height())

    # -- moving ------------------------------------------------------------------
    @property
    def moving(self) -> bool:
        return self._moving

    def set_moving(self, moving: bool) -> None:
        """While moving, the box accepts the mouse; otherwise clicks pass through."""
        if moving == self._moving:
            return
        self._moving = moving
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, not moving)
        self.setCursor(Qt.CursorShape.SizeAllCursor if moving else Qt.CursorShape.ArrowCursor)
        self._refresh()
        if not moving:
            self.moved.emit(self.x(), self.y())

    def mousePressEvent(self, event) -> None:
        if self._moving:
            self._drag_from = event.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, event) -> None:
        if self._moving and self._drag_from is not None:
            self.move(event.globalPosition().toPoint() - self._drag_from)

    def mouseReleaseEvent(self, _event) -> None:
        self._drag_from = None

    @staticmethod
    def _keep_on_screen(pos: QPoint) -> QPoint:
        """Fall back to the main screen if the saved monitor is gone."""
        if QGuiApplication.screenAt(pos):
            return pos
        return QGuiApplication.primaryScreen().availableGeometry().topLeft() + QPoint(24, 24)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(8, 12, 18, round(255 * self._opacity)))
        painter.setPen(QPen(QColor(_AMBER if self._moving else "#2b4450"), 1))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)


def _label(text: str, colour: str, size: int, bold: bool = False, wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    label.setProperty("css", f"font: {'600 ' if bold else ''}{size}px 'Segoe UI';")
    _colour(label, colour)
    return label


def _colour(label: QLabel, colour: str) -> None:
    label.setStyleSheet(f"color: {colour}; background: transparent; {label.property('css')}")
