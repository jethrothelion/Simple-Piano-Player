"""The buttons along the top of a window, built from specs.

Adding a button should be one `ButtonSpec` and one line saying what it
does. Everything else -- the action, its icon and tooltip, a checkable
button's remembered state, which end of the bar it sits at -- is handled
here once for every button.

    SPECS = [
        ButtonSpec("typing", "Keyboard", checkable=True),
        ButtonSpec("settings", "Settings", pin_right=True),
    ]
    bar = ButtonBar(SPECS, window)
    bar.triggered.connect(lambda key, checked: ...)

A button is a `QAction`, so it can carry a shortcut and can be dropped into
a menu as well as the bar. The icon comes from the desktop theme when it
has one under any of the names given, and from the spec's own painter when
it does not, so every desktop gets a button that reads.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QSizePolicy, QToolBar, QWidget

__all__ = [
    "ButtonBar",
    "ButtonSpec",
    "draw_clip_icon",
    "draw_gear_icon",
    "draw_keyboard_icon",
    "draw_pause_icon",
    "draw_play_icon",
    "draw_presets_icon",
    "draw_record_icon",
]

#: Painted fallback icons are this many pixels square.
ICON_SIZE = 32

#: Geometry of the fallback gear, as fractions of the icon size.
GEAR_TEETH = 8
GEAR_OUTER_RADIUS = 0.42
GEAR_INNER_RADIUS = 0.30
GEAR_HOLE_RADIUS = 0.13
GEAR_TOOTH_WIDTH = 0.16

#: Geometry of the fallback keyboard: a rounded slab with a few rows of
#: keycaps and a space bar, as fractions of the icon size.
KEYBOARD_ROWS = ((0.0, 5), (0.5, 4), (1.0, 4))
KEYBOARD_KEY_UNIT = 0.16
KEYBOARD_KEY_GAP = 0.03
KEYBOARD_TOP = 0.22
KEYBOARD_ROW_HEIGHT = 0.15
KEYBOARD_SPACE_BAR = (0.26, 0.5)

#: The fallback play button: a triangle, as fractions of the icon size.
PLAY_TRIANGLE = ((0.28, 0.18), (0.80, 0.50), (0.28, 0.82))

#: The fallback pause button: two bars, as fractions of the icon size.
PAUSE_BARS = ((0.24, 0.18, 0.18, 0.64), (0.58, 0.18, 0.18, 0.64))

#: The fallback presets button: three sliders, each a track with its cap at
#: a different place along it, as fractions of the icon size.
PRESET_TRACKS = ((0.26, 0.66), (0.50, 0.30), (0.74, 0.54))
PRESET_TRACK_LEFT = 0.14
PRESET_TRACK_LENGTH = 0.72
PRESET_TRACK_WIDTH = 0.06
PRESET_CAP_RADIUS = 0.10

#: The fallback record button: a red dot, as fractions of the icon size.
RECORD_RADIUS = 0.34
RECORD_COLOR = QColor("#d43a3a")

#: The fallback save-clip button: a loop arrow round a smaller record dot,
#: as fractions of the icon size. The ring's gap is where the arrow points.
CLIP_RING_RADIUS = 0.36
CLIP_RING_WIDTH = 0.09
CLIP_RING_GAP_DEGREES = 60
CLIP_ARROW_SIZE = 0.16
CLIP_DOT_RADIUS = 0.15


def _blank_icon_canvas(size: int) -> tuple[QPixmap, QPainter]:
    """Return a transparent pixmap and a painter set up to draw a glyph on it."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(Qt.GlobalColor.black)
    return pixmap, painter


def draw_gear_icon(size: int = ICON_SIZE) -> QIcon:
    """Paint a gear, for desktops whose icon theme has none."""
    pixmap, painter = _blank_icon_canvas(size)
    painter.translate(QPointF(size / 2, size / 2))

    tooth = QRectF(
        -size * GEAR_TOOTH_WIDTH / 2,
        -size * GEAR_OUTER_RADIUS,
        size * GEAR_TOOTH_WIDTH,
        size * (GEAR_OUTER_RADIUS - GEAR_INNER_RADIUS) * 2,
    )
    for step in range(GEAR_TEETH):
        painter.save()
        painter.rotate(step * 360 / GEAR_TEETH)
        painter.drawRoundedRect(tooth, 1.5, 1.5)
        painter.restore()

    body = size * GEAR_INNER_RADIUS
    painter.drawEllipse(QPointF(0, 0), body, body)

    # Punch the centre out so it reads as a gear, not a blob.
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
    hole = size * GEAR_HOLE_RADIUS
    painter.drawEllipse(QPointF(0, 0), hole, hole)
    painter.end()

    return QIcon(pixmap)


