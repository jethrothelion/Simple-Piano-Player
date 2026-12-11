"""The knob values window: every knob as a number that can be typed.

A knob is quick to turn and hard to land on a value. This window lists
each one with a box for the exact number, what that number means in the
knob's own terms -- "350 ms", "+12 ct" -- and a way back to its default.
Hovering a row says what the knob's limits are and what is worth knowing
before leaning on it: where the ends of its range stop being useful, when a
change takes hold, and what it costs.

Each knob's range can be changed too. The dial, the mod wheel and a
controller mapped to the knob all travel the whole range, so narrowing it
gives every one of them finer control over what is left; and the two knobs
whose engine reaches further than their dial -- Tune and Octave -- can be
widened as far as it goes.

It edits the knobs themselves, not a copy. A number typed here turns the
knob on the piano window, is heard at once and is remembered like any
other turn; a knob turned over there moves the number here.
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QGridLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from pianoplayer.knob import KnobPanel, KnobSpec

__all__ = ["KnobValuesDialog", "guidance"]

#: The grid's columns.
(
    NAME_COLUMN,
    VALUE_COLUMN,
    MEANING_COLUMN,
    LOW_COLUMN,
    HIGH_COLUMN,
    RESET_COLUMN,
) = range(6)
HEADINGS = {
    VALUE_COLUMN: "Value",
    LOW_COLUMN: "Range from",
    HIGH_COLUMN: "to",
}

HINT = (
    "Type an exact value, or use the arrows. The range is how far the knob "
    "turns: narrow it for finer control. Hover over anything for its limits "
    "and what to know about it."
)

#: What the range boxes say, before the particulars of the knob.
RANGE_GUIDANCE = (
    "The {end} the knob will go. The dial, the mod wheel and a controller "
    "mapped to this knob all travel the whole range, so a narrower one "
    "gives each of them finer control over what is left.\n\n"
    "A knob set outside a new range is brought to the nearest end of it, "
    "and Reset then means the nearest the range comes to the default."
)
RANGE_ALLOWED = "This end can be set from {low} to {high}."
RANGE_AT_LIMIT = (
    "{limit} is as far as what the knob drives will go, so the range "
    "cannot be taken past it."
)
RANGE_WIDENABLE = (
    "The dial starts at {usual}, but what it drives goes on to {limit}; "
    "the range can be widened that far."
)

#: Added to a row's guidance while the knob is being driven from elsewhere.
MOD_WHEEL_NOTE = (
    "This knob follows the mod wheel. The number here is where the knob "
    "itself is set, which is what the middle of the wheel means."
)
CONTROLLER_NOTE = (
    "This knob follows controller {controller} on the keyboard, which will "
    "move it again the next time that control is touched."
)


def guidance(spec: KnobSpec) -> str:
    """Everything a row's tooltip says about a knob that does not change.

    What it does, then its limits in its own units, then the fine print.
    """
    parts = [spec.tooltip, spec.limits(), spec.detail]
    return "\n\n".join(part for part in parts if part)


class KnobValuesDialog(QDialog):
    """A window of exact values for every knob on a `KnobPanel`."""

    def __init__(self, panel: KnobPanel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Knob values")
        self._panel: KnobPanel | None = None
        self.spins: dict[str, QDoubleSpinBox] = {}
        self.meanings: dict[str, QLabel] = {}
        self.reset_buttons: dict[str, QPushButton] = {}
        self.lows: dict[str, QDoubleSpinBox] = {}
        self.highs: dict[str, QDoubleSpinBox] = {}

        hint = QLabel(HINT)
        hint.setStyleSheet("color: gray;")
        hint.setWordWrap(True)

        self._rows = QWidget()
        self._grid = QGridLayout(self._rows)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setColumnStretch(MEANING_COLUMN, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        self.reset_all_button = buttons.addButton(
            "Reset all", QDialogButtonBox.ButtonRole.ResetRole
        )
        self.reset_all_button.setToolTip(
            "Put every knob back to its default. Which knobs follow the mod "
            "wheel or a controller is left as it is."
        )
        self.reset_all_button.clicked.connect(self._reset_all)
        self.reset_ranges_button = buttons.addButton(
            "Reset ranges", QDialogButtonBox.ButtonRole.ResetRole
        )
        self.reset_ranges_button.setToolTip(
            "Give every knob back the range it came with. The knobs stay "
            "where they are set, unless that is now outside the range."
        )
        self.reset_ranges_button.clicked.connect(self._reset_ranges)

        layout = QVBoxLayout(self)
        layout.addWidget(hint)
        layout.addWidget(self._rows)
        layout.addStretch()
        layout.addWidget(buttons)

        self.set_panel(panel)

    # -- following a panel -------------------------------------------------

    def set_panel(self, panel: KnobPanel) -> None:
        """Show another panel's knobs: the one built for a new instrument.

        The rows are built afresh, because a knob fitted to the instrument
        -- Release -- has another range, default and meaning on each.
        """
        if self._panel is not None:
            self._disconnect(self._panel)
        self._panel = panel
        while (item := self._grid.takeAt(0)) is not None:
            if item.widget() is not None:
                item.widget().deleteLater()
        self.spins.clear()
        self.meanings.clear()
        self.reset_buttons.clear()
        self.lows.clear()
        self.highs.clear()

        for column, text in HEADINGS.items():
            heading = QLabel(text)
            heading.setStyleSheet("color: gray;")
            self._grid.addWidget(heading, 0, column)
        for row, spec in enumerate(panel.specs(), start=1):
            self._add_row(row, spec)
        panel.value_changed.connect(self._on_knob_turned)
        panel.range_changed.connect(self._show)
        panel.mod_wheel_changed.connect(self._on_wiring_changed)
        panel.controller_changed.connect(self._on_wiring_changed)
        for spec in panel.specs():
            self._show(spec.key)

    def _disconnect(self, panel: KnobPanel) -> None:
        """Stop listening to a panel that is being replaced."""
        try:
            panel.value_changed.disconnect(self._on_knob_turned)
            panel.range_changed.disconnect(self._show)
            panel.mod_wheel_changed.disconnect(self._on_wiring_changed)
            panel.controller_changed.disconnect(self._on_wiring_changed)
        except (RuntimeError, TypeError):
            pass  # already deleted along with its window

    def _add_row(self, row: int, spec: KnobSpec) -> None:
        name = QLabel(f"{spec.label}:")

        spin = QDoubleSpinBox()
        spin.setRange(spec.minimum, spec.maximum)
        spin.setDecimals(spec.decimals)
        spin.setSingleStep(spec.step)
        spin.setAccelerated(True)
        # A number half typed is not yet a value: wait for Enter or a click
        # away, so typing "150" does not pass through 1 and 15 on the way.
        spin.setKeyboardTracking(False)
        spin.valueChanged.connect(
            lambda value, key=spec.key: self._on_number_changed(key, value)
        )

        meaning = QLabel()
        meaning.setStyleSheet("color: gray;")
        meaning.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        reset = QPushButton("Reset")
        reset.clicked.connect(lambda _checked=False, key=spec.key: self._reset(key))

        low, high = (self._range_box(spec) for _end in range(2))
        low.valueChanged.connect(
            lambda value, key=spec.key: self._on_range_changed(key, low=value)
        )
        high.valueChanged.connect(
            lambda value, key=spec.key: self._on_range_changed(key, high=value)
        )

        for column, widget in (
            (NAME_COLUMN, name),
            (VALUE_COLUMN, spin),
            (MEANING_COLUMN, meaning),
            (LOW_COLUMN, low),
            (HIGH_COLUMN, high),
            (RESET_COLUMN, reset),
        ):
            self._grid.addWidget(widget, row, column)
        self.lows[spec.key] = low
        self.highs[spec.key] = high
        self.spins[spec.key] = spin
        self.meanings[spec.key] = meaning
        self.reset_buttons[spec.key] = reset

    @staticmethod
    def _range_box(spec: KnobSpec) -> QDoubleSpinBox:
        """Build a box for one end of a knob's range, in the knob's steps."""
        box = QDoubleSpinBox()
        box.setDecimals(spec.decimals)
        box.setSingleStep(spec.step)
        box.setAccelerated(True)
        box.setKeyboardTracking(False)
        return box

    # -- keeping the two in step -------------------------------------------

    def _show(self, key: str) -> None:
        """Make one row show its knob: the number, its meaning, its guidance."""
        knob = self._panel.knob(key)
        spec = knob.spec
        original = knob.original_spec
        spin, low, high = self.spins[key], self.lows[key], self.highs[key]
        for box in (spin, low, high):
            box.blockSignals(True)
        try:
            spin.setRange(spec.minimum, spec.maximum)
            spin.setValue(knob.base_value)
            # Each end may go as far as its hard limit one way, and to a
            # step short of the other end the other way.
            low.setRange(spec.lowest, spec.maximum - spec.step)
            low.setValue(spec.minimum)
            high.setRange(spec.minimum + spec.step, spec.highest)
            high.setValue(spec.maximum)
        finally:
            for box in (spin, low, high):
                box.blockSignals(False)
        low.setToolTip(
            _range_tip("lowest", low, original, original.minimum, spec.lowest)
        )
        high.setToolTip(
            _range_tip("highest", high, original, original.maximum, spec.highest)
        )
        self.meanings[key].setText(spec.format(knob.base_value))
        self.reset_buttons[key].setEnabled(knob.base_value != spec.default)
        self.reset_buttons[key].setToolTip(f"Back to {spec.format(spec.default)}")

        notes = [guidance(spec)]
        if knob.mod_wheel:
            notes.append(MOD_WHEEL_NOTE)
        if knob.controller is not None:
            notes.append(CONTROLLER_NOTE.format(controller=knob.controller))
        tip = "\n\n".join(notes)
        row = self._grid.getItemPosition(self._grid.indexOf(spin))[0]
        for column in (NAME_COLUMN, VALUE_COLUMN, MEANING_COLUMN):
            self._grid.itemAtPosition(row, column).widget().setToolTip(tip)

    def _on_number_changed(self, key: str, value: float) -> None:
        self._panel.knob(key).set_value(value)
        self._show(key)

    def _on_range_changed(
        self, key: str, low: float | None = None, high: float | None = None
    ) -> None:
        spec = self._panel.knob(key).spec
        self._panel.set_range(
            key,
            spec.minimum if low is None else low,
            spec.maximum if high is None else high,
        )
        self._show(key)

    def _reset_ranges(self) -> None:
        self._panel.reset_ranges()
        for key in self.spins:
            self._show(key)

    def _on_knob_turned(self, key: str, _value: float) -> None:
        if key in self.spins:
            self._show(key)

    def _on_wiring_changed(self, key: str, _state: object) -> None:
        if key in self.spins:
            self._show(key)

    def _reset(self, key: str) -> None:
        self._panel.knob(key).reset()
        self._show(key)

    def _reset_all(self) -> None:
        self._panel.reset_all()
        for key in self.spins:
            self._show(key)


def _range_tip(
    end: str, box: QDoubleSpinBox, spec: KnobSpec, usual: float, limit: float
) -> str:
    """Say what one end of a range is for, and how far it may be moved.

    `usual` is where this end sits on the knob as specified and `limit` is
    the furthest it may be taken; they are the same on most knobs.
    """

    def shown(value: float) -> str:
        return f"{value:.{spec.decimals}f} ({spec.format(value)})"

    parts = [
        RANGE_GUIDANCE.format(end=end),
        RANGE_ALLOWED.format(low=shown(box.minimum()), high=shown(box.maximum())),
    ]
    if usual == limit:
        parts.append(RANGE_AT_LIMIT.format(limit=shown(limit)))
    else:
        parts.append(RANGE_WIDENABLE.format(usual=shown(usual), limit=shown(limit)))
    return "\n\n".join(parts)
