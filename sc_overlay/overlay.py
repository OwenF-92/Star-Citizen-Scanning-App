"""The transparent, click-through HUD box."""
from __future__ import annotations

from PyQt6.QtCore import QPoint, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from .manifest import Report, ShipInfo, is_vehicle, short_number
from .prices import HighValueRule, PriceBook, SellOffer
from .skull import skull_pixmap

_SKULL_SIZE = 22
_BLINK_MS = 500     # on for half a second, off for half a second
_GOLD = "#ffd23f"
_GOLD_FILL = "rgba(255, 210, 63, 95)"
_OWNER_FILL = "rgba(79, 209, 232, 120)"     # cyan, to tell it from valuable cargo
_TEXT, _DIM, _CYAN = "#e8f1f5", "#93a4af", "#4fd1e8"
_GREEN, _RED, _AMBER = "#58d68d", "#ff6b6b", "#ffc857"


def format_scu(scu: float) -> str:
    if 0 < scu < 0.01:
        return f"{scu * 1000:g} mSCU"
    return f"{scu:,.2f}".rstrip("0").rstrip(".") + " SCU"


class Overlay(QWidget):
    moved = pyqtSignal(int, int)

    def __init__(self, x: int, y: int, opacity: float, show_when_off: bool,
                 locations_shown: int, high_value: HighValueRule = HighValueRule(),
                 width: int = 515, font_scale: float = 1.6, blink_owner: bool = True) -> None:
        # WindowTransparentForInput sets WS_EX_TRANSPARENT | WS_EX_LAYERED, so
        # clicks go to the game. WindowDoesNotAcceptFocus sets WS_EX_NOACTIVATE.
        super().__init__(None, Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool
                         | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedWidth(width)
        self._scale = font_scale
        self._opacity = opacity
        self._show_when_off = show_when_off
        self._locations_shown = locations_shown
        self._high_value = high_value
        self._blink_owner = blink_owner
        self._blinking: list[tuple[QWidget, str]] = []      # row and its colour
        self._blink_on = False
        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(_BLINK_MS)
        self._blink_timer.timeout.connect(self._blink)
        self._scanning = False
        self._moving = False
        self._drag_from: QPoint | None = None

        layout = QVBoxLayout(self)
        px = self._px
        layout.setContentsMargins(px(12), px(8), px(12), px(8))
        layout.setSpacing(px(4))
        self._status = self._label("", _DIM, 11, bold=True)
        self._message = self._label("", _AMBER, 11, wrap=True)
        self._results = QWidget()
        self._results_layout = QVBoxLayout(self._results)
        self._results_layout.setContentsMargins(0, px(4), 0, 0)
        self._results_layout.setSpacing(px(6))
        for widget in (self._status, self._message, self._results):
            layout.addWidget(widget)

        self.set_message("")
        self.set_scanning(False)
        self.move(self._keep_on_screen(QPoint(x, y)))

    def _px(self, size: int) -> int:
        return round(size * self._scale)

    def _label(self, text: str, colour: str, size: int, bold: bool = False,
               wrap: bool = False) -> QLabel:
        return _label(text, colour, self._px(size), bold, wrap)

    # -- content ---------------------------------------------------------------
    def set_scanning(self, scanning: bool) -> None:
        self._scanning = scanning
        self._status.setText(f"● SCANNER: {'ON' if scanning else 'OFF'}")
        _colour(self._status, _GREEN if scanning else _DIM)
        self._clear_results()
        self._blink_timer.stop()
        self._results.setVisible(scanning)
        self._refresh()

    def set_message(self, text: str) -> None:
        self._message.setText(text)
        self._message.setVisible(bool(text))
        self._refresh()

    def set_results(self, report: Report, prices: PriceBook) -> None:
        self._clear_results()
        detections = report.cargo
        if report.ship:
            self._add_ship(report.ship)
        if report.people:
            self._add_people(report.people)
        if not detections and report.note != " " and not report.status:
            self._add_result(self._label(report.note or "No cargo recognised yet", _DIM, 12))
        total, incomplete = 0.0, False
        for det in detections:
            info = prices.get(det.name)
            best = info.offers[0] if info.offers else None
            value = best.price * det.scu if best and det.scu is not None else None
            total += value or 0
            incomplete |= value is None

            title = det.name + (f"  ·  {format_scu(det.scu)}" if det.scu is not None else "")
            high = self._high_value.matches(info, det.scu)
            colour = _GOLD if high else _RED if info.illegal else _TEXT
            if best:
                right = self._label(_worth(best, det.scu), _GOLD if high else _GREEN, 13, bold=True)
            else:
                right = self._label("prices not loaded" if not prices.has_prices else
                                    "no price" if det.score else "not a commodity", _DIM, 11)
            self._add_row(self._label(title, colour, 13, bold=True, wrap=True), right,
                          illegal=info.illegal, blink=_GOLD_FILL if high else "")
            for i, offer in enumerate(info.offers[:self._locations_shown]):
                where = "  ·  ".join(filter(None, (offer.location, offer.age)))
                self._add_row(self._label(where, _DIM, 11, wrap=True),
                              self._label(_worth(offer, det.scu), _DIM, 11) if i else None)
        if len(detections) > 1 and total:
            partial = incomplete or report.hidden > 0
            label = "TOTAL VALUE (partial)" if partial else "TOTAL VALUE"
            self._add_row(self._label(label, _DIM, 11, bold=True),
                          self._label(f"{total:,.0f} aUEC", _GREEN, 14, bold=True))
        if report.hidden > 0:
            self._add_result(self._label(f"{report.hidden} more on the list: scroll the MFD down",
                                         _AMBER, 11, bold=True, wrap=True))
        if report.status:
            self._add_result(self._label(report.status, _AMBER, 11, wrap=True))
        if self._blinking:
            self._paint_blink()
            if not self._blink_timer.isActive():
                self._blink_timer.start()
        else:
            self._blink_timer.stop()
        self._refresh()

    def _add_ship(self, ship: ShipInfo) -> None:
        """The INFO tab: ship, owner, signature and mass."""
        if ship.name:
            self._add_result(self._label(ship.name, _CYAN, 14, bold=True, wrap=True))
        if ship.role:
            self._add_result(self._label(ship.role, _DIM, 11, wrap=True))
        if ship.owner:
            flash = ship.has_owner and self._blink_owner
            self._add_row(self._label("OWNER", _TEXT if flash else _DIM, 12, bold=True),
                          self._label(ship.owner, _TEXT, 14 if flash else 12, bold=True),
                          blink=_OWNER_FILL if flash else "")
        elif ship.no_owner:
            self._add_row(self._label("OWNER", _DIM, 11, bold=True),
                          self._label("none listed", _DIM, 12))
        facts = (("FACTION", ship.faction),
                 ("SIGNATURE", "  ·  ".join(short_number(n) for n in ship.signature if n)),
                 ("MASS", f"{short_number(ship.mass)} T" if ship.mass else ""),
                 ("MODE", ship.mode))
        for title, value in facts:
            if value:
                self._add_row(self._label(title, _DIM, 11, bold=True),
                              self._label(value, _TEXT, 12, bold=True))

    def _add_people(self, names: tuple[str, ...]) -> None:
        vehicles = [name for name in names if is_vehicle(name)]
        people = [name for name in names if name not in vehicles]
        for title, group in (("PASSENGER", people), ("VEHICLE", vehicles)):
            if group:
                heading = f"{len(group)} {title}{'S' if len(group) > 1 else ''} ON BOARD"
                self._add_result(self._label(heading, _AMBER, 13, bold=True))
            for name in group:
                dead = name.endswith("(DECEASED)")
                self._add_result(self._label(name, _DIM if dead else _TEXT, 12, wrap=True))

    def _blink(self) -> None:
        self._blink_on = not self._blink_on
        self._paint_blink()

    def _paint_blink(self) -> None:
        # Only the background blinks, so the text can be read at any moment.
        for row, colour in self._blinking:
            fill = colour if self._blink_on else "transparent"
            row.setStyleSheet(f"#blinking {{ background: {fill}; border-radius: 3px; }}")

    def _add_row(self, left: QLabel, right: QLabel | None, illegal: bool = False,
                 blink: str = "") -> None:
        row = QWidget()
        if blink:
            row.setObjectName("blinking")
            row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            self._blinking.append((row, blink))
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        if illegal:
            icon = QLabel()
            icon.setObjectName("skull")
            icon.setPixmap(skull_pixmap(self._px(_SKULL_SIZE), _RED, self.devicePixelRatioF()))
            layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(left, 1)
        if right:
            layout.addWidget(right, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._add_result(row)

    def _add_result(self, widget: QWidget) -> None:
        self._results_layout.addWidget(widget)
        # Show now: the layout ignores hidden widgets when the box is resized.
        widget.show()

    def _clear_results(self) -> None:
        self._blinking.clear()
        while (item := self._results_layout.takeAt(0)) is not None:
            item.widget().hide()
            item.widget().deleteLater()

    def _refresh(self) -> None:
        self.setVisible(self._scanning or self._moving or self._show_when_off
                        or bool(self._message.text()))
        self._results_layout.activate()
        self.layout().activate()
        height = self.layout().heightForWidth(self.width())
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


def _worth(offer: SellOffer | None, scu: float | None) -> str:
    """What the whole amount sells for. Per SCU only if the amount is unknown."""
    if offer is None:
        return "—"
    if scu is None:
        return f"{offer.price:,.0f} aUEC per SCU"
    return f"{offer.price * scu:,.0f} aUEC"


def _label(text: str, colour: str, size: int, bold: bool = False, wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    label.setProperty("css", f"font: {'600 ' if bold else ''}{size}px 'Segoe UI';")
    _colour(label, colour)
    return label


def _colour(label: QLabel, colour: str) -> None:
    label.setStyleSheet(f"color: {colour}; background: transparent; {label.property('css')}")
