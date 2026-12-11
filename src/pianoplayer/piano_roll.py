"""A horizontal piano keyboard that lights up as notes are played."""

from dataclasses import dataclass

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QResizeEvent
from PySide6.QtWidgets import QSizePolicy, QWidget

from pianoplayer import midi
from pianoplayer.settings import PianoRollSettings

__all__ = ["PianoRollWidget"]

#: Black keys are drawn over the whites at these fractions of a white key.
BLACK_KEY_WIDTH_RATIO = 0.62
BLACK_KEY_HEIGHT_RATIO = 0.62

MIN_HEIGHT = 70
#: The keyboard keeps this height; the space above it is the note lane.
KEYBOARD_HEIGHT = 170
MIN_WIDTH = 320

WHITE_KEY_COLOR = QColor("#fdfdfd")
BLACK_KEY_COLOR = QColor("#1b1b1b")
BORDER_COLOR = QColor("#4c4c4c")
LABEL_COLOR = QColor("#8a8a8a")

#: How far a key's outline can land outside its rectangle, in pixels: the
#: pen is a pixel wide and the rectangle's edges are fractional.
BORDER_REACH = 2

#: Below this white-key width, labels are more clutter than help.
LABEL_MIN_KEY_WIDTH = 14.0


@dataclass(frozen=True)
class Key:
    """One drawable key: its note number, rectangle, and color."""

    note: int
    rect: QRectF
    is_black: bool


