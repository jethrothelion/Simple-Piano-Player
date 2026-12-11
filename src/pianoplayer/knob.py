"""Reusable rotary knobs.

Adding a knob should be one `KnobSpec` and one line saying what it drives.
Everything else -- painting, dragging, the wheel, keyboard, reset, the value
readout, persistence -- is handled here once for every knob.

    SPECS = [
        KnobSpec("reverb", "Reverb", settings_key="sound/reverb_percent"),
        KnobSpec("volume", "Volume", default=80),
    ]
    panel = KnobPanel(SPECS)
    panel.value_changed.connect(lambda key, value: ...)

Values are always in the units shown on the dial (0-100 for a percentage);
converting to whatever an engine wants is the caller's job, kept in one
place so the knob itself stays generic.

Any knob can be told to follow the mod wheel, from its own right-click menu.
A knob then has two positions: where it is set, which is what persists and
what dragging changes, and where the wheel has pushed it, which is what it
actually drives. The middle of the wheel means "whatever the knob says", and
either side of that reaches for one end of the knob's travel.
"""

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace

from PySide6.QtCore import QPoint, QRectF, QSettings, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPalette,
    QPen,
    QWheelEvent,
)
from PySide6.QtWidgets import QHBoxLayout, QMenu, QSizePolicy, QWidget

__all__ = ["Knob", "KnobPanel", "KnobSpec", "mod_wheel_amount"]

#: The dial sweeps this many degrees, centred on straight up.
SWEEP_DEGREES = 270.0
START_DEGREES = 225.0  # bottom-left, sweeping clockwise

#: Widget metrics, in pixels.
DIAL_SIZE = 40
KNOB_WIDTH = 66
KNOB_HEIGHT = 74
ARC_WIDTH = 4
POINTER_INNER = 0.30
POINTER_OUTER = 0.86
POINTER_WIDTH = 2

#: A full sweep takes this much vertical drag. Shift divides the rate.
DRAG_PIXELS_FULL_RANGE = 180.0
FINE_DRAG_DIVISOR = 6.0

LABEL_POINT_SIZE = 7.5
VALUE_POINT_SIZE = 7.5

#: The dot marking a knob that follows the mod wheel, in pixels.
MOD_MARK_RADIUS = 2.5

#: Where the set of mod-wheel knobs is remembered.
MOD_WHEEL_SETTINGS_KEY = "knobs/mod_wheel"
MOD_WHEEL_MENU_TEXT = "Follow the mod wheel"

#: Where each knob's learned controller is remembered, as "key=cc,key=cc".
CONTROLLERS_SETTINGS_KEY = "knobs/controllers"
LEARN_MENU_TEXT = "Learn a controller from the keyboard"
STOP_LEARNING_MENU_TEXT = "Stop listening"
LEARNING_LABEL = "move it..."
MIDI_MAX = 127

#: The wheel position that means "leave the knob where it is set". Below it
#: a mapped knob is pulled down towards its minimum, above it pushed up
#: towards its maximum. A mod wheel stays where it is put rather than
#: springing back, so this is a place to rest it, not one it returns to.
MOD_WHEEL_CENTRE = 64

#: How much of a knob's travel one step of the wheel is worth. Above 1 the
#: ends are reached before the wheel runs out, which is what makes a small
#: nudge of the wheel audible: at 2 the extremes are a quarter turn away.
MOD_WHEEL_SENSITIVITY = 2.0


def mod_wheel_amount(value: int) -> float:
    """Turn a mod wheel reading into the push it gives a mapped knob.

    -1 sends the knob to its minimum, 0 leaves it where it is set, and 1
    sends it to its maximum.
    """
    offset = (value - MOD_WHEEL_CENTRE) / MOD_WHEEL_CENTRE
    return max(-1.0, min(1.0, offset * MOD_WHEEL_SENSITIVITY))


