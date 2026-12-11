"""The tempo window: the BPM, what it means to a recording, and a metronome.

One tempo runs through the app. It is the tempo a recording is written at
-- what makes a bar mean something to whatever opens the file -- and the
tempo the metronome clicks at, so playing to the click is playing to the
grid the file will have. This window is where that number is set, by
typing it or by turning the knob beside it.

Under it is the metronome: a pendulum that swings with the click, and the
button that starts both. The window draws the pendulum and nothing more;
the click itself is counted out on the audio thread, and the window is
told where in the beat that count has got to.
"""

import math
from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QHideEvent,
    QPainter,
    QPaintEvent,
    QPalette,
    QPen,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from pianoplayer.knob import Knob, KnobSpec
from pianoplayer.settings import MAX_TEMPO_BPM, MIN_TEMPO_BPM, RecordingSettings

__all__ = ["MetronomeWindow", "PendulumWidget"]

#: Taller than wide: a pendulum wants the height.
WINDOW_SIZE = (280, 520)

FRAME_INTERVAL_MS = 16

#: How far the arm leans at the end of a swing, in degrees from upright.
SWING_DEGREES = 28.0
#: How strongly the still shaft behind the arm is drawn, 0 to 1.
SHAFT_OPACITY = 0.45
#: How long the bob stays lit after a click, in beats.
FLASH_BEATS = 0.15

START_TEXT = "Start"
STOP_TEXT = "Stop"

#: The tempo before anyone has set one, and what Reset goes back to.
DEFAULT_BPM = RecordingSettings().tempo_bpm

TEMPO_HINT = (
    "In addition to the metronome, this sets the tempo MIDI recordings are set at."
)

BPM_KNOB = KnobSpec(
    key="bpm",
    label="Tempo",
    minimum=MIN_TEMPO_BPM,
    maximum=MAX_TEMPO_BPM,
    default=DEFAULT_BPM,
    suffix=" bpm",
    tooltip=f"Turn to set the tempo. Double-click for {DEFAULT_BPM}.",
)