def draw_keyboard_icon(size: int = ICON_SIZE) -> QIcon:
    """Paint a typing keyboard, for desktops whose icon theme has none."""
    pixmap, painter = _blank_icon_canvas(size)
    unit = size * KEYBOARD_KEY_UNIT
    gap = size * KEYBOARD_KEY_GAP
    row_height = size * KEYBOARD_ROW_HEIGHT
    left = (size - 5 * unit) / 2

    y = size * KEYBOARD_TOP
    for offset, count in KEYBOARD_ROWS:
        x = left + offset * unit
        for _ in range(count):
            painter.drawRoundedRect(
                QRectF(x + gap / 2, y, unit - gap, row_height - gap), 1.0, 1.0
            )
            x += unit
        y += row_height

    start, span = KEYBOARD_SPACE_BAR
    painter.drawRoundedRect(
        QRectF(
            left + start * 5 * unit + gap / 2,
            y,
            span * 5 * unit - gap,
            row_height - gap,
        ),
        1.0,
        1.0,
    )
    painter.end()

    return QIcon(pixmap)


def draw_play_icon(size: int = ICON_SIZE) -> QIcon:
    """Paint a play triangle, for desktops whose icon theme has none."""
    pixmap, painter = _blank_icon_canvas(size)
    painter.drawPolygon([QPointF(x * size, y * size) for x, y in PLAY_TRIANGLE])
    painter.end()
    return QIcon(pixmap)


def draw_pause_icon(size: int = ICON_SIZE) -> QIcon:
    """Paint a pause sign, for desktops whose icon theme has none."""
    pixmap, painter = _blank_icon_canvas(size)
    for x, y, width, height in PAUSE_BARS:
        painter.drawRoundedRect(
            QRectF(x * size, y * size, width * size, height * size), 1.5, 1.5
        )
    painter.end()
    return QIcon(pixmap)


