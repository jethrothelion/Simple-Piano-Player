"""The lane above the keyboard, where every held note grows into a bar.

Press a key and a bar rises out of it; it keeps growing for as long as the
key is down, then lets go of the keyboard and climbs off the top. What is
on screen is only ever a few dozen bars, so each one is kept as a note, a
column and two timestamps, and its rectangle is worked out from the clock
at paint time. Nothing is stored per pixel and nothing is copied per frame;
the frame is a background fill and one `drawRects` call per bar colour.

The lane paints only while there is something to move. Its timer starts on
the first note and stops once the last bar has climbed out of view, so a
window with nothing playing costs nothing at all.

Everything the user can change about it -- which way bars go, how fast,
what colour, and the extras drawn over them -- comes in as a
`NoteLaneSettings`. Each extra is one more draw call per frame at most,
and off by default.
"""

from collections import deque
from collections.abc import Iterable, Iterator
from time import perf_counter

from PySide6.QtCore import QLineF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QHideEvent,
    QLinearGradient,
    QPainter,
    QPaintEvent,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from pianoplayer.piano_roll import PianoRollWidget
from pianoplayer.settings import NoteLaneSettings

__all__ = ["NoteLaneWidget"]

#: Frame time while anything is moving; roughly a 60 Hz screen's.
FRAME_INTERVAL_MS = 16

MIN_HEIGHT = 120
MIN_WIDTH = 320

#: Black-key bars are darkened the way the keys are when they light up.
BLACK_KEY_DARKEN = 135

#: Velocity shading draws bars in this many strengths, so a busy passage is
#: still only a handful of `drawRects` calls rather than one per bar.
VELOCITY_LEVELS = 4
#: The faintest level keeps this much of the bar colour over the background.
FAINTEST_STRENGTH = 0.35

#: How much of the lane's far end the fade-out covers.
FADE_FRACTION = 0.3

#: Second markers are the background, lightened by this.
MARKER_LIGHTEN = 145

#: Note names need a bar at least this wide and this tall to fit.
NAME_MIN_WIDTH = 12.0
NAME_MIN_HEIGHT = 12.0
NAME_COLOR = QColor("#ffffff")


class Bar:
    """One note's run: where it is drawn, and when it began and ended.

    A slotted class rather than a dataclass because a bar is touched once
    per frame and there may be dozens; attribute access is the whole cost.
    """

    __slots__ = (
        "end",
        "is_black",
        "label",
        "left",
        "level",
        "note",
        "span",
        "start",
        "width",
        "x",
    )

    def __init__(
        self,
        note: int,
        x: float,
        width: float,
        is_black: bool,
        start: float,
        level: int,
        label: str,
    ) -> None:
        self.note = note
        self.x = x
        self.width = width
        #: The column in whole pixels, with the gap taken off: settled once
        #: rather than every frame, and settled so bars never shimmer.
        self.left = 0
        self.span = 0
        self.is_black = is_black
        self.start = start
        #: Which velocity shade it draws in, 0 faintest.
        self.level = level
        #: What it was called when struck; the octave knob may move since.
        self.label = label
        #: When the key was let go; None for as long as it is held.
        self.end: float | None = None


#: A colour key: whether the bar is a black key's, and its velocity level.
BrushKey = tuple[bool, int]