class PendulumWidget(QWidget):
    """An upside-down pendulum, as on a wind-up metronome.

    It is told where in the beat things are and draws that: upright
    halfway between clicks, and at the end of its swing on each one,
    left and right by turns.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._position: float | None = None
        self.setMinimumSize(160, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        """Ask for room to swing."""
        return QSize(220, 260)

    @property
    def position(self) -> float | None:
        """Beats since the click began, or None while it is at rest."""
        return self._position

    def set_position(self, position: float | None) -> None:
        """Show this moment in the count; None stands the arm upright."""
        self._position = position
        self.update()

    @property
    def angle(self) -> float:
        """How far the arm leans, in degrees: negative left, positive right."""
        if self._position is None:
            return 0.0
        return SWING_DEGREES * math.cos(math.pi * self._position)

    @property
    def flashing(self) -> bool:
        """Whether a click has only just sounded."""
        return self._position is not None and self._position % 1.0 < FLASH_BEATS

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 (Qt override)
        """Draw the base, the arm and its weight."""
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        ink = palette.color(QPalette.ColorRole.WindowText)
        accent = palette.color(QPalette.ColorRole.Highlight)

        width, height = float(self.width()), float(self.height())
        pivot = QPointF(width / 2.0, height - 18.0)
        length = min(height - 40.0, width * 0.9)

        # The two ends of the swing, faintly, so a still arm reads as one.
        faint = QPen(ink, 1.0)
        faint_color = faint.color()
        faint_color.setAlphaF(0.2)
        faint.setColor(faint_color)
        painter.setPen(faint)
        for degrees in (-SWING_DEGREES, SWING_DEGREES):
            painter.drawLine(pivot, _tip(pivot, length, degrees))

        # The shaft up the middle of a wind-up metronome's face, which the
        # arm swings across: it stays put, and is what the lean is read from.
        shaft = QPen(ink, 2.0)
        shaft_color = shaft.color()
        shaft_color.setAlphaF(SHAFT_OPACITY)
        shaft.setColor(shaft_color)
        painter.setPen(shaft)
        painter.drawLine(pivot, _tip(pivot, length, 0.0))

        arm = QPen(ink, 3.0)
        arm.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(arm)
        painter.drawLine(pivot, _tip(pivot, length, self.angle))

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent if self.flashing else ink)
        bob = _tip(pivot, length * 0.72, self.angle)
        painter.drawEllipse(bob, 11.0, 11.0)

        painter.setBrush(ink)
        painter.drawRoundedRect(
            QRectF(pivot.x() - 34.0, pivot.y() - 4.0, 68.0, 10.0), 4.0, 4.0
        )


def _tip(pivot: QPointF, length: float, degrees: float) -> QPointF:
    """Where an arm of this length ends, leaning this far from upright."""
    radians = math.radians(degrees)
    return QPointF(
        pivot.x() + math.sin(radians) * length,
        pivot.y() - math.cos(radians) * length,
    )


class MetronomeWindow(QDialog):
    """A window for the tempo, its recording options, and the metronome.

    It decides nothing itself. Each control says what was asked for, and
    whoever owns the engine and the settings does it and tells the window
    what is now true -- so two of these, or the settings window, can never
    disagree about the tempo.
    """

    bpm_changed = Signal(int)
    #: The Start button was pressed: True to start, False to stop.
    running_requested = Signal(bool)
    #: The click's volume, 0 to 1.
    volume_changed = Signal(float)
    start_with_recording_changed = Signal(bool)
    align_to_click_changed = Signal(bool)

    def __init__(self, bpm: int = DEFAULT_BPM, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Tempo")
        self.resize(*WINDOW_SIZE)
        self._running = False
        #: Asked every frame for where the count has got to, in beats.
        self.position_source: Callable[[], float] | None = None

        self.bpm_spin = QSpinBox()
        self.bpm_spin.setRange(MIN_TEMPO_BPM, MAX_TEMPO_BPM)
        self.bpm_spin.setSuffix(" bpm")
        self.bpm_spin.setToolTip("Beats a minute. Type a number, or turn the knob.")
        font = self.bpm_spin.font()
        font.setPointSizeF(font.pointSizeF() * 1.6)
        self.bpm_spin.setFont(font)
        self.bpm_knob = Knob(BPM_KNOB)
        self.bpm_spin.valueChanged.connect(self._on_bpm_typed)
        self.bpm_knob.value_changed.connect(self._on_bpm_turned)

        self.reset_button = QPushButton("Reset to default")
        self.reset_button.setToolTip(f"Put the tempo back to {DEFAULT_BPM} bpm.")
        self.reset_button.clicked.connect(self.reset_bpm)

        tempo_box = QVBoxLayout()
        tempo_box.addWidget(self.bpm_spin)
        tempo_box.addWidget(self.reset_button)
        tempo_row = QHBoxLayout()
        tempo_row.addLayout(tempo_box, 1)
        tempo_row.addWidget(self.bpm_knob)

        hint = QLabel(TEMPO_HINT)
        hint.setStyleSheet("color: gray;")
        hint.setWordWrap(True)

        self.start_with_recording_check = QCheckBox("Start metronome when recording")
        self.start_with_recording_check.setToolTip(
            "Pressing Record starts the metronome too, and stopping the "
            "recording stops it again."
        )
        self.start_with_recording_check.toggled.connect(
            self.start_with_recording_changed
        )
        self.align_check = QCheckBox("Set MIDI BPM with selected metronome BPM")
        self.align_check.setToolTip(
            "A recording made while the metronome is running starts on a "
            "click rather than on your first note, so its bars fall where "
            "the clicks were. The click itself is never recorded."
        )
        self.align_check.toggled.connect(self.align_to_click_changed)

        self.pendulum = PendulumWidget()
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(100)
        self.volume_slider.setToolTip("How loud the click is.")
        self.volume_slider.valueChanged.connect(
            lambda value: self.volume_changed.emit(value / 100.0)
        )
        volume_row = QHBoxLayout()
        volume_row.addWidget(QLabel("Click volume"))
        volume_row.addWidget(self.volume_slider, 1)

        metronome_layout = QVBoxLayout()
        metronome_layout.addWidget(self.pendulum, 1)
        metronome_layout.addLayout(volume_row)
        self.metronome_group = QGroupBox("Metronome")
        self.metronome_group.setLayout(metronome_layout)

        self.start_button = QPushButton(START_TEXT)
        self.start_button.setCheckable(True)
        self.start_button.setMinimumHeight(36)
        self.start_button.clicked.connect(self.running_requested)

        layout = QVBoxLayout(self)
        layout.addLayout(tempo_row)
        layout.addWidget(hint)
        layout.addWidget(self.start_with_recording_check)
        layout.addWidget(self.align_check)
        layout.addWidget(self.metronome_group, 1)
        layout.addWidget(self.start_button)

        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)

        self.set_bpm(bpm)

    # -- the tempo ---------------------------------------------------------

    @property
    def bpm(self) -> int:
        """The tempo the window is showing."""
        return self.bpm_spin.value()

    def set_bpm(self, bpm: int) -> None:
        """Show a tempo in the box and on the knob, without announcing it."""
        for control in (self.bpm_spin, self.bpm_knob):
            control.blockSignals(True)
        self.bpm_spin.setValue(int(bpm))
        self.bpm_knob.set_value(self.bpm_spin.value(), notify=False)
        for control in (self.bpm_spin, self.bpm_knob):
            control.blockSignals(False)

    def reset_bpm(self) -> None:
        """Put the tempo back to the default, as if it had been typed."""
        self.bpm_spin.setValue(DEFAULT_BPM)

    def _on_bpm_typed(self, value: int) -> None:
        self.bpm_knob.set_value(value, notify=False)
        self.bpm_changed.emit(value)

    def _on_bpm_turned(self, value: float) -> None:
        self.bpm_spin.blockSignals(True)
        self.bpm_spin.setValue(round(value))
        self.bpm_spin.blockSignals(False)
        self.bpm_changed.emit(round(value))

    # -- what whoever owns the engine says is true -------------------------

    def set_options(self, start_with_recording: bool, align_to_click: bool) -> None:
        """Show the recording options, without announcing them."""
        for check, on in (
            (self.start_with_recording_check, start_with_recording),
            (self.align_check, align_to_click),
        ):
            check.blockSignals(True)
            check.setChecked(on)
            check.blockSignals(False)

    def set_volume(self, volume: float) -> None:
        """Show the click's volume, without announcing it."""
        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(round(volume * 100))
        self.volume_slider.blockSignals(False)

    @property
    def running(self) -> bool:
        """Whether the window is showing the metronome as going."""
        return self._running

    def set_running(self, running: bool) -> None:
        """Show the metronome as going or stopped, and swing or stand still."""
        self._running = bool(running)
        self.start_button.setChecked(self._running)
        self.start_button.setText(STOP_TEXT if self._running else START_TEXT)
        if self._running:
            if self.isVisible():
                self._timer.start()
            self._tick()
        else:
            self._timer.stop()
            self.pendulum.set_position(None)

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 (Qt override)
        """Pick the swing back up if the click kept going while hidden."""
        super().showEvent(event)
        if self._running:
            self._timer.start()

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 (Qt override)
        """Stop drawing frames nobody can see. The click carries on."""
        super().hideEvent(event)
        self._timer.stop()

    def _tick(self) -> None:
        if self.position_source is not None:
            self.pendulum.set_position(self.position_source())