def _round_pen(color: QColor, width: float) -> QPen:
    """Return a solid pen with round caps (QPen takes no `cap` keyword)."""
    pen = QPen(color, width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    return pen


@dataclass(frozen=True)
class KnobSpec:
    """Everything that distinguishes one knob from another."""

    key: str
    label: str
    minimum: float = 0.0
    maximum: float = 100.0
    default: float = 25.0
    #: How far the range itself may be moved by the user: as low as the
    #: minimum, and as high as the maximum, could ever usefully be set. Left
    #: out, the range may be narrowed but not widened -- which is right for
    #: any knob whose ends are already as far as what it drives will go.
    hard_minimum: float | None = None
    hard_maximum: float | None = None
    #: Decimal places shown, and the granularity the value snaps to.
    decimals: int = 0
    suffix: str = "%"
    #: Shown instead of "0%" when the knob is at its minimum, e.g. "off".
    zero_text: str | None = None
    #: Where the filled arc grows from. Defaults to the minimum; set it to
    #: the centre on a knob that runs either side of one, so the fill reads
    #: as "this far off centre" rather than "this much of the way up".
    origin: float | None = None
    #: Pin this knob to the right-hand end of the panel instead of packing it
    #: in from the left. The panel's empty space goes before the first knob
    #: that asks, so a group of them stays together against the edge.
    pin_right: bool = False
    tooltip: str = ""
    #: The limits and the fine print: what the ends of the range mean, when
    #: a change takes hold, what it costs. Too long for the knob's own
    #: tooltip; the knob values window shows it beside the number.
    detail: str = ""
    #: Where the value is remembered. Defaults to "knobs/<key>".
    settings_key: str | None = None
    #: Optional override for the readout, given the value.
    formatter: Callable[[float], str] | None = field(default=None, compare=False)

    @property
    def storage_key(self) -> str:
        """The QSettings key this knob persists to."""
        return self.settings_key or f"knobs/{self.key}"

    def clamp(self, value: float) -> float:
        """Constrain a value to the knob's range and granularity."""
        return round(min(self.maximum, max(self.minimum, float(value))), self.decimals)

    @property
    def lowest(self) -> float:
        """The lowest the user may set this knob's minimum."""
        return self.minimum if self.hard_minimum is None else self.hard_minimum

    @property
    def highest(self) -> float:
        """The highest the user may set this knob's maximum."""
        return self.maximum if self.hard_maximum is None else self.hard_maximum

    @property
    def range_key(self) -> str:
        """The QSettings key a range of the user's own is remembered under."""
        return f"{self.storage_key}_range"

    def with_range(self, minimum: float, maximum: float) -> "KnobSpec":
        """Return this knob over another range, kept inside what is allowed.

        The ends are held within the hard limits and at least a step apart,
        and the default is brought inside them, so that "reset" still means
        something on a knob whose range no longer includes where it began.
        """
        low = min(self.highest - self.step, max(self.lowest, float(minimum)))
        high = min(self.highest, max(low + self.step, float(maximum)))
        low, high = round(low, self.decimals), round(high, self.decimals)
        return replace(
            self,
            minimum=low,
            maximum=high,
            default=min(high, max(low, self.default)),
            hard_minimum=self.lowest,
            hard_maximum=self.highest,
        )

    def load_range(self) -> tuple[float, float] | None:
        """Read the user's own range, None if they have not set one."""
        low, separator, high = str(
            QSettings().value(self.range_key, "") or ""
        ).partition(",")
        try:
            return (float(low), float(high)) if separator else None
        except ValueError:
            return None

    def save_range(self, minimum: float, maximum: float) -> None:
        """Remember a range. One that is the knob's own is forgotten instead."""
        if (minimum, maximum) == (self.minimum, self.maximum):
            QSettings().remove(self.range_key)
        else:
            QSettings().setValue(self.range_key, f"{minimum:g},{maximum:g}")

    @property
    def step(self) -> float:
        """The smallest change the knob can make: one in its last decimal."""
        return float(10.0**-self.decimals)

    def limits(self) -> str:
        """Say the knob's range, step and default: the number, and its meaning.

        The number is what is typed and the meaning is what the dial shows.
        On most knobs they are the same thing with a unit on, but not all:
        Attack is typed as 0 to 100 and means "instant" to two seconds.
        """

        def number(value: float) -> str:
            return f"{value:.{self.decimals}f}"

        return (
            f"The number runs from {number(self.minimum)} to "
            f"{number(self.maximum)} in steps of {self.step:g}, which is "
            f"{self.format(self.minimum)} to {self.format(self.maximum)}. "
            f"Default: {number(self.default)} ({self.format(self.default)})."
        )

    def format(self, value: float) -> str:
        """Render a value the way this knob displays it."""
        if self.formatter is not None:
            return self.formatter(value)
        if self.zero_text is not None and value <= self.minimum:
            return self.zero_text
        return f"{value:.{self.decimals}f}{self.suffix}"

    def load(self) -> float:
        """Read the remembered value, falling back to the default."""
        raw = QSettings().value(self.storage_key, self.default)
        try:
            return self.clamp(float(raw))
        except (TypeError, ValueError):
            return self.default

    def save(self, value: float) -> None:
        """Remember a value.

        Whole numbers are stored as ints, so settings read back with `int()`
        elsewhere still parse.
        """
        QSettings().setValue(
            self.storage_key, int(value) if self.decimals == 0 else float(value)
        )


class Knob(QWidget):
    """One rotary control.

    Drag up or down to turn it, hold Shift for fine control, use the wheel or
    the arrow keys, and double-click to return it to its default.
    """

    value_changed = Signal(float)
    mod_wheel_changed = Signal(bool)
    #: The learned controller changed: the new CC number, or None.
    controller_changed = Signal(object)
    #: The knob wants the next controller the keyboard sends.
    learn_requested = Signal()
    #: A reset put the knob at its default, but the mod wheel is pushing it
    #: somewhere else, so nothing was seen to happen.
    reset_held = Signal()

    def __init__(self, spec: KnobSpec, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.spec = spec
        #: The knob as it was specified. `spec` is this over whatever range
        #: the user has set, and is this exactly until they set one.
        self.original_spec = spec
        self._base = spec.clamp(spec.default)
        self._modulation = 0.0
        self._offset = 0.0
        self._mod_wheel = False
        self._controller: int | None = None
        self._learning = False
        self._drag_origin: QPoint | None = None
        self._drag_start_value = self._base
        self._wheel_notches = 0.0

        self.setFixedSize(KNOB_WIDTH, KNOB_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.SizeVerCursor)
        if spec.tooltip:
            self.setToolTip(spec.tooltip)

    # -- value -------------------------------------------------------------

    @property
    def value(self) -> float:
        """What the knob is driving: where it is set, plus the mod wheel.

        The wheel reaches for whichever end it is pushed towards, so how far
        a given push moves the knob depends on how much room there is that
        way -- the ends stay the ends wherever the knob itself is set.
        """
        return self.spec.clamp(self.unbounded_value)

    @property
    def unbounded_value(self) -> float:
        """What the knob would be driving if the dial had no ends.

        The same as `value` until an offset carries it past one of them:
        the dial stops there, and this goes on, for whatever the knob
        drives that can follow it further than the dial can show.
        """
        reach = self.spec.maximum if self._modulation >= 0 else self.spec.minimum
        pushed = self.spec.clamp(
            self._base + (reach - self._base) * abs(self._modulation)
        )
        return pushed + self._offset

    @property
    def offset(self) -> float:
        """How far the knob is being carried from where it is set."""
        return self._offset

    def set_offset(self, offset: float, *, notify: bool = True) -> None:
        """Carry the knob this far from where it is set, in its own units.

        Unlike the mod wheel's push, which reaches for an end of the range
        and never passes it, an offset is a plain distance: the pitch wheel
        bends as far from a knob set high as from one set at rest. It is no
        part of where the knob is set, so it is neither saved nor reset.
        """
        offset = float(offset)
        if offset == self._offset:
            return
        before = self.value
        self._offset = offset
        self.update()
        if notify and self.value != before:
            self.value_changed.emit(self.value)

    @property
    def base_value(self) -> float:
        """Where the knob itself is set, before any mod wheel on top."""
        return self._base

    def set_value(self, value: float, *, notify: bool = True) -> None:
        """Set where the knob is, clamped. Emits only on a real change."""
        clamped = self.spec.clamp(value)
        if clamped == self._base:
            return
        self._base = clamped
        self.update()
        if notify:
            # Always, even when the wheel is holding the driven value still:
            # the caller persists what the knob is set to.
            self.value_changed.emit(self.value)

    def reset(self) -> None:
        """Return to the knob's default.

        Only where it is set: the wheel's push stays on top, and a knob it
        is still holding off the default says so with `reset_held`.
        """
        self.set_value(self.spec.default)
        if self.value != self.spec.default:
            self.reset_held.emit()

    def set_range(self, minimum: float, maximum: float, *, notify: bool = True) -> None:
        """Run the knob over another range, moving it if it is now outside.

        The dial, the mod wheel and a learned controller all travel the
        range, so a narrower one gives each of them finer control over what
        is left. Asked for more than the knob's hard limits, it stops there.
        """
        driven = self.value
        self.spec = self.original_spec.with_range(minimum, maximum)
        held = self.spec.clamp(self._base)
        moved = held != self._base
        self._base = held
        self.update()
        # The wheel reaches for the ends of the range, so with it pushed a
        # new range can move what the knob drives without moving the knob.
        if notify and (moved or self.value != driven):
            self.value_changed.emit(self.value)

    # -- the mod wheel -----------------------------------------------------

    @property
    def mod_wheel(self) -> bool:
        """Whether this knob follows the mod wheel."""
        return self._mod_wheel

    def set_mod_wheel(self, follow: bool, *, notify: bool = True) -> None:
        """Start or stop following the wheel. Unmapping drops back to the knob."""
        follow = bool(follow)
        if follow == self._mod_wheel:
            return
        self._mod_wheel = follow
        if not follow:
            self.set_modulation(0.0, notify=notify)
        self.update()
        if notify:
            self.mod_wheel_changed.emit(follow)

    def set_modulation(self, amount: float, *, notify: bool = True) -> None:
        """Push the knob away from where it is set, -1 to 1.

        -1 takes it to its minimum, 0 leaves it alone, 1 takes it to its
        maximum. A knob that is not following the wheel stays where it is
        set, so the mapping is the only thing that decides whether the wheel
        is heard.
        """
        amount = min(1.0, max(-1.0, float(amount))) if self._mod_wheel else 0.0
        if amount == self._modulation:
            return
        before = self.value
        self._modulation = amount
        self.update()
        if notify and self.value != before:
            self.value_changed.emit(self.value)

    # -- a learned controller ----------------------------------------------

    @property
    def controller(self) -> int | None:
        """The MIDI controller this knob is remote-controlled by, if any.

        Unlike the mod wheel, which pushes the knob around where it is set,
        a learned controller *is* the knob: a slider on the keyboard at the
        bottom means the minimum and at the top the maximum, so the hardware
        and the picture always agree.
        """
        return self._controller

    def set_controller(self, controller: int | None, *, notify: bool = True) -> None:
        """Remote-control this knob from a controller, or stop (None)."""
        controller = None if controller is None else int(controller)
        if controller == self._controller and not self._learning:
            return
        self._controller = controller
        self._learning = False
        self._refresh_tooltip()
        self.update()
        if notify:
            self.controller_changed.emit(controller)

    def apply_controller(self, value: int) -> None:
        """Move the knob to where a controller reading puts it."""
        span = self.spec.maximum - self.spec.minimum
        self.set_value(self.spec.minimum + span * value / MIDI_MAX)

    @property
    def learning(self) -> bool:
        """Whether this knob is waiting for the keyboard to send a controller."""
        return self._learning

    def begin_learning(self) -> None:
        """Wait for the next controller the keyboard sends, and map to it."""
        if self._learning:
            return
        self._learning = True
        self.update()
        self.learn_requested.emit()

    def stop_learning(self) -> None:
        """Give up waiting, keeping whatever mapping there was."""
        if not self._learning:
            return
        self._learning = False
        self.update()

    def _refresh_tooltip(self) -> None:
        text = self.spec.tooltip
        if self._controller is not None:
            text = f"{text}\n\nFollowing controller {self._controller}.".strip()
        self.setToolTip(text)

    def menu(self) -> QMenu:
        """Build this knob's right-click menu, wired to what it does."""
        menu = QMenu(self)
        follow = menu.addAction(MOD_WHEEL_MENU_TEXT)
        follow.setCheckable(True)
        follow.setChecked(self._mod_wheel)
        follow.toggled.connect(self.set_mod_wheel)

        if self._learning:
            menu.addAction(STOP_LEARNING_MENU_TEXT).triggered.connect(
                self.stop_learning
            )
        else:
            menu.addAction(LEARN_MENU_TEXT).triggered.connect(self.begin_learning)
        if self._controller is not None:
            menu.addAction(
                f"Stop following controller {self._controller}"
            ).triggered.connect(lambda: self.set_controller(None))

        menu.addSeparator()
        menu.addAction("Reset to default").triggered.connect(self.reset)
        return menu

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # noqa: N802 (Qt override)
        """Offer the mod wheel mapping, and a way back to the default."""
        self.menu().exec(event.globalPos())

    def _fraction_of(self, value: float) -> float:
        """Where a value sits along the sweep, 0 at the start and 1 at the end."""
        span = self.spec.maximum - self.spec.minimum
        if span <= 0:
            return 0.0
        return (value - self.spec.minimum) / span

    @property
    def _fraction(self) -> float:
        return self._fraction_of(self.value)

    @property
    def _origin_fraction(self) -> float:
        origin = self.spec.origin
        return 0.0 if origin is None else self._fraction_of(self.spec.clamp(origin))

    # -- interaction -------------------------------------------------------

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt override)
        """Begin dragging."""
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._drag_origin = event.position().toPoint()
        self._drag_start_value = self._base
        self.setFocus(Qt.FocusReason.MouseFocusReason)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt override)
        """Turn the knob by how far the pointer has moved vertically."""
        if self._drag_origin is None:
            return
        moved = self._drag_origin.y() - event.position().toPoint().y()
        span = self.spec.maximum - self.spec.minimum
        rate = span / DRAG_PIXELS_FULL_RANGE
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            rate /= FINE_DRAG_DIVISOR
        self.set_value(self._drag_start_value + moved * rate)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt override)
        """Finish dragging."""
        del event
        self._drag_origin = None

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt override)
        """Reset to the default."""
        if event.button() == Qt.MouseButton.LeftButton:
            self.reset()

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802 (Qt override)
        """Turn the knob one step per wheel detent.

        A trackpad, or a wheel that spins freely, reports fractions of a
        detent; those are banked until they add up to a whole one, so the
        knob moves on any device rather than only on a clicky mouse.
        """
        self._wheel_notches += event.angleDelta().y() / 120.0
        notches = math.trunc(self._wheel_notches)
        if notches:
            self._wheel_notches -= notches
            self.set_value(self._base + notches * self.spec.step)
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt override)
        """Support the arrow keys, Home, End and Backspace."""
        step = self.spec.step
        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Right):
            self.set_value(self._base + step)
        elif key in (Qt.Key.Key_Down, Qt.Key.Key_Left):
            self.set_value(self._base - step)
        elif key == Qt.Key.Key_Home:
            self.set_value(self.spec.minimum)
        elif key == Qt.Key.Key_End:
            self.set_value(self.spec.maximum)
        elif key == Qt.Key.Key_Backspace:
            self.reset()
        else:
            super().keyPressEvent(event)

    # -- painting ----------------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 (Qt override)
        """Draw the label, the dial and the value."""
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()

        self._paint_text(painter, palette)
        self._paint_dial(painter, palette)

    def _paint_text(self, painter: QPainter, palette: QPalette) -> None:
        text_color = palette.color(QPalette.ColorRole.WindowText)
        muted = QColor(text_color)
        muted.setAlphaF(0.65)

        accent = palette.color(QPalette.ColorRole.Highlight)
        font = QFont(self.font())
        font.setPointSizeF(LABEL_POINT_SIZE)
        painter.setFont(font)
        # While listening for a controller the label itself says so, in the
        # accent colour, so the one knob waiting is obvious across the strip.
        painter.setPen(accent if self._learning else muted)
        painter.drawText(
            QRectF(0, 0, self.width(), 12),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
            LEARNING_LABEL if self._learning else self.spec.label,
        )

        # Markers beside the label: a filled dot answers to the mod wheel, a
        # ring to a learned controller. Both can be on at once.
        mark_x = self.width() - MOD_MARK_RADIUS * 2
        if self._mod_wheel:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawEllipse(
                QPoint(round(mark_x), 6), MOD_MARK_RADIUS, MOD_MARK_RADIUS
            )
            painter.setBrush(Qt.BrushStyle.NoBrush)
            mark_x -= MOD_MARK_RADIUS * 3
        if self._controller is not None:
            painter.setPen(QPen(accent, 1.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(
                QPoint(round(mark_x), 6), MOD_MARK_RADIUS, MOD_MARK_RADIUS
            )

        font.setPointSizeF(VALUE_POINT_SIZE)
        painter.setFont(font)
        painter.setPen(text_color)
        painter.drawText(
            QRectF(0, self.height() - 14, self.width(), 14),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
            self.spec.format(self.value),
        )

    def _paint_tick(
        self, painter: QPainter, centre: QPoint, radius: float, color: QColor
    ) -> None:
        """Mark where the knob is set, under whatever the wheel has added."""
        angle = math.radians(
            START_DEGREES - SWEEP_DEGREES * self._fraction_of(self._base)
        )
        painter.setPen(_round_pen(color, POINTER_WIDTH))
        painter.drawLine(
            centre
            + QPoint(
                round(math.cos(angle) * radius * POINTER_OUTER),
                round(-math.sin(angle) * radius * POINTER_OUTER),
            ),
            centre
            + QPoint(
                round(math.cos(angle) * radius),
                round(-math.sin(angle) * radius),
            ),
        )

    def _paint_dial(self, painter: QPainter, palette: QPalette) -> None:
        dial = QRectF(
            (self.width() - DIAL_SIZE) / 2, 13, DIAL_SIZE, DIAL_SIZE
        ).adjusted(ARC_WIDTH / 2, ARC_WIDTH / 2, -ARC_WIDTH / 2, -ARC_WIDTH / 2)

        track = palette.color(QPalette.ColorRole.Mid)
        accent = palette.color(QPalette.ColorRole.Highlight)
        if self.hasFocus():
            accent = accent.lighter(115)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(_round_pen(track, ARC_WIDTH))
        painter.drawArc(dial, int(START_DEGREES * 16), int(-SWEEP_DEGREES * 16))

        origin = self._origin_fraction
        if self._fraction != origin:
            painter.setPen(_round_pen(accent, ARC_WIDTH))
            painter.drawArc(
                dial,
                int((START_DEGREES - SWEEP_DEGREES * origin) * 16),
                int(-SWEEP_DEGREES * (self._fraction - origin) * 16),
            )

        centre = dial.center()
        radius = dial.width() / 2

        if self._modulation != 0:
            # A faint tick showing where the knob itself is set, so the part
            # the wheel is adding can be seen at a glance.
            self._paint_tick(painter, centre, radius, track.darker(140))

        # The pointer, drawn from the dial's centre out towards the arc.
        angle = math.radians(START_DEGREES - SWEEP_DEGREES * self._fraction)
        painter.setPen(
            _round_pen(palette.color(QPalette.ColorRole.WindowText), POINTER_WIDTH)
        )
        painter.drawLine(
            centre
            + QPoint(
                round(math.cos(angle) * radius * POINTER_INNER),
                round(-math.sin(angle) * radius * POINTER_INNER),
            ),
            centre
            + QPoint(
                round(math.cos(angle) * radius * POINTER_OUTER),
                round(-math.sin(angle) * radius * POINTER_OUTER),
            ),
        )


def _load_mod_wheel() -> set[str]:
    """Return the knob keys remembered as following the mod wheel."""
    stored = str(QSettings().value(MOD_WHEEL_SETTINGS_KEY, "") or "")
    return {key for key in stored.split(",") if key}


def _save_mod_wheel(keys: set[str]) -> None:
    """Remember which knobs follow the mod wheel.

    Stored as one comma-separated string rather than a list, because
    QSettings reads a one-item list back as a bare string on some backends.
    """
    QSettings().setValue(MOD_WHEEL_SETTINGS_KEY, ",".join(sorted(keys)))


def _load_controllers() -> dict[str, int]:
    """Return the remembered knob-to-controller mapping."""
    stored = str(QSettings().value(CONTROLLERS_SETTINGS_KEY, "") or "")
    mapping: dict[str, int] = {}
    for entry in stored.split(","):
        key, _, number = entry.partition("=")
        if key and number.isdigit():
            mapping[key] = int(number)
    return mapping


def _save_controllers(mapping: dict[str, int]) -> None:
    """Remember which controller drives which knob."""
    QSettings().setValue(
        CONTROLLERS_SETTINGS_KEY,
        ",".join(f"{key}={cc}" for key, cc in sorted(mapping.items())),
    )


class KnobPanel(QWidget):
    """A row of knobs built from specs, which remembers their values.

    Emits `value_changed(key, value)` for whichever knob moved, so a caller
    dispatches on the key rather than connecting each knob by hand.

    Also owns the mod wheel: which knobs follow it is remembered between
    runs, and `set_modulation` moves all of them at once. And owns the
    keyboard's other controllers: any knob can learn one from its menu, the
    mapping is remembered, and `control_change` routes each reading to the
    knobs that asked for it.
    """

    value_changed = Signal(str, float)
    mod_wheel_changed = Signal(str, bool)
    controller_changed = Signal(str, object)
    #: A knob's range was changed, by key.
    range_changed = Signal(str)
    #: A knob was reset but the mod wheel still holds it elsewhere, by key.
    reset_held = Signal(str)

    def __init__(self, specs: list[KnobSpec], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._knobs: dict[str, Knob] = {}
        self._saved: dict[str, float] = {}

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(4)
        following = _load_mod_wheel()
        controllers = _load_controllers()
        stretched = False
        for spec in specs:
            if spec.pin_right and not stretched:
                layout.addStretch()
                stretched = True
            knob = Knob(spec)
            custom = spec.load_range()
            if custom is not None:
                knob.set_range(*custom, notify=False)
            knob.set_value(spec.load(), notify=False)
            knob.set_mod_wheel(spec.key in following, notify=False)
            knob.set_controller(controllers.get(spec.key), notify=False)
            self._saved[spec.key] = knob.base_value
            knob.value_changed.connect(
                lambda value, key=spec.key: self._on_changed(key, value)
            )
            knob.mod_wheel_changed.connect(
                lambda follow, key=spec.key: self._on_mod_wheel(key, follow)
            )
            knob.controller_changed.connect(
                lambda cc, key=spec.key: self._on_controller(key, cc)
            )
            knob.learn_requested.connect(
                lambda key=spec.key: self._on_learn_requested(key)
            )
            knob.reset_held.connect(lambda key=spec.key: self.reset_held.emit(key))
            self._knobs[spec.key] = knob
            layout.addWidget(knob)
        if not stretched:
            layout.addStretch()

    def _on_changed(self, key: str, value: float) -> None:
        knob = self._knobs[key]
        # What persists is where the knob is set; the wheel is a live push on
        # top of it, and putting the wheel down should not rewrite the knob.
        if knob.base_value != self._saved.get(key):
            self._saved[key] = knob.base_value
            knob.spec.save(knob.base_value)
        self.value_changed.emit(key, value)

    def _on_mod_wheel(self, key: str, follow: bool) -> None:
        _save_mod_wheel({name for name, knob in self._knobs.items() if knob.mod_wheel})
        self.mod_wheel_changed.emit(key, follow)

    def _on_controller(self, key: str, controller: int | None) -> None:
        _save_controllers(self.controllers)
        self.controller_changed.emit(key, controller)

    def _on_learn_requested(self, key: str) -> None:
        # One knob listens at a time, or the next slider move would map to
        # several and the player would not know which.
        for other, knob in self._knobs.items():
            if other != key:
                knob.stop_learning()

    @property
    def learning_key(self) -> str | None:
        """The knob waiting to learn a controller, if any."""
        for key, knob in self._knobs.items():
            if knob.learning:
                return key
        return None

    @property
    def controllers(self) -> dict[str, int]:
        """Which controller drives which knob, by knob key."""
        return {
            key: knob.controller
            for key, knob in self._knobs.items()
            if knob.controller is not None
        }

    def set_controller(self, key: str, controller: int | None) -> None:
        """Map or unmap one knob from a controller, as the menu does."""
        self._knobs[key].set_controller(controller)

    def control_change(self, controller: int, value: int) -> bool:
        """Route a controller reading to the knobs that want it.

        A knob that is learning takes it first, and is mapped to it from
        then on; otherwise every knob mapped to the controller moves.
        Returns whether any knob took it.
        """
        learning = self.learning_key
        if learning is not None:
            self._knobs[learning].set_controller(controller)
            self._knobs[learning].apply_controller(value)
            return True
        taken = False
        for knob in self._knobs.values():
            if knob.controller == controller:
                knob.apply_controller(value)
                taken = True
        return taken

    def set_modulation(self, amount: float) -> None:
        """Move every knob that follows the mod wheel, -1 down to 1 up."""
        for knob in self._knobs.values():
            if knob.mod_wheel:
                knob.set_modulation(amount)

    @property
    def mod_wheel_keys(self) -> set[str]:
        """The knobs currently following the mod wheel."""
        return {key for key, knob in self._knobs.items() if knob.mod_wheel}

    def set_mod_wheel(self, key: str, follow: bool) -> None:
        """Map or unmap one knob from the mod wheel, as the menu does."""
        self._knobs[key].set_mod_wheel(follow)

    def specs(self) -> list[KnobSpec]:
        """Every knob's spec, in the order they sit along the panel."""
        return [knob.spec for knob in self._knobs.values()]

    def knob(self, key: str) -> Knob:
        """Return one knob by key."""
        return self._knobs[key]

    def value(self, key: str) -> float:
        """Return one knob's value."""
        return self._knobs[key].value

    def set_value(self, key: str, value: float, *, notify: bool = True) -> None:
        """Set one knob's value, saving it as if the user had turned it."""
        knob = self._knobs[key]
        knob.set_value(value, notify=notify)
        if not notify:
            self._saved[key] = knob.base_value
            knob.spec.save(knob.base_value)

    def values(self) -> dict[str, float]:
        """Return every knob's value, keyed by spec key."""
        return {key: knob.value for key, knob in self._knobs.items()}

    def base_values(self) -> dict[str, float]:
        """Return where every knob is set, without the mod wheel's push.

        What a preset keeps: the wheel is wherever the player's hand left
        it, and is no part of how the knobs were set up.
        """
        return {key: knob.base_value for key, knob in self._knobs.items()}

    def apply_values(self, values: Mapping[str, float]) -> None:
        """Turn each knob named to the value given, as if by hand.

        Each one that moves is saved and announced like any other turn. A
        key with no knob is ignored and a knob with no key is left alone,
        so a preset from before a knob existed still loads.
        """
        for key, value in values.items():
            knob = self._knobs.get(key)
            if knob is not None:
                knob.set_value(value)

    def set_range(self, key: str, minimum: float, maximum: float) -> None:
        """Run one knob over another range, and remember it.

        A knob left outside its new range is brought to the nearest end,
        and that is saved and announced like any other move.
        """
        knob = self._knobs[key]
        before = (knob.spec.minimum, knob.spec.maximum)
        knob.set_range(minimum, maximum)
        now = (knob.spec.minimum, knob.spec.maximum)
        knob.original_spec.save_range(*now)
        if now != before:
            self.range_changed.emit(key)

    def reset_ranges(self) -> None:
        """Give every knob back the range it was specified with."""
        for key, knob in self._knobs.items():
            original = knob.original_spec
            self.set_range(key, original.minimum, original.maximum)

    def reset_all(self) -> None:
        """Return every knob to its default.

        Only where they are set: which knobs follow the mod wheel or a
        controller is wiring, not a setting, and stays as it is.
        """
        for knob in self._knobs.values():
            knob.reset()

    def reload(self) -> None:
        """Re-read every knob from settings, without emitting changes."""
        following = _load_mod_wheel()
        controllers = _load_controllers()
        for key, knob in self._knobs.items():
            original = knob.original_spec
            custom = original.load_range() or (original.minimum, original.maximum)
            knob.set_range(*custom, notify=False)
            knob.set_value(knob.spec.load(), notify=False)
            knob.set_mod_wheel(key in following, notify=False)
            knob.set_controller(controllers.get(key), notify=False)
            self._saved[key] = knob.base_value