class NoteLaneWidget(QWidget):
    """A scrolling record of what the keyboard beneath it is holding.

    The lane follows the keyboard widget rather than the MIDI port: whatever
    lights a key -- the device, the typing keyboard, the mouse -- lights it
    through `PianoRollWidget.note_on`, so its `note_lit` and `note_dimmed`
    are the one place to listen. Bars sit in line with their keys, and
    unless told otherwise take their colour from the setting the keys light
    up in.
    """

    def __init__(
        self,
        roll: PianoRollWidget,
        settings: NoteLaneSettings | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._roll = roll
        self._settings = settings or NoteLaneSettings()
        #: note -> its bar, for every key currently down.
        self._held: dict[int, Bar] = {}
        #: Released bars, oldest release first, so the ones that have
        #: travelled out of view are always at the front.
        self._done: deque[Bar] = deque()
        self._brushes: dict[BrushKey, QColor] = {}
        self._background = QColor()
        self._marker_color = QColor()
        self._fade: QLinearGradient | None = None

        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)

        self.setMinimumSize(MIN_WIDTH, MIN_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        # Every frame paints the whole lane, so Qt need not clear it first.
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)

        self._follow_keyboard()
        roll.note_lit.connect(self.note_on)
        roll.note_dimmed.connect(self.note_off)
        roll.layout_changed.connect(self._follow_keyboard)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        """Ask for the least lane worth having; the layout gives the rest."""
        return QSize(MIN_WIDTH, MIN_HEIGHT)

    # -- public API --------------------------------------------------------

    @property
    def settings(self) -> NoteLaneSettings:
        """The settings the lane is drawing by."""
        return self._settings

    def apply_settings(self, settings: NoteLaneSettings) -> None:
        """Adopt new settings and redraw.

        Bars already on screen keep going under the new rules: a change of
        speed or direction moves them, a change of colour recolours them.
        Turning the lane off lets go of them all, so turning it back on
        starts clean rather than with a pile of stale bars.
        """
        self._settings = settings
        if not settings.enabled:
            self.clear()
        self._follow_keyboard()

    @property
    def held_notes(self) -> list[int]:
        """The notes whose bars are still growing, lowest first."""
        return sorted(self._held)

    @property
    def scrolling(self) -> bool:
        """Whether anything is on screen to move."""
        return bool(self._held or self._done)

    def note_on(self, note: int, velocity: int = 64) -> None:
        """Start a bar from this note's key."""
        if not self._settings.enabled:
            return
        span = self._roll.key_span(note)
        if span is None:
            return
        now = perf_counter()
        # A key struck again before it was let go ends the bar it had.
        self.note_off(note, now)
        x, width, is_black = span
        level = _velocity_level(velocity) if self._settings.shade_by_velocity else 0
        label = self._roll.note_label(note) if self._settings.note_names else ""
        bar = Bar(note, x, width, is_black, now, level, label)
        self._fit_column(bar)
        self._held[note] = bar
        self._wake()

    def note_off(self, note: int, now: float | None = None) -> None:
        """Let this note's bar go, to travel on on its own."""
        bar = self._held.pop(note, None)
        if bar is None:
            return
        bar.end = perf_counter() if now is None else now
        self._done.append(bar)
        # Pruned here as well as per frame, so a hidden lane -- whose timer
        # is stopped -- keeps only the bars that would still be in view.
        self._prune(bar.end)
        self._wake()

    def clear(self) -> None:
        """Forget every bar, held or travelling."""
        self._held.clear()
        self._done.clear()
        self.update()

    # -- following the keyboard and the settings ---------------------------

    def _follow_keyboard(self) -> None:
        """Take the keyboard's key positions and colour, and the settings.

        Fired on a resize, a change of key range or of settings, so it is
        allowed to walk every bar. One whose key is no longer shown is
        dropped.
        """
        settings = self._settings
        bar_color = QColor(settings.bar_color or self._roll.settings.highlight_color)
        self._background = QColor(settings.background_color)
        self._marker_color = self._background.lighter(MARKER_LIGHTEN)
        self._brushes = {}
        for is_black in (False, True):
            full = bar_color.darker(BLACK_KEY_DARKEN) if is_black else bar_color
            levels = VELOCITY_LEVELS if settings.shade_by_velocity else 1
            for level in range(levels):
                strength = 1.0
                if levels > 1:
                    strength = FAINTEST_STRENGTH + (1.0 - FAINTEST_STRENGTH) * (
                        level / (levels - 1)
                    )
                self._brushes[is_black, level] = _blend(
                    self._background, full, strength
                )
        self._rebuild_fade()

        self._held = {bar.note: bar for bar in self._refit(self._held.values())}
        self._done = deque(self._refit(self._done))
        self.update()

    def _refit(self, bars: Iterable[Bar]) -> Iterator[Bar]:
        """Move each bar onto its key's current column, dropping the keyless.

        Shading and names are settled when a bar is struck. A bar from before
        shading was switched on stays at level 0, which is the faintest step;
        one struck while it was on is brought back to level 0 when it is
        switched off, because the fainter brushes no longer exist.
        """
        shaded = self._settings.shade_by_velocity
        for bar in bars:
            span = self._roll.key_span(bar.note)
            if span is not None:
                bar.x, bar.width, bar.is_black = span
                if not shaded:
                    bar.level = 0
                self._fit_column(bar)
                yield bar

    def _fit_column(self, bar: Bar) -> None:
        """Settle a bar's column on whole pixels, the gap taken off each side."""
        inset = self._settings.bar_gap / 2.0
        bar.left = round(bar.x + inset)
        bar.span = max(1, round(bar.x + bar.width - inset) - bar.left)

    def _rebuild_fade(self) -> None:
        """Lay the fade-out gradient over the far end, for this size."""
        if not self._settings.fade_out:
            self._fade = None
            return
        height = float(self.height())
        depth = height * FADE_FRACTION
        clear = QColor(self._background)
        clear.setAlpha(0)
        if self._settings.direction == "up":
            gradient = QLinearGradient(0.0, depth, 0.0, 0.0)
        else:
            gradient = QLinearGradient(0.0, height - depth, 0.0, height)
        gradient.setColorAt(0.0, clear)
        gradient.setColorAt(1.0, self._background)
        self._fade = gradient

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 (Qt override)
        """Refit the fade to the new height."""
        super().resizeEvent(event)
        self._rebuild_fade()

    # -- animation ---------------------------------------------------------

    def _wake(self) -> None:
        """Start painting frames, if the lane is on screen to paint them."""
        if not self._timer.isActive() and self.isVisible():
            self._timer.start()
        self.update()

    def _prune(self, now: float) -> None:
        """Drop released bars that have travelled clear of the lane."""
        gone_after = self.height() / self._settings.speed
        done = self._done
        while done and now - done[0].end >= gone_after:
            done.popleft()

    def _tick(self) -> None:
        """Advance a frame, and stop once there is nothing left to move."""
        self._prune(perf_counter())
        self.update()
        if not self._held and not self._done:
            self._timer.stop()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 (Qt override)
        """Resume any motion that was paused while the lane was hidden."""
        super().showEvent(event)
        if self._held or self._done:
            self._timer.start()

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 (Qt override)
        """Stop painting frames nobody can see."""
        super().hideEvent(event)
        self._timer.stop()

    # -- painting ----------------------------------------------------------

    def _rects(
        self, now: float, height: float
    ) -> dict[BrushKey, list[tuple[QRectF, Bar]]]:
        """Every bar's rectangle at this instant, grouped by the brush it takes.

        The edge nearest the keys is the present. A bar's near end is
        however long ago it ended -- or the present, while held -- and its
        far end however long ago it began, each scaled by the speed. A held
        bar that has outgrown the lane is clamped rather than drawn off into
        space. Groups come out white keys' first, so black keys' bars paint
        over their neighbours the way the keys do.

        Everything is snapped to whole pixels, and snapped as one sheet:
        the lane has a single scroll position, rounded once per frame, and
        each end of a bar is a fixed whole-pixel place on that sheet. So a
        released bar keeps its length exactly, and every bar steps on the
        same frames. Rounding each bar's own distance instead lets
        neighbours step on different frames, and the pixel that opens and
        closes between them reads as a wiggle.
        """
        speed = float(self._settings.speed)
        upward = self._settings.direction == "up"
        groups: dict[BrushKey, list[tuple[QRectF, Bar]]] = {
            key: [] for key in self._brushes
        }

        scroll = round(now * speed)

        def place(bar: Bar, near: int) -> None:
            length = min(height, scroll - round(bar.start * speed)) - near
            if length <= 0:
                return
            top = height - near - length if upward else near
            rect = QRectF(bar.left, top, bar.span, length)
            groups[bar.is_black, bar.level].append((rect, bar))

        for bar in self._done:
            place(bar, scroll - round(bar.end * speed))
        for bar in self._held.values():
            place(bar, 0)
        return groups

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 (Qt override)
        """Paint the background, the bars over it, and whatever extras are on."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(event.rect(), self._background)
        if not self._held and not self._done:
            return

        now = perf_counter()
        height = float(self.height())
        if self._settings.second_markers:
            self._paint_markers(painter, now, height)

        groups = self._rects(now, height)
        painter.setPen(Qt.PenStyle.NoPen)
        for key, placed in groups.items():
            if placed:
                painter.setBrush(self._brushes[key])
                painter.drawRects([rect for rect, _bar in placed])

        if self._settings.note_names:
            self._paint_names(painter, groups)
        if self._fade is not None:
            painter.fillRect(self.rect(), self._fade)

    def _paint_markers(self, painter: QPainter, now: float, height: float) -> None:
        """Rule a line for every whole second on the clock that is in view.

        The lines travel with the bars, so a bar spanning two of them was
        held for a second.
        """
        speed = float(self._settings.speed)
        upward = self._settings.direction == "up"
        width = float(self.width())
        # Distance from the present edge to the most recent whole second,
        # on the same whole-pixel scroll the bars are placed by.
        distance = round(now * speed) - round(int(now) * speed)
        lines: list[QLineF] = []
        while distance < height:
            y = height - distance if upward else distance
            lines.append(QLineF(0.0, y, width, y))
            distance += speed
        painter.setPen(self._marker_color)
        painter.drawLines(lines)

    def _paint_names(
        self, painter: QPainter, groups: dict[BrushKey, list[tuple[QRectF, Bar]]]
    ) -> None:
        """Write each bar's note name at its near end, where it fits."""
        upward = self._settings.direction == "up"
        anchor = Qt.AlignmentFlag.AlignHCenter | (
            Qt.AlignmentFlag.AlignBottom if upward else Qt.AlignmentFlag.AlignTop
        )
        font = painter.font()
        font.setPointSizeF(7.0)
        painter.setFont(font)
        painter.setPen(NAME_COLOR)
        for placed in groups.values():
            for rect, bar in placed:
                if (
                    bar.label
                    and rect.width() >= NAME_MIN_WIDTH
                    and rect.height() >= NAME_MIN_HEIGHT
                ):
                    painter.drawText(rect, anchor, bar.label)


def _velocity_level(velocity: int) -> int:
    """Which of the shading steps a velocity draws in, 0 the faintest."""
    return min(VELOCITY_LEVELS - 1, velocity * VELOCITY_LEVELS // 128)


def _blend(base: QColor, tint: QColor, strength: float) -> QColor:
    """Mix `tint` over `base` by `strength`, as an opaque colour.

    Opaque rather than translucent so a shaded bar is still one plain
    fill, with no compositing per pixel.
    """
    if strength >= 1.0:
        return QColor(tint)
    return QColor(
        round(base.red() + (tint.red() - base.red()) * strength),
        round(base.green() + (tint.green() - base.green()) * strength),
        round(base.blue() + (tint.blue() - base.blue()) * strength),
    )