def draw_clip_icon(size: int = ICON_SIZE) -> QIcon:
    """Paint a loop round a record dot, for desktops whose theme has no save."""
    pixmap, painter = _blank_icon_canvas(size)
    centre = size / 2
    radius = size * CLIP_RING_RADIUS
    pen = QPen(Qt.GlobalColor.black, size * CLIP_RING_WIDTH)
    pen.setCapStyle(Qt.PenCapStyle.FlatCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    ring = QRectF(centre - radius, centre - radius, radius * 2, radius * 2)
    # Qt counts arcs anticlockwise from three o'clock, in sixteenths of a
    # degree; the gap sits at the top right, and the arc ends at its left.
    start = 90 - CLIP_RING_GAP_DEGREES // 2 + CLIP_RING_GAP_DEGREES
    painter.drawArc(ring, start * 16, (360 - CLIP_RING_GAP_DEGREES) * 16)

    # The arrowhead at the arc's anticlockwise end, pointing on round it.
    end = math.radians(start)
    tip_x = centre + radius * math.cos(end)
    tip_y = centre - radius * math.sin(end)
    arrow = size * CLIP_ARROW_SIZE
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(Qt.GlobalColor.black)
    painter.drawPolygon(
        [
            QPointF(tip_x - arrow, tip_y - arrow),
            QPointF(tip_x + arrow, tip_y),
            QPointF(tip_x - arrow, tip_y + arrow),
        ]
    )

    painter.setBrush(RECORD_COLOR)
    dot = size * CLIP_DOT_RADIUS
    painter.drawEllipse(QPointF(centre, centre), dot, dot)
    painter.end()
    return QIcon(pixmap)


def draw_presets_icon(size: int = ICON_SIZE) -> QIcon:
    """Paint three sliders, for desktops whose icon theme has no mixer."""
    pixmap, painter = _blank_icon_canvas(size)
    for y, cap_at in PRESET_TRACKS:
        track = QRectF(
            size * PRESET_TRACK_LEFT,
            size * (y - PRESET_TRACK_WIDTH / 2),
            size * PRESET_TRACK_LENGTH,
            size * PRESET_TRACK_WIDTH,
        )
        painter.drawRoundedRect(track, 1.0, 1.0)
        radius = size * PRESET_CAP_RADIUS
        painter.drawEllipse(QPointF(size * cap_at, size * y), radius, radius)
    painter.end()
    return QIcon(pixmap)


def draw_record_icon(size: int = ICON_SIZE) -> QIcon:
    """Paint a record dot, for desktops whose icon theme has none."""
    pixmap, painter = _blank_icon_canvas(size)
    painter.setBrush(RECORD_COLOR)
    radius = size * RECORD_RADIUS
    painter.drawEllipse(QPointF(size / 2, size / 2), radius, radius)
    painter.end()
    return QIcon(pixmap)


@dataclass(frozen=True)
class ButtonSpec:
    """Everything that distinguishes one button from another."""

    key: str
    label: str
    tooltip: str = ""
    status_tip: str = ""
    #: A checkable button toggles and remembers its state between runs;
    #: a plain one fires and forgets.
    checkable: bool = False
    #: Where a checkable button starts, the first time.
    default: bool = False
    #: Whether a checkable button's state survives between runs. One that
    #: stands for something in progress -- a recording -- does not.
    remembered: bool = True
    #: A key sequence, in the portable text form ("Ctrl+K").
    shortcut: str | None = None
    #: Desktop theme icon names, tried in order.
    icon_names: tuple[str, ...] = ()
    #: Painted when the theme has none of them.
    fallback_icon: Callable[[], QIcon] | None = field(default=None, compare=False)
    #: Pin this button to the right-hand end of the bar instead of packing
    #: it in from the left. The bar's empty space goes before the first
    #: button that asks, so a group of them stays together against the edge.
    pin_right: bool = False
    #: Where a checkable button's state is remembered. Defaults to
    #: "buttons/<key>".
    settings_key: str | None = None

    @property
    def storage_key(self) -> str:
        """The QSettings key this button persists to."""
        return self.settings_key or f"buttons/{self.key}"

    def icon(self) -> QIcon:
        """Find the icon in the desktop theme, or paint the fallback."""
        for name in self.icon_names:
            icon = QIcon.fromTheme(name)
            if not icon.isNull():
                return icon
        return self.fallback_icon() if self.fallback_icon is not None else QIcon()

    def load(self) -> bool:
        """Read the remembered state, falling back to the default."""
        if not self.remembered:
            return self.default
        raw = QSettings().value(self.storage_key, self.default)
        if isinstance(raw, str):
            return raw.strip().lower() in ("1", "true", "yes", "on")
        return bool(raw)

    def save(self, checked: bool) -> None:
        """Remember a state, if this button's is worth remembering."""
        if self.remembered:
            QSettings().setValue(self.storage_key, bool(checked))


class ButtonBar(QToolBar):
    """A toolbar built from specs, which remembers its toggles.

    Emits `triggered(key, checked)` for whichever button was pressed, so a
    caller dispatches on the key rather than connecting each button by
    hand. `checked` is always False for a button that is not checkable.
    """

    triggered = Signal(str, bool)

    def __init__(self, specs: list[ButtonSpec], parent: QWidget | None = None) -> None:
        super().__init__("Main", parent)
        self.setMovable(False)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._specs: dict[str, ButtonSpec] = {}
        self._actions: dict[str, QAction] = {}

        stretched = False
        for spec in specs:
            if spec.pin_right and not stretched:
                self._add_stretch()
                stretched = True
            action = QAction(spec.icon(), spec.label, self)
            action.setToolTip(spec.tooltip or spec.label)
            action.setStatusTip(spec.status_tip or spec.tooltip or spec.label)
            if spec.shortcut:
                action.setShortcut(QKeySequence(spec.shortcut))
            if spec.checkable:
                action.setCheckable(True)
                action.setChecked(spec.load())
            action.triggered.connect(
                lambda checked=False, key=spec.key: self._on_triggered(key, checked)
            )
            self._specs[spec.key] = spec
            self._actions[spec.key] = action
            self.addAction(action)

    def _add_stretch(self) -> None:
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.addWidget(spacer)

    def _on_triggered(self, key: str, checked: bool) -> None:
        spec = self._specs[key]
        if spec.checkable:
            spec.save(checked)
        self.triggered.emit(key, checked if spec.checkable else False)

    # -- public API --------------------------------------------------------

    def action(self, key: str) -> QAction:
        """Return the action behind one button, for menus and shortcuts."""
        return self._actions[key]

    def button_keys(self) -> list[str]:
        """Every button's key, in the order they sit along the bar."""
        return list(self._actions)

    def is_checked(self, key: str) -> bool:
        """Whether a checkable button is on."""
        return self._actions[key].isChecked()

    def set_checked(self, key: str, checked: bool, *, notify: bool = True) -> None:
        """Turn a checkable button on or off, firing it as if clicked."""
        action = self._actions[key]
        if not action.isCheckable() or action.isChecked() == checked:
            return
        action.setChecked(checked)
        if notify:
            self._on_triggered(key, checked)
        else:
            self._specs[key].save(checked)

    def states(self) -> dict[str, bool]:
        """Every checkable button's state, by key."""
        return {
            key: action.isChecked()
            for key, action in self._actions.items()
            if action.isCheckable()
        }
