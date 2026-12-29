"""Skull and crossbones icon, drawn in code so it looks the same on every PC."""
from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap

_GRID = 64  # the shapes below are drawn on a 64 x 64 grid


def skull_pixmap(size: int, colour: str, pixel_ratio: float = 1.0) -> QPixmap:
    pixmap = QPixmap(round(size * pixel_ratio), round(size * pixel_ratio))
    pixmap.setDevicePixelRatio(pixel_ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / _GRID, size / _GRID)
    ink = QColor(colour)

    # Crossed bones: a thick line with two knobs at each end.
    for x1, y1, x2, y2 in ((8, 36, 56, 54), (56, 36, 8, 54)):
        painter.setPen(QPen(ink, 6, cap=Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(ink)
        for x, y in ((x1, y1), (x2, y2)):
            painter.drawEllipse(QPointF(x, y - 3), 5, 5)
            painter.drawEllipse(QPointF(x + (3 if x < 32 else -3), y + 3), 5, 5)

    skull = QPainterPath()
    skull.addEllipse(QRectF(12, 1, 40, 37))                 # head
    jaw = QPainterPath()
    jaw.addRoundedRect(QRectF(21, 28, 22, 21), 4, 4)
    skull = skull.united(jaw)

    # Clear a gap around the skull so it stands out from the bones.
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
    painter.strokePath(skull, QPen(Qt.GlobalColor.black, 6))
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    painter.fillPath(skull, ink)

    # Eyes, nose and teeth are holes, so the dark box shows through.
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(Qt.GlobalColor.black)
    painter.drawEllipse(QPointF(23.5, 21), 6, 6.5)
    painter.drawEllipse(QPointF(40.5, 21), 6, 6.5)
    nose = QPainterPath(QPointF(32, 27))
    nose.lineTo(28.5, 34)
    nose.lineTo(35.5, 34)
    painter.fillPath(nose, Qt.GlobalColor.black)
    for x in (27, 32, 37):
        painter.fillRect(QRectF(x - 1.2, 40, 2.4, 10), Qt.GlobalColor.black)
    painter.end()
    return pixmap
