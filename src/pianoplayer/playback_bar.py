"""The strip that shows a MIDI file playing: pause, a seek bar, the time.

Shown only while a file is under way. The bar knows nothing of the player;
it shows what it is told through `show_progress` and asks for things
through its signals, so the window can wire it to the player without the
two ever needing each other.
"""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon, QKeySequence, QMouseEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QToolButton,
    QWidget,
)

from pianoplayer import shortcuts
from pianoplayer.toolbar import draw_pause_icon, draw_play_icon

__all__ = ["PlaybackBar", "SeekSlider", "format_time"]

#: The slider works in milliseconds, whole numbers being what it takes.
MILLISECONDS = 1000

#: What the pause button says and shows in each state.
PAUSE_LABELS = {False: "Pause", True: "Resume"}
PAUSE_ICON_NAMES = {False: "media-playback-pause", True: "media-playback-start"}
PAUSE_FALLBACKS = {False: draw_pause_icon, True: draw_play_icon}
PAUSE_SHORTCUT = shortcuts.default_for("pause")

#: The time readout is monospaced so it does not jitter as digits change.
TIME_STYLE = "font-family: monospace; color: gray;"


def format_time(seconds: float) -> str:
    """Render seconds as m:ss, as every player does."""
    whole = max(0, int(seconds))
    return f"{whole // 60}:{whole % 60:02d}"


def _themed_icon(names: dict[bool, str], fallbacks: dict, paused: bool) -> QIcon:
    icon = QIcon.fromTheme(names[paused])
    return icon if not icon.isNull() else fallbacks[paused]()


class SeekSlider(QSlider):
    """A slider that jumps to wherever it is clicked, then asks to seek there.

    A stock slider steps a page towards a click; for a position bar the
    click is the position. `seek_requested` fires with the value when the
    button comes up, so a drag seeks once, at its end.
    """

    seek_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.sliderReleased.connect(lambda: self.seek_requested.emit(self.value()))

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt override)
        """Move the handle under the cursor, then let Qt press it there.

        Qt has to see the press land on the handle: that is what makes the
        slider follow a drag and emit `sliderReleased` when the button comes
        up. Swallowing the event here instead leaves it held down for good.
        """
        if event.button() == Qt.MouseButton.LeftButton:
            option = QStyleOptionSlider()
            self.initStyleOption(option)
            groove = self.style().subControlRect(
                QStyle.ComplexControl.CC_Slider,
                option,
                QStyle.SubControl.SC_SliderGroove,
                self,
            )
            handle = self.style().subControlRect(
                QStyle.ComplexControl.CC_Slider,
                option,
                QStyle.SubControl.SC_SliderHandle,
                self,
            )
            if not handle.contains(event.position().toPoint()):
                span = groove.width() - handle.width()
                x = event.position().x() - groove.x() - handle.width() / 2
                self.setValue(
                    QStyle.sliderValueFromPosition(
                        self.minimum(), self.maximum(), round(x), max(1, span)
                    )
                )
        super().mousePressEvent(event)


class PlaybackBar(QWidget):
    """Pause button, seek bar and time readout for the file being played."""

    #: The pause button was pressed; True asks to pause, False to resume.
    pause_toggled = Signal(bool)
    #: The bar was clicked or dragged to this many seconds in.
    seek_requested = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._paused = False

        self.pause_button = QToolButton()
        self.pause_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.set_pause_shortcut(PAUSE_SHORTCUT)
        self.pause_button.clicked.connect(self._on_pause_clicked)

        self.name_label = QLabel()
        self.name_label.setStyleSheet("color: gray;")

        self.slider = SeekSlider()
        self.slider.setToolTip("Where the file is. Click or drag to jump.")
        self.slider.seek_requested.connect(
            lambda milliseconds: self.seek_requested.emit(milliseconds / MILLISECONDS)
        )

        self.time_label = QLabel()
        self.time_label.setStyleSheet(TIME_STYLE)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.addWidget(self.pause_button)
        layout.addWidget(self.name_label)
        layout.addWidget(self.slider, stretch=1)
        layout.addWidget(self.time_label)

        self._show_pause_state()
        self.show_progress(0.0, 0.0)

    # -- what the window tells it ------------------------------------------

    @property
    def paused(self) -> bool:
        """What the pause button currently shows."""
        return self._paused

    def set_file_name(self, name: str) -> None:
        """Name the file being played."""
        self.name_label.setText(name)

    def set_pause_shortcut(self, sequence: str) -> None:
        """Give the pause button a key, or none, and say so in its tooltip."""
        self.pause_button.setShortcut(QKeySequence(sequence))
        hint = f" ({sequence})" if sequence else ""
        self.pause_button.setToolTip(f"Pause or resume the file{hint}")

    def set_paused(self, paused: bool) -> None:
        """Show the player's pause state, without asking for anything."""
        if paused != self._paused:
            self._paused = paused
            self._show_pause_state()

    def show_progress(self, position: float, duration: float) -> None:
        """Move the bar and the readout, unless the user is holding the bar."""
        self.time_label.setText(f"{format_time(position)} / {format_time(duration)}")
        if self.slider.isSliderDown():
            return
        self.slider.setRange(0, round(duration * MILLISECONDS))
        self.slider.setValue(round(position * MILLISECONDS))

    # -- internals ---------------------------------------------------------

    def _on_pause_clicked(self) -> None:
        self.pause_toggled.emit(not self._paused)

    def _show_pause_state(self) -> None:
        self.pause_button.setText(PAUSE_LABELS[self._paused])
        self.pause_button.setIcon(
            _themed_icon(PAUSE_ICON_NAMES, PAUSE_FALLBACKS, self._paused)
        )
