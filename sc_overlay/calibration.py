"""Drag-a-box calibration on a frozen screenshot of each monitor."""
from __future__ import annotations

import mss
from PyQt6.QtCore import QObject, QPoint, QRect, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap, QScreen
from PyQt6.QtWidgets import QApplication, QWidget

MIN_BOX = 20  # physical pixels


def to_physical(rect: QRect, widget_size: tuple[int, int], monitor: dict) -> dict:
    """Widget coordinates -> screen pixels, whatever the Windows display scaling."""
    scale_x = monitor["width"] / widget_size[0]
    scale_y = monitor["height"] / widget_size[1]
    return {
        "top": monitor["top"] + round(rect.top() * scale_y),
        "left": monitor["left"] + round(rect.left() * scale_x),
        "width": round(rect.width() * scale_x),
        "height": round(rect.height() * scale_y),
    }


class _CalibrationWindow(QWidget):
    selected = pyqtSignal(dict)
    cancelled = pyqtSignal()

    def __init__(self, screen: QScreen, monitor: dict, shot: QPixmap) -> None:
        super().__init__(None, Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(screen.geometry())
        self._monitor = monitor
        self._shot = shot
        self._start: QPoint | None = None
        self._end = QPoint()
        self._hint = "Drag a box around the cargo list on your Scanning MFD.   Esc = cancel"

    def _box(self) -> QRect:
        if self._start is None:
            return QRect()
        return QRect(self._start, self._end).normalized().intersected(self.rect())

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._start = self._end = event.position().toPoint()
            self.update()
        else:
            self.cancelled.emit()

    def mouseMoveEvent(self, event) -> None:
        if self._start is not None:
            self._end = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._start is None:
            return
        self._end = event.position().toPoint()
        region = to_physical(self._box(), (self.width(), self.height()), self._monitor)
        self._start = None
        if region["width"] >= MIN_BOX and region["height"] >= MIN_BOX:
            self.selected.emit(region)
        else:
            self._hint = "That box is too small. Drag again.   Esc = cancel"
            self.update()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.drawPixmap(self.rect(), self._shot)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 120))
        box = self._box()
        if not box.isEmpty():
            painter.save()
            painter.setClipRect(box)
            painter.drawPixmap(self.rect(), self._shot)
            painter.restore()
            painter.setPen(QPen(QColor("#4fd1e8"), 2))
            painter.drawRect(box)
        painter.setFont(QFont("Segoe UI", 14))
        banner = QRect(0, 30, self.width(), 44)
        painter.fillRect(banner, QColor(8, 12, 18, 220))
        painter.setPen(QColor("#e8f1f5"))
        painter.drawText(banner, Qt.AlignmentFlag.AlignCenter, self._hint)


class Calibrator(QObject):
    finished = pyqtSignal(object)   # region dict, or None if cancelled

    def __init__(self) -> None:
        super().__init__()
        self._windows: list[_CalibrationWindow] = []

    @property
    def running(self) -> bool:
        return bool(self._windows)

    def start(self) -> None:
        if self.running:
            return
        with mss.MSS() as grabber:
            monitors = grabber.monitors[1:]
            for screen in QApplication.screens():
                # Qt keeps each screen's origin in physical pixels; only its size
                # is scaled. So the origin identifies the matching monitor.
                origin = screen.geometry().topLeft()
                monitor = min(monitors, key=lambda m: abs(m["left"] - origin.x())
                              + abs(m["top"] - origin.y()))
                window = _CalibrationWindow(screen, monitor, _to_pixmap(grabber.grab(monitor)))
                window.selected.connect(self._finish)
                window.cancelled.connect(lambda: self._finish(None))
                self._windows.append(window)
        for window in self._windows:
            window.show()
            window.raise_()
        self._windows[0].activateWindow()
        self._windows[0].setFocus()

    def _finish(self, region: dict | None) -> None:
        windows, self._windows = self._windows, []
        for window in windows:
            window.close()
        if windows:
            self.finished.emit(region)


def _to_pixmap(shot) -> QPixmap:
    image = QImage(bytes(shot.bgra), shot.width, shot.height, shot.width * 4,
                   QImage.Format.Format_RGB32)
    return QPixmap.fromImage(image.copy())