class PianoRollWidget(QWidget):
    """A resizable horizontal keyboard.

    The keys are recomputed from the widget's width on every resize, so the
    roll always spans the window exactly. Notes light up either from incoming
    MIDI (`note_on`/`note_off`) or from clicking a key.
    """

    note_pressed = Signal(int, int)  # note, velocity
    note_released = Signal(int)
    #: A key lit up or went dark, whoever made it: MIDI, typing, or the
    #: mouse. Anything that mirrors the keyboard -- the note lane -- follows
    #: these rather than every path that can press a key.
    note_lit = Signal(int, int)  # note, velocity
    note_dimmed = Signal(int)
    #: The key rectangles moved: a resize or a new key range.
    layout_changed = Signal()

    def __init__(
        self, settings: PianoRollSettings | None = None, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._settings = settings or PianoRollSettings()
        self._octave_shift = 0
        self._keys: list[Key] = []
        #: The white keys left to right, and each black key by the index of
        #: the white key whose left edge it straddles. Together with the
        #: key sizes these make hit-testing a division rather than a search.
        self._whites: list[Key] = []
        self._blacks_at: dict[int, Key] = {}
        self._white_width = 0.0
        self._black_width = 0.0
        self._black_height = 0.0
        #: note -> (x, width, is_black), for whatever draws in line with a key.
        self._spans: dict[int, tuple[float, float, bool]] = {}
        #: note -> the rectangle its key is drawn in.
        self._rects: dict[int, QRectF] = {}
        self._held: dict[int, int] = {}  # note -> velocity
        self._mouse_note: int | None = None

        self.setMinimumSize(MIN_WIDTH, MIN_HEIGHT)
        # Stretch across the window, but keep a constant keyboard height so the
        # note lane above takes all the slack.
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAutoFillBackground(True)
        self._rebuild_keys()

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        """Keep the keyboard at its natural height."""
        return QSize(MIN_WIDTH, KEYBOARD_HEIGHT)

    # -- public API --------------------------------------------------------

    @property
    def settings(self) -> PianoRollSettings:
        """The settings currently driving the layout."""
        return self._settings

    @property
    def octave_shift(self) -> int:
        """How many octaves the keys sound away from where they are drawn.

        The keys stay where they are -- moving them would move the one the
        player's hand is on -- but every name the widget writes or reports
        is the note that will actually sound.
        """
        return self._octave_shift

    @octave_shift.setter
    def octave_shift(self, value: int) -> None:
        shift = int(value)
        if shift == self._octave_shift:
            return
        self._octave_shift = shift
        self.update()

    def note_label(self, note: int) -> str:
        """Return what to call a key: the note it sounds, not where it sits.

        Empty for a key the shift has pushed past the end of MIDI, which has
        nothing left to sound and so has nothing to be called.
        """
        if not midi.transposes(note, self._octave_shift):
            return ""
        return midi.note_name(midi.transpose(note, self._octave_shift))

    def apply_settings(self, settings: PianoRollSettings) -> None:
        """Adopt new settings and redraw."""
        self._settings = settings
        for note in list(self._held):
            if not settings.first_note <= note <= settings.last_note:
                self.note_off(note)
        self._rebuild_keys()
        self.update()

    def key_span(self, note: int) -> tuple[float, float, bool] | None:
        """Where a key sits across the widget: its x, width, and colour.

        None for a note the keyboard does not show. The note lane uses this
        to draw in line with the key, black keys narrow and the whites full.
        """
        return self._spans.get(note)

    def note_on(self, note: int, velocity: int = 64) -> None:
        """Light up a key. A velocity of 0 releases it, as MIDI intends."""
        if velocity == 0:
            self.note_off(note)
            return
        self._held[note] = velocity
        self.note_lit.emit(note, velocity)
        self._repaint_key(note)

    def note_off(self, note: int) -> None:
        """Release a key."""
        if self._held.pop(note, None) is not None:
            self.note_dimmed.emit(note)
            self._repaint_key(note)

    def _repaint_key(self, note: int) -> None:
        """Ask for one key to be redrawn, rather than the whole keyboard.

        A key changing colour is by far the commonest reason to paint, and
        happens for every note played; the other eighty-seven have not moved.
        """
        rect = self._rects.get(note)
        if rect is not None:
            self.update(
                rect.adjusted(-1, -1, BORDER_REACH, BORDER_REACH).toAlignedRect()
            )

    def clear(self) -> None:
        """Release every held key."""
        for note in list(self._held):
            self.note_off(note)

    @property
    def held_notes(self) -> list[int]:
        """The notes currently held down, lowest first."""
        return sorted(self._held)

    # -- layout ------------------------------------------------------------

    def _rebuild_keys(self) -> None:
        """Recompute every key rectangle for the current size and range."""
        self._keys = []
        self._whites = []
        self._blacks_at = {}
        self._spans = {}
        self._rects = {}
        notes = range(self._settings.first_note, self._settings.last_note + 1)
        white_notes = [note for note in notes if not midi.is_black_key(note)]
        if not white_notes:
            self.layout_changed.emit()
            return

        height = float(self.height())
        white_width = self.width() / len(white_notes)
        black_width = white_width * BLACK_KEY_WIDTH_RATIO
        black_height = height * BLACK_KEY_HEIGHT_RATIO

        whites: list[Key] = []
        blacks: list[Key] = []
        white_index = 0
        for note in notes:
            if midi.is_black_key(note):
                # Straddle the gap between the surrounding white keys.
                center = white_index * white_width
                rect = QRectF(center - black_width / 2, 0.0, black_width, black_height)
                key = Key(note, rect, is_black=True)
                blacks.append(key)
                self._blacks_at[white_index] = key
            else:
                rect = QRectF(white_index * white_width, 0.0, white_width, height)
                whites.append(Key(note, rect, is_black=False))
                white_index += 1

        # Whites first so the blacks paint on top.
        self._keys = whites + blacks
        self._whites = whites
        self._white_width = white_width
        self._black_width = black_width
        self._black_height = black_height
        self._spans = {
            key.note: (key.rect.x(), key.rect.width(), key.is_black)
            for key in self._keys
        }
        self._rects = {key.note: key.rect for key in self._keys}
        self.layout_changed.emit()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 (Qt override)
        """Re-lay the keyboard to the new size."""
        super().resizeEvent(event)
        self._rebuild_keys()

    # -- painting ----------------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 (Qt override)
        """Draw the keys that reach into the part being repainted.

        Every key that touches it is drawn whole and in the usual order, so
        a white key redrawn on its own still has its black neighbours put
        back over it; Qt clips away whatever falls outside.
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        highlight = QColor(self._settings.highlight_color)
        highlight_black = highlight.darker(135)
        # Grown by a border's reach, so a key whose outline alone lands in
        # the repainted part is not skipped.
        dirty = QRectF(event.rect()).adjusted(
            -BORDER_REACH, -BORDER_REACH, BORDER_REACH, BORDER_REACH
        )

        painter.setPen(BORDER_COLOR)
        for key in self._keys:
            if not key.rect.intersects(dirty):
                continue
            if key.note in self._held:
                fill = highlight_black if key.is_black else highlight
            else:
                fill = BLACK_KEY_COLOR if key.is_black else WHITE_KEY_COLOR
            painter.setBrush(fill)
            painter.drawRect(key.rect)

        if self._settings.show_note_labels:
            self._paint_labels(painter, dirty)

    def _paint_labels(self, painter: QPainter, dirty: QRectF) -> None:
        """Write the sounding note name under each C, when there's room.

        The labels follow the octave shift, so the C they mark is the C that
        will be heard from that key rather than the one written on it.
        """
        whites = self._whites
        if not whites or whites[0].rect.width() < LABEL_MIN_KEY_WIDTH:
            return

        font = painter.font()
        font.setPointSizeF(max(6.0, min(9.0, whites[0].rect.width() * 0.45)))
        painter.setFont(font)
        painter.setPen(LABEL_COLOR)

        for key in whites:
            if key.note % 12 != 0:  # C only
                continue
            if not key.rect.intersects(dirty):
                continue
            label = self.note_label(key.note)
            if not label:
                continue
            label_rect = key.rect.adjusted(0, 0, 0, -4)
            painter.drawText(
                label_rect,
                Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter,
                label,
            )

    # -- mouse -------------------------------------------------------------

    def _key_at(self, x: float, y: float) -> int | None:
        """Return the note at a point, preferring the black keys drawn on top.

        The white key is found by dividing x by a key's width. A black key
        can only be the one straddling that white key's left edge or its
        right, and only in the upper part of the keyboard, so at most two
        are looked up rather than every key searched. Called on every mouse
        move during a drag, which is what makes that worth it.
        """
        whites = self._whites
        if not whites or x < 0 or y < 0 or y >= self.height():
            return None
        index = int(x // self._white_width)
        if index >= len(whites):
            return None
        if y <= self._black_height:
            offset = x - index * self._white_width
            half = self._black_width / 2
            black = None
            if offset <= half:
                black = self._blacks_at.get(index)
            elif offset >= self._white_width - half:
                black = self._blacks_at.get(index + 1)
            if black is not None:
                return black.note
        return whites[index].note

    def _drag_to(self, note: int | None) -> None:
        """Move the mouse's press from the key it holds to another, or none.

        A press is a finger on the keyboard: sliding it onto the next key
        lets the first go and sounds the second, and sliding it off the
        keyboard lets go without sounding anything.
        """
        if note == self._mouse_note:
            return
        if self._mouse_note is not None:
            released, self._mouse_note = self._mouse_note, None
            self.note_off(released)
            self.note_released.emit(released)
        if note is not None:
            self._mouse_note = note
            self.note_on(note)
            self.note_pressed.emit(note, 64)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt override)
        """Press the key under the cursor."""
        if event.button() != Qt.MouseButton.LeftButton:
            return
        position = event.position()
        self._drag_to(self._key_at(position.x(), position.y()))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt override)
        """Follow a held press across the keys, like a finger sliding.

        Qt sends these only while a button is down, since the widget does
        not track the mouse; most of them land on the key already held and
        cost a hit-test and a comparison.
        """
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        position = event.position()
        self._drag_to(self._key_at(position.x(), position.y()))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt override)
        """Release the key the mouse is holding."""
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_to(None)
