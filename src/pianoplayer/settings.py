"""Settings: the value objects, their persistence, and the settings dialog."""

from dataclasses import dataclass, replace
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from pianoplayer import loader, midi, shortcuts
from pianoplayer.knob import KnobSpec
from pianoplayer.sound import EngineConfig
from pianoplayer.typing_keyboard import DEFAULT_LAYOUT, layout_named, layouts

__all__ = [
    "PITCH_MODES",
    "PITCH_MODE_OFFSET",
    "PITCH_MODE_RETURN",
    "KnobSettings",
    "NoteLaneSettings",
    "PianoRollSettings",
    "RecordingSettings",
    "SettingsDialog",
    "SoundSettings",
    "choose_clip_path",
]

#: The full 88-key range, A0 to C8.
LOWEST_NOTE = 21
HIGHEST_NOTE = 108

#: A piano roll narrower than this is unreadable.
MIN_KEY_SPAN = 12

#: Bounds for the velocity floor. 1 is "no floor", 127 is "always fortissimo".
MIN_VELOCITY_FLOOR = 1
MAX_VELOCITY_FLOOR = 127

#: The reverb slider works in whole percent.
MAX_REVERB_PERCENT = 100

#: What the pitch wheel does to the Pitch knob. Bending from the knob, the
#: knob stays where it is set and the wheel carries the pitch up or down
#: from there, springing back to it. Taking the knob over, the wheel is the
#: knob while it is moved, and springs back to no bend at all.
PITCH_MODE_OFFSET = "offset"
PITCH_MODE_RETURN = "return"
PITCH_MODES = {
    PITCH_MODE_OFFSET: "Bend from where the knob is set",
    PITCH_MODE_RETURN: "Take the knob over, and return to no bend",
}
PITCH_MODE_HINTS = {
    PITCH_MODE_OFFSET: (
        "The Pitch knob stays where you set it. The wheel bends up or down "
        "from there, the knob moving with it, and letting go of the wheel "
        "brings both back to where the knob was set."
    ),
    PITCH_MODE_RETURN: (
        "You can set the Pitch knob by hand, but once the wheel moves the "
        "knob goes wherever the wheel is, and letting go of the wheel "
        "brings it back to no bend."
    ),
}

#: How an instrument's samples are kept in memory, keyed by the stored value.
MEMORY_RAM = "ram"
MEMORY_DOWNSCALE = "downscale"
MEMORY_LAZY = "lazy"
MEMORY_MODES = {
    MEMORY_RAM: "Fully in RAM",
    MEMORY_DOWNSCALE: "Downscale",
    MEMORY_LAZY: "Decode on first use",
}
#: What each of them costs and buys, shown under the selector.
MEMORY_HINTS = {
    MEMORY_RAM: (
        "Every sample is decoded when the instrument loads and held exactly "
        "as recorded. The most memory, and nothing to wait for."
    ),
    MEMORY_LAZY: (
        "A sample is decoded the first time its key is played, so memory "
        "grows only with what you play and loading is instant. The first "
        "strike of each key may hesitate while its file is read."
    ),
}
#: The bit depths Downscale can hold samples at, and what to expect of each.
#: Only these three: memory comes in whole bytes, so a depth between them
#: would lose the detail and save nothing.
DOWNSCALE_HINTS = {
    24: (
        "Held at 24 bits: three quarters of the memory, and nothing lost "
        "from a 24-bit instrument. Each sounding note costs about half as "
        "much processor again, because 24-bit samples have to be unpacked "
        "as they are played."
    ),
    16: (
        "Held at 16 bits: half the memory. Exact for a 16-bit instrument; "
        "a 24-bit one loses only detail far below hearing."
    ),
    8: (
        "Held at 8 bits: a quarter of the memory, with a hiss you will hear "
        "under quiet notes."
    ),
}
#: Every depth is this far from the next, which is what the arrows step by.
DOWNSCALE_STEP = 8
DEFAULT_DOWNSCALE_BITS = 16

#: How fast the note lane may scroll, in pixels per second. The slow end
#: keeps a minute of playing in view on a tall window; the fast end makes
#: a quaver a hand's width.
MIN_SCROLL_SPEED = 20
MAX_SCROLL_SPEED = 600

#: The widest gap the note lane leaves between neighbouring bars.
MAX_BAR_GAP = 8

#: Which way the note lane's bars travel, keyed by the stored value.
LANE_DIRECTIONS = {
    "up": "Rise from the keys",
    "down": "Fall from the top",
}
DEFAULT_LANE_DIRECTION = "up"

#: The tempo a recording is written at. It changes nothing about when the
#: notes sound, only what a bar means to whatever opens the file.
MIN_TEMPO_BPM = 20
MAX_TEMPO_BPM = 300

#: How much playing the loop keeps for a clip, in seconds. Ten minutes of
#: events is still only a few thousand tuples.
MIN_LOOP_SECONDS = 5
MAX_LOOP_SECONDS = 600

#: The file dialog's filter when saving a clip somewhere by hand.
MIDI_FILE_FILTER = "MIDI files (*.mid);;All files (*)"

#: The folder recordings land in when none has been chosen: a folder of
#: the app's own under the desktop's music folder, or under home if the
#: desktop has no idea where music goes.
RECORDINGS_FOLDER_NAME = "PianoPlayer"

#: The fields a recording's file name may be built from, and what each is.
FILE_NAME_FIELDS = {
    "date": "the day, as 2026-09-27",
    "time": "the time of day, as 14-05-33",
    "device": "the MIDI device's name",
    "instrument": "the instrument's name",
}
DEFAULT_FILE_NAME = "Recording {date} {time}"


def default_recordings_folder() -> str:
    """Where recordings go until the user says otherwise."""
    music = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.MusicLocation
    ) or str(Path.home())
    return str(Path(music) / RECORDINGS_FOLDER_NAME)


#: What the Shortcuts tab says under its boxes until it has news.
SHORTCUTS_HINT = (
    "These work in a piano window. A shortcut needs Ctrl or Alt, or to be "
    "a function key: a plain letter or number is a note on the typing "
    "keyboard."
)

#: The file dialog's filter when browsing for an instrument.
SFZ_FILE_FILTER = "SFZ instruments (*.sfz);;All files (*)"

#: What the instrument list shows when the catalog is empty.
NO_INSTRUMENTS_TEXT = "No instruments found"

#: How entries sit under their heading in the instrument list.
INDENT = "    "

#: Section titles in the instrument list, keyed by where the entries came from.
#: What marks the bundled folder in the search-folder list. In front of
#: the path, since the end of a long one is off the edge of the list.
BUNDLED_FOLDER_PREFIX = "Bundled: "

SOURCE_TITLES = {
    loader.SOURCE_BUNDLED: "Bundled",
    loader.SOURCE_FOLDER: "Search folders",
    loader.SOURCE_RECENT: "Opened recently",
}


@dataclass(frozen=True)
class PianoRollSettings:
    """How the piano roll should look and which notes it covers."""

    first_note: int = LOWEST_NOTE
    last_note: int = HIGHEST_NOTE
    show_note_labels: bool = True
    highlight_color: str = "#4a90d9"
    #: Which characters the typing keyboard has on which keys: the `key`
    #: of one of `typing_keyboard.layouts()`.
    typing_layout: str = DEFAULT_LAYOUT.key

    @classmethod
    def load(cls) -> "PianoRollSettings":
        """Read the saved settings, falling back to the defaults."""
        stored = QSettings()
        defaults = cls()
        first_note = _stored_int(stored, "piano_roll/first_note", defaults.first_note)
        last_note = _stored_int(stored, "piano_roll/last_note", defaults.last_note)
        # A range the dialog could not have made -- backwards, too narrow,
        # off the end of the piano -- would draw no keyboard at all.
        fits = LOWEST_NOTE <= first_note <= last_note - MIN_KEY_SPAN
        if not (fits and last_note <= HIGHEST_NOTE):
            first_note, last_note = defaults.first_note, defaults.last_note
        return cls(
            first_note=first_note,
            last_note=last_note,
            show_note_labels=stored.value(
                "piano_roll/show_note_labels", defaults.show_note_labels, type=bool
            ),
            highlight_color=str(
                stored.value("piano_roll/highlight_color", defaults.highlight_color)
            ),
            # Through `layout_named`, so a layout that no longer exists
            # falls back to the default rather than being carried around.
            typing_layout=layout_named(
                str(stored.value("piano_roll/typing_layout", defaults.typing_layout))
            ).key,
        )

    def save(self) -> None:
        """Persist these settings for the next run."""
        stored = QSettings()
        stored.setValue("piano_roll/first_note", self.first_note)
        stored.setValue("piano_roll/last_note", self.last_note)
        stored.setValue("piano_roll/show_note_labels", self.show_note_labels)
        stored.setValue("piano_roll/highlight_color", self.highlight_color)
        stored.setValue("piano_roll/typing_layout", self.typing_layout)


@dataclass(frozen=True)
class NoteLaneSettings:
    """How the note lane above the keyboard draws what is held."""

    #: Whether the lane is shown at all. Off, the keyboard has the window.
    enabled: bool = True
    #: Which way bars travel: a key of `LANE_DIRECTIONS`.
    direction: str = DEFAULT_LANE_DIRECTION
    #: How fast bars travel, in pixels per second.
    speed: int = 120
    #: The bars' colour, or "" to use the piano roll's held-key colour.
    bar_color: str = ""
    background_color: str = "#1e1f24"
    #: Pixels of lane left between neighbouring bars.
    bar_gap: int = 2
    #: Draw soft notes fainter than loud ones.
    shade_by_velocity: bool = False
    #: Dissolve bars into the background as they reach the far end.
    fade_out: bool = False
    #: Rule a faint line across the lane for every second that passes.
    second_markers: bool = False
    #: Write each bar's note name on it, where there is room.
    note_names: bool = False

    @classmethod
    def load(cls) -> "NoteLaneSettings":
        """Read the saved settings, falling back to the defaults."""
        stored = QSettings()
        defaults = cls()

        def flag(key: str, default: bool) -> bool:
            return stored.value(f"note_lane/{key}", default, type=bool)

        direction = str(stored.value("note_lane/direction", defaults.direction))
        if direction not in LANE_DIRECTIONS:
            direction = defaults.direction
        return cls(
            enabled=flag("enabled", defaults.enabled),
            direction=direction,
            speed=_clamp(
                _stored_int(stored, "note_lane/speed", defaults.speed),
                MIN_SCROLL_SPEED,
                MAX_SCROLL_SPEED,
            ),
            bar_color=str(stored.value("note_lane/bar_color", defaults.bar_color)),
            background_color=str(
                stored.value("note_lane/background_color", defaults.background_color)
            ),
            bar_gap=_clamp(
                _stored_int(stored, "note_lane/bar_gap", defaults.bar_gap),
                0,
                MAX_BAR_GAP,
            ),
            shade_by_velocity=flag("shade_by_velocity", defaults.shade_by_velocity),
            fade_out=flag("fade_out", defaults.fade_out),
            second_markers=flag("second_markers", defaults.second_markers),
            note_names=flag("note_names", defaults.note_names),
        )

    def save(self) -> None:
        """Persist these settings for the next run."""
        stored = QSettings()
        for key, value in vars(self).items():
            stored.setValue(f"note_lane/{key}", value)


@dataclass(frozen=True)
class RecordingSettings:
    """Where and how the Record MIDI button and loop clips write what is played."""

    #: The folder recordings and clips are saved into; "" means the default.
    folder: str = ""
    #: The file's name without its extension, with `FILE_NAME_FIELDS` in
    #: braces filled in when it is written.
    file_name: str = DEFAULT_FILE_NAME
    #: The tempo the file is written at, so bars mean something in a DAW.
    tempo_bpm: int = 120
    #: Start the clock at the first note rather than at the button press.
    start_at_first_note: bool = True
    #: Keep the sustain pedal and every other controller, not just notes.
    record_controllers: bool = True
    record_pitch_bend: bool = True
    #: Show the folder in the file manager once a recording is saved.
    open_folder_when_done: bool = False
    #: How many seconds of the latest playing a clip holds.
    loop_seconds: int = 60
    #: Start the metronome when a recording starts, and stop it with it.
    click_with_recording: bool = False
    #: Start a recording made to the metronome on a click, not on the
    #: first note, so the file's bars fall where the clicks were.
    align_to_click: bool = True

    @property
    def folder_path(self) -> Path:
        """The folder recordings go into, the default when none is chosen."""
        return Path(self.folder or default_recordings_folder())

    @classmethod
    def load(cls) -> "RecordingSettings":
        """Read the saved settings, falling back to the defaults."""
        stored = QSettings()
        defaults = cls()

        def flag(key: str, default: bool) -> bool:
            return stored.value(f"recording/{key}", default, type=bool)

        return cls(
            folder=str(stored.value("recording/folder", defaults.folder)),
            file_name=str(stored.value("recording/file_name", defaults.file_name))
            or defaults.file_name,
            tempo_bpm=_clamp(
                _stored_int(stored, "recording/tempo_bpm", defaults.tempo_bpm),
                MIN_TEMPO_BPM,
                MAX_TEMPO_BPM,
            ),
            start_at_first_note=flag(
                "start_at_first_note", defaults.start_at_first_note
            ),
            record_controllers=flag("record_controllers", defaults.record_controllers),
            record_pitch_bend=flag("record_pitch_bend", defaults.record_pitch_bend),
            open_folder_when_done=flag(
                "open_folder_when_done", defaults.open_folder_when_done
            ),
            loop_seconds=_clamp(
                _stored_int(stored, "recording/loop_seconds", defaults.loop_seconds),
                MIN_LOOP_SECONDS,
                MAX_LOOP_SECONDS,
            ),
            click_with_recording=flag(
                "click_with_recording", defaults.click_with_recording
            ),
            align_to_click=flag("align_to_click", defaults.align_to_click),
        )

    def save(self) -> None:
        """Persist these settings for the next run."""
        stored = QSettings()
        for key, value in vars(self).items():
            stored.setValue(f"recording/{key}", value)


def choose_clip_path(
    parent: QWidget | None, settings: RecordingSettings
) -> Path | None:
    """Ask where a clip should go, starting in the recordings folder.

    Returns None when the dialog is cancelled.
    """
    chosen, _filter = QFileDialog.getSaveFileName(
        parent, "Save Clip", str(settings.folder_path), MIDI_FILE_FILTER
    )
    return Path(chosen) if chosen else None


def _clamp(value: int, low: int, high: int) -> int:
    """Pull a stored number back inside the range its control allows."""
    return max(low, min(high, value))


def _stored_int(stored: QSettings, key: str, default: int) -> int:
    """Read a whole number, taking the default for anything that is not one.

    The settings file can be edited by hand, and a slip there -- a word, a
    blank -- must not be what keeps a window from opening.
    """
    try:
        return int(float(stored.value(key, default)))
    except (TypeError, ValueError, OverflowError):
        return default


@dataclass(frozen=True)
class KnobSettings:
    """How the knob strip behaves, beyond where each knob is set.

    The knobs' own values and ranges are theirs to remember; this is what
    is left over.
    """

    #: What the pitch wheel does to the Pitch knob, one of `PITCH_MODES`.
    pitch_mode: str = PITCH_MODE_OFFSET

    @classmethod
    def load(cls) -> "KnobSettings":
        """Read the saved settings, falling back to the defaults."""
        mode = str(QSettings().value("knobs/pitch_mode", cls().pitch_mode))
        return cls(pitch_mode=mode if mode in PITCH_MODES else cls().pitch_mode)

    def save(self) -> None:
        """Persist the settings for the next run."""
        QSettings().setValue("knobs/pitch_mode", self.pitch_mode)


@dataclass(frozen=True)
class SoundSettings:
    """Playback settings that the sampler reads."""

    #: Presses softer than this are raised to it. 1 leaves velocity alone.
    min_velocity: int = MIN_VELOCITY_FLOOR
    #: Reverb amount as a percentage, 0 to 100.
    reverb_percent: int = 25
    #: How samples are kept in memory, one of `MEMORY_MODES`.
    memory_mode: str = MEMORY_RAM
    #: The bit depth Downscale holds them at, one of `DOWNSCALE_HINTS`.
    #: Remembered whatever the mode, so switching away and back keeps it.
    downscale_bits: int = DEFAULT_DOWNSCALE_BITS

    @property
    def reverb_mix(self) -> float:
        """The reverb amount as the 0-1 fraction the engine wants."""
        return self.reverb_percent / MAX_REVERB_PERCENT

    def engine_config(self) -> EngineConfig:
        """Build an engine's starting state, as these settings want it.

        Used for the first engine and for every one swapped in after, so a
        newly chosen instrument starts with the same velocity floor rather
        than the engine's own default.
        """
        downscaled = self.memory_mode == MEMORY_DOWNSCALE
        return EngineConfig(
            min_velocity=self.min_velocity,
            reverb_mix=self.reverb_mix,
            preload=self.memory_mode != MEMORY_LAZY,
            sample_bits=self.downscale_bits if downscaled else 32,
        )

    @classmethod
    def load(cls) -> "SoundSettings":
        """Read the saved settings, falling back to the defaults."""
        stored = QSettings()
        defaults = cls()
        return cls(
            min_velocity=_clamp(
                _stored_int(stored, "sound/min_velocity", defaults.min_velocity),
                MIN_VELOCITY_FLOOR,
                MAX_VELOCITY_FLOOR,
            ),
            reverb_percent=_stored_int(
                stored, "sound/reverb_percent", defaults.reverb_percent
            ),
            memory_mode=_known_memory_mode(
                str(stored.value("sound/memory_mode", defaults.memory_mode))
            ),
            downscale_bits=_nearest_downscale_bits(
                _stored_int(stored, "sound/downscale_bits", defaults.downscale_bits)
            ),
        )

    def save(self) -> None:
        """Persist the velocity floor and the memory mode for the next run.

        The reverb percentage is the Reverb knob's to save. It is read here so
        a new engine starts where the knob is; writing it back would undo any
        turn of the knob since these settings were loaded.
        """
        stored = QSettings()
        stored.setValue("sound/min_velocity", self.min_velocity)
        stored.setValue("sound/memory_mode", self.memory_mode)
        stored.setValue("sound/downscale_bits", self.downscale_bits)


def _known_memory_mode(mode: str) -> str:
    """Fall back to the default for a stored mode this version has no name for."""
    return mode if mode in MEMORY_MODES else MEMORY_RAM


def _nearest_downscale_bits(bits: int) -> int:
    """Settle any number on the bit depth nearest it that samples can be held at."""
    return min(DOWNSCALE_HINTS, key=lambda depth: abs(depth - bits))


class SettingsDialog(QDialog):
    """A separate window for editing the piano roll, sound and instrument.

    Changes apply live: every edit emits `settings_changed` so the piano roll
    updates while the dialog is still open.

    The instrument is different: the dialog does not load anything itself.
    Picking one emits `instrument_chosen`, and whoever owns the engine loads
    it and calls `set_instrument` with what is now playing -- so the selector
    always shows the truth, and snaps back if a load fails.

    How samples are kept in memory is decided when an instrument is loaded,
    so changing that saves the choice and then asks, the same way, for the
    instrument now playing to be loaded again.
    """

    settings_changed = Signal(PianoRollSettings)
    sound_changed = Signal(SoundSettings)
    lane_changed = Signal(NoteLaneSettings)
    recording_changed = Signal(RecordingSettings)
    #: The loop should be saved as a clip: to a `Path`, or to the
    #: recordings folder under its own name when None.
    clip_requested = Signal(object)
    #: A `Path` the user wants loaded.
    instrument_chosen = Signal(object)
    #: Every shortcut as it now stands, as `shortcuts.load` returns them.
    shortcuts_changed = Signal(dict)
    knobs_changed = Signal(KnobSettings)
    #: A knob's range was set here: its key, then the new ends. Already
    #: remembered; whoever has the knob on screen moves it to match.
    knob_range_changed = Signal(str, float, float)

    def __init__(
        self,
        settings: PianoRollSettings,
        sound: SoundSettings | None = None,
        instrument: Path | None = None,
        lane: NoteLaneSettings | None = None,
        recording: RecordingSettings | None = None,
        knob_specs: list[KnobSpec] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self._knobs = KnobSettings.load()
        #: Each knob as it was specified, before any range of the user's.
        self._knob_specs = list(knob_specs or [])
        self._settings = settings
        self._sound = sound or SoundSettings()
        self._lane = lane or NoteLaneSettings()
        self._recording = recording or RecordingSettings()
        self._instrument = instrument
        self._syncing_instrument = False
        self._syncing_lane = False
        self._syncing_recording = False

        self.first_note_spin = QSpinBox()
        self.first_note_spin.setRange(LOWEST_NOTE, HIGHEST_NOTE - MIN_KEY_SPAN)
        self.first_note_spin.setValue(settings.first_note)
        self.first_note_spin.valueChanged.connect(self._on_first_note_changed)

        self.last_note_spin = QSpinBox()
        self.last_note_spin.setRange(LOWEST_NOTE + MIN_KEY_SPAN, HIGHEST_NOTE)
        self.last_note_spin.setValue(settings.last_note)
        self.last_note_spin.valueChanged.connect(self._on_last_note_changed)

        self.labels_check = QCheckBox("Label each C key")
        self.labels_check.setChecked(settings.show_note_labels)
        self.labels_check.toggled.connect(self._on_labels_toggled)

        self.color_button = QPushButton()
        self.color_button.clicked.connect(self._choose_color)

        self.layout_combo = QComboBox()
        for layout in layouts():
            self.layout_combo.addItem(layout.name, layout.key)
        self.layout_combo.setToolTip(
            "Which characters your typing keyboard has on which keys, so "
            "each key plays the right note."
        )
        self._select_layout(settings.typing_layout)
        self.layout_combo.currentIndexChanged.connect(self._on_layout_changed)

        roll_form = QFormLayout()
        roll_form.addRow("Lowest note:", self.first_note_spin)
        roll_form.addRow("Highest note:", self.last_note_spin)
        roll_form.addRow("Held-key color:", self.color_button)
        roll_form.addRow("", self.labels_check)
        roll_form.addRow("Typing keyboard:", self.layout_combo)
        roll_group = QGroupBox("Piano roll")
        roll_group.setLayout(roll_form)

        self.min_velocity_spin = QSpinBox()
        self.min_velocity_spin.setRange(MIN_VELOCITY_FLOOR, MAX_VELOCITY_FLOOR)
        self.min_velocity_spin.setValue(self._sound.min_velocity)
        self.min_velocity_spin.setToolTip(
            "Presses softer than this play at this velocity instead, so a "
            "light touch still sounds. 1 leaves velocity untouched."
        )
        self.min_velocity_spin.valueChanged.connect(self._on_min_velocity_changed)

        self.memory_combo = QComboBox()
        for mode, title in MEMORY_MODES.items():
            self.memory_combo.addItem(title, mode)
        self.memory_combo.setToolTip(
            "How the instrument's samples are kept in memory. Changing this "
            "loads the instrument again."
        )
        self.memory_combo.currentIndexChanged.connect(self._on_memory_mode_changed)

        self.downscale_bits_spin = QSpinBox()
        depths = sorted(DOWNSCALE_HINTS)
        self.downscale_bits_spin.setRange(depths[0], depths[-1])
        self.downscale_bits_spin.setSingleStep(DOWNSCALE_STEP)
        self.downscale_bits_spin.setSuffix(" bit")
        self.downscale_bits_spin.setToolTip(
            "The bit depth samples are held at when downscaled: 24, 16 or 8.\n"
            "24 bit keeps full quality at three quarters of the memory, but "
            "uses more processor while notes are sounding -- about half as "
            "much again per note -- because the samples are unpacked as "
            "they are played. 16 and 8 bit cost nothing extra to play."
        )
        # Not on every keystroke: a number being typed is not yet a choice,
        # and each choice is an instrument loaded.
        self.downscale_bits_spin.setKeyboardTracking(False)
        self.downscale_bits_spin.valueChanged.connect(self._on_downscale_bits_changed)

        self.memory_hint = QLabel()
        self.memory_hint.setStyleSheet("color: gray;")
        self.memory_hint.setWordWrap(True)

        sound_form = QFormLayout()
        sound_form.addRow("Minimum velocity:", self.min_velocity_spin)
        sound_form.addRow("Samples in memory:", self.memory_combo)
        sound_form.addRow("Downscale to:", self.downscale_bits_spin)
        sound_form.addRow("", self.memory_hint)
        sound_group = QGroupBox("Sound")
        sound_group.setLayout(sound_form)

        instrument_group = self._create_instrument_group()
        lane_group = self._create_lane_group()
        recording_group = self._create_recording_group()
        shortcuts_group = self._create_shortcuts_group()
        knobs_group = self._create_knobs_group()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.RestoreDefaults
            | QDialogButtonBox.StandardButton.Close
        )
        buttons.rejected.connect(self.reject)
        restore = buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults)
        restore.clicked.connect(self._restore_defaults)

        # One tab per group: stacked, they run past the height of a screen.
        self.tabs = QTabWidget()
        for title, group in (
            ("Instrument", instrument_group),
            ("Piano roll", roll_group),
            ("Note lane", lane_group),
            ("Sound", sound_group),
            ("Knobs", knobs_group),
            ("Recording", recording_group),
            ("Shortcuts", shortcuts_group),
        ):
            group.setTitle("")
            group.setFlat(True)
            self.tabs.addTab(_tab_page(group), title)

        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        layout.addWidget(buttons)

        self._update_color_button()
        self._update_note_labels()
        self._update_min_velocity_label()
        self._show_memory_settings()
        self.refresh_instruments()

    def _create_instrument_group(self) -> QGroupBox:
        """Build the selector, its buttons and the search-folder list."""
        self.instrument_combo = QComboBox()
        self.instrument_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.instrument_combo.setMinimumContentsLength(24)
        self.instrument_combo.setToolTip(
            "Every SFZ found under the bundled folder and your search folders, "
            "plus the ones you have opened by hand recently."
        )
        self.instrument_combo.currentIndexChanged.connect(
            self._on_instrument_index_changed
        )

        self.refresh_instruments_button = QPushButton("Refresh")
        self.refresh_instruments_button.setToolTip(
            "Look through the folders again for instruments added since."
        )
        self.refresh_instruments_button.clicked.connect(self.refresh_instruments)

        self.browse_instrument_button = QPushButton("Browse...")
        self.browse_instrument_button.setToolTip(
            "Open an SFZ from anywhere. It is added to the list for next time."
        )
        self.browse_instrument_button.clicked.connect(self._browse_instrument)

        selector_row = QHBoxLayout()
        selector_row.addWidget(self.instrument_combo, stretch=1)
        selector_row.addWidget(self.refresh_instruments_button)
        selector_row.addWidget(self.browse_instrument_button)

        self.instrument_status = QLabel()
        self.instrument_status.setStyleSheet("color: gray;")
        self.instrument_status.setWordWrap(True)
        self.instrument_status.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )

        self.folder_list = QListWidget()
        self.folder_list.setToolTip(
            "Folders searched for instruments: the bundled one, which is "
            "always searched, and the ones you add. Every .sfz under them, "
            "however deep, is offered."
        )
        self.folder_list.setMaximumHeight(72)
        self.folder_list.itemSelectionChanged.connect(self._update_folder_buttons)

        self.add_folder_button = QPushButton("Add folder...")
        self.add_folder_button.clicked.connect(self._add_folder)
        self.remove_folder_button = QPushButton("Remove")
        self.remove_folder_button.clicked.connect(self._remove_folder)
        self.open_folder_button = QPushButton("Open folder")
        self.open_folder_button.setToolTip(
            "Show the selected folder in the file manager, to put "
            "instruments in it. Refresh finds them afterwards."
        )
        self.open_folder_button.clicked.connect(self._open_folder)

        folder_buttons = QHBoxLayout()
        folder_buttons.addWidget(self.add_folder_button)
        folder_buttons.addWidget(self.remove_folder_button)
        folder_buttons.addWidget(self.open_folder_button)
        folder_buttons.addStretch()

        form = QFormLayout()
        form.addRow("Instrument:", selector_row)
        form.addRow("", self.instrument_status)
        form.addRow("Search folders:", self.folder_list)
        form.addRow("", folder_buttons)
        group = QGroupBox("Instrument")
        group.setLayout(form)
        return group

    def _create_lane_group(self) -> QGroupBox:
        """Build the note lane's controls, each applying as it is touched."""
        self.lane_enabled_check = QCheckBox("Show the note lane")
        self.lane_enabled_check.setToolTip(
            "The lane above the keys, where every note you hold grows into a "
            "bar. Off, the keyboard has the window to itself."
        )
        self.lane_enabled_check.toggled.connect(lambda on: self._apply_lane(enabled=on))

        self.lane_direction_combo = QComboBox()
        for key, name in LANE_DIRECTIONS.items():
            self.lane_direction_combo.addItem(name, key)
        self.lane_direction_combo.setToolTip(
            "Whether bars grow up out of the keys and climb away, or fall "
            "from the top and land on them."
        )
        self.lane_direction_combo.currentIndexChanged.connect(
            self._on_lane_direction_changed
        )

        self.lane_speed_spin = QSpinBox()
        self.lane_speed_spin.setRange(MIN_SCROLL_SPEED, MAX_SCROLL_SPEED)
        self.lane_speed_spin.setSuffix(" px/s")
        self.lane_speed_spin.setToolTip(
            "How fast bars travel. Slower keeps more of what you played in "
            "view; faster stretches short notes out so they can be read."
        )
        self.lane_speed_spin.valueChanged.connect(
            lambda value: self._apply_lane(speed=value)
        )

        self.lane_gap_spin = QSpinBox()
        self.lane_gap_spin.setRange(0, MAX_BAR_GAP)
        self.lane_gap_spin.setSuffix(" px")
        self.lane_gap_spin.setToolTip(
            "Lane left between neighbouring bars, so a chord reads as "
            "separate notes. 0 lets them touch."
        )
        self.lane_gap_spin.valueChanged.connect(
            lambda value: self._apply_lane(bar_gap=value)
        )

        self.lane_match_keys_check = QCheckBox("Same as held keys")
        self.lane_match_keys_check.setToolTip(
            "Colour bars the way the keys light up, so the two always agree."
        )
        self.lane_match_keys_check.toggled.connect(self._on_lane_match_keys_toggled)
        self.lane_color_button = QPushButton()
        self.lane_color_button.clicked.connect(self._choose_lane_color)
        bar_color_row = QHBoxLayout()
        bar_color_row.addWidget(self.lane_color_button)
        bar_color_row.addWidget(self.lane_match_keys_check)

        self.lane_background_button = QPushButton()
        self.lane_background_button.clicked.connect(self._choose_lane_background)

        self.lane_velocity_check = QCheckBox("Shade bars by how hard the key was hit")
        self.lane_velocity_check.setToolTip(
            "Soft notes draw fainter and loud ones full strength, in four steps."
        )
        self.lane_velocity_check.toggled.connect(
            lambda on: self._apply_lane(shade_by_velocity=on)
        )
        self.lane_fade_check = QCheckBox("Fade bars out as they leave")
        self.lane_fade_check.setToolTip(
            "Bars dissolve into the background over the far end of the lane "
            "instead of being cut off at the edge."
        )
        self.lane_fade_check.toggled.connect(lambda on: self._apply_lane(fade_out=on))
        self.lane_markers_check = QCheckBox("Rule a line every second")
        self.lane_markers_check.setToolTip(
            "Faint lines travel with the bars one second apart, so a bar's "
            "length can be read as time."
        )
        self.lane_markers_check.toggled.connect(
            lambda on: self._apply_lane(second_markers=on)
        )
        self.lane_names_check = QCheckBox("Write note names on bars")
        self.lane_names_check.setToolTip(
            "Each bar is labelled with the note it sounded, where there is "
            "room for the letters."
        )
        self.lane_names_check.toggled.connect(
            lambda on: self._apply_lane(note_names=on)
        )

        form = QFormLayout()
        form.addRow("", self.lane_enabled_check)
        form.addRow("Bars move:", self.lane_direction_combo)
        form.addRow("Speed:", self.lane_speed_spin)
        form.addRow("Bar color:", bar_color_row)
        form.addRow("Background:", self.lane_background_button)
        form.addRow("Gap between bars:", self.lane_gap_spin)
        for check in (
            self.lane_velocity_check,
            self.lane_fade_check,
            self.lane_markers_check,
            self.lane_names_check,
        ):
            form.addRow("", check)
        group = QGroupBox("Note lane")
        group.setLayout(form)
        self._show_lane_settings()
        return group

    def _create_recording_group(self) -> QGroupBox:
        """Build the Record MIDI button's controls, each applying as it is touched."""
        self.recording_folder_edit = QLineEdit()
        self.recording_folder_edit.setPlaceholderText(default_recordings_folder())
        self.recording_folder_edit.setToolTip(
            "Where recordings and clips are saved. Left empty, they go to a "
            "PianoPlayer folder in your music folder. It is created when "
            "first needed."
        )
        self.recording_folder_edit.editingFinished.connect(
            self._on_recording_folder_edited
        )
        self.recording_browse_button = QPushButton("Browse...")
        self.recording_browse_button.clicked.connect(self._browse_recording_folder)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.recording_folder_edit, stretch=1)
        folder_row.addWidget(self.recording_browse_button)

        self.recording_name_edit = QLineEdit()
        fields = "\n".join(
            f"  {{{field}}}  {meaning}" for field, meaning in FILE_NAME_FIELDS.items()
        )
        self.recording_name_edit.setToolTip(
            "The file's name, without .mid. These are filled in when it is "
            f"saved:\n{fields}\nA name already taken gets a number after it."
        )
        self.recording_name_edit.editingFinished.connect(self._on_recording_name_edited)

        self.recording_tempo_spin = QSpinBox()
        self.recording_tempo_spin.setRange(MIN_TEMPO_BPM, MAX_TEMPO_BPM)
        self.recording_tempo_spin.setSuffix(" bpm")
        self.recording_tempo_spin.setToolTip(
            "The tempo written into the file. Notes sound exactly when you "
            "played them either way; this only sets where the bar lines fall "
            "when the file is opened in a sequencer."
        )
        self.recording_tempo_spin.valueChanged.connect(
            lambda value: self._apply_recording(tempo_bpm=value)
        )

        self.recording_first_note_check = QCheckBox("Start the clock at the first note")
        self.recording_first_note_check.setToolTip(
            "Trim the silence between pressing Record and starting to play. "
            "Off, the file starts when the button was pressed."
        )
        self.recording_first_note_check.toggled.connect(
            lambda on: self._apply_recording(start_at_first_note=on)
        )
        self.recording_controllers_check = QCheckBox(
            "Record the pedal and other controllers"
        )
        self.recording_controllers_check.setToolTip(
            "Keep the sustain pedal, mod wheel and every other controller the "
            "device sends, so the file plays back the way it sounded."
        )
        self.recording_controllers_check.toggled.connect(
            lambda on: self._apply_recording(record_controllers=on)
        )
        self.recording_bend_check = QCheckBox("Record the pitch wheel")
        self.recording_bend_check.toggled.connect(
            lambda on: self._apply_recording(record_pitch_bend=on)
        )
        self.recording_open_check = QCheckBox(
            "Show the folder when a recording is saved"
        )
        self.recording_open_check.toggled.connect(
            lambda on: self._apply_recording(open_folder_when_done=on)
        )

        self.loop_length_spin = QSpinBox()
        self.loop_length_spin.setRange(MIN_LOOP_SECONDS, MAX_LOOP_SECONDS)
        self.loop_length_spin.setSuffix(" s")
        self.loop_length_spin.setToolTip(
            "Everything you play is kept for this long, recording or not, "
            "so the last stretch can be saved with Save previous MIDI."
        )
        self.loop_length_spin.valueChanged.connect(
            lambda value: self._apply_recording(loop_seconds=value)
        )
        self.save_clip_button = QPushButton()
        self.save_clip_button.setToolTip(
            "Save what is in the loop to the recordings folder, named like a "
            'recording with "clip" after it.'
        )
        self.save_clip_button.clicked.connect(lambda: self.clip_requested.emit(None))
        self.save_clip_as_button = QPushButton("Save previous MIDI as...")
        self.save_clip_as_button.setToolTip(
            "Choose where the loop is saved and what it is called."
        )
        self.save_clip_as_button.clicked.connect(self._save_clip_as)
        clip_row = QHBoxLayout()
        clip_row.addWidget(self.save_clip_button)
        clip_row.addWidget(self.save_clip_as_button)
        clip_row.addStretch()

        form = QFormLayout()
        form.addRow("Save to:", folder_row)
        form.addRow("File name:", self.recording_name_edit)
        form.addRow("Tempo:", self.recording_tempo_spin)
        for check in (
            self.recording_first_note_check,
            self.recording_controllers_check,
            self.recording_bend_check,
            self.recording_open_check,
        ):
            form.addRow("", check)
        form.addRow("Loop length:", self.loop_length_spin)
        form.addRow("", clip_row)
        group = QGroupBox("Recording")
        group.setLayout(form)
        self._show_recording_settings()
        return group

    @property
    def settings(self) -> PianoRollSettings:
        """The piano roll settings as currently edited."""
        return self._settings

    @property
    def recording(self) -> RecordingSettings:
        """The recording settings as currently edited."""
        return self._recording

    @property
    def lane(self) -> NoteLaneSettings:
        """The note lane settings as currently edited."""
        return self._lane

    @property
    def sound(self) -> SoundSettings:
        """The sound settings as currently edited."""
        return self._sound

    @property
    def instrument(self) -> Path | None:
        """The instrument the selector shows as loaded."""
        return self._instrument

    def instrument_paths(self) -> list[Path]:
        """Every instrument the selector offers, top to bottom."""
        return [
            path
            for index in range(self.instrument_combo.count())
            if (path := self.instrument_combo.itemData(index)) is not None
        ]

    # -- the instrument ----------------------------------------------------

    def set_instrument(self, path: Path | None) -> None:
        """Show `path` as the instrument now playing.

        Called by the engine's owner after a load. A file the list does not
        know yet -- one just opened by hand -- prompts a rescan, so it shows
        up under its own name rather than as a stray.
        """
        self._instrument = path
        if path is not None and path not in self.instrument_paths():
            self.refresh_instruments()
        else:
            self._select_instrument(path)
        self._update_instrument_status()

    def refresh_instruments(self) -> None:
        """Rescan the folders and rebuild the list, keeping the selection."""
        entries = loader.catalog()
        default = loader.find_default_instrument()

        self._syncing_instrument = True
        try:
            self.instrument_combo.clear()
            previous_source: str | None = None
            previous_library: str | None = None
            for entry in entries:
                if entry.source != previous_source:
                    if previous_source is not None:
                        self.instrument_combo.insertSeparator(
                            self.instrument_combo.count()
                        )
                    self._add_heading(SOURCE_TITLES[entry.source])
                    previous_source, previous_library = entry.source, None
                if entry.library is not None and entry.library != previous_library:
                    self._add_heading(f"{INDENT}{entry.library}")
                previous_library = entry.library
                label = f"{INDENT}{entry.short_label}"
                if entry.path == default:
                    label += "  (default)"
                self.instrument_combo.addItem(label, entry.path)
                self.instrument_combo.setItemData(
                    self.instrument_combo.count() - 1,
                    str(entry.path),
                    Qt.ItemDataRole.ToolTipRole,
                )
            # A loaded instrument the scan did not find still has to be shown.
            if self._instrument is not None and self._instrument not in {
                entry.path for entry in entries
            }:
                if entries:
                    self.instrument_combo.insertSeparator(self.instrument_combo.count())
                self._add_heading("Loaded from elsewhere")
                self.instrument_combo.addItem(
                    f"{INDENT}{self._instrument.stem}", self._instrument
                )
            if self.instrument_combo.count() == 0:
                self._add_heading(NO_INSTRUMENTS_TEXT)
        finally:
            self._syncing_instrument = False

        self.instrument_combo.setEnabled(bool(self.instrument_paths()))
        self._select_instrument(self._instrument)

        self.folder_list.clear()
        # The bundled folder heads the list: it is searched like the others,
        # and showing it is how it gets opened to put an instrument in.
        for folder in (loader.ASSETS_DIR, *loader.search_folders()):
            bundled = folder == loader.ASSETS_DIR
            item = QListWidgetItem(
                f"{BUNDLED_FOLDER_PREFIX if bundled else ''}{folder}"
            )
            item.setData(Qt.ItemDataRole.UserRole, folder)
            if bundled:
                item.setToolTip("Ships with PianoPlayer and is always searched.")
            elif not folder.is_dir():
                item.setForeground(QColor("gray"))
                item.setToolTip("This folder is missing right now.")
            self.folder_list.addItem(item)
        self._update_folder_buttons()
        self._update_instrument_status()

    def _add_heading(self, title: str) -> None:
        """Add a non-selectable section title to the instrument list."""
        self.instrument_combo.addItem(title, None)
        index = self.instrument_combo.count() - 1
        model = self.instrument_combo.model()
        item = model.item(index)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        font = item.font()
        font.setBold(True)
        item.setFont(font)

    def _index_of(self, path: Path | None) -> int:
        """Return the list index holding a path, or -1.

        Not `findData`: Qt compares Python objects by identity there, so a
        `Path` built elsewhere is never found.
        """
        if path is None:
            return -1
        for index in range(self.instrument_combo.count()):
            if self.instrument_combo.itemData(index) == path:
                return index
        return -1

    def _select_instrument(self, path: Path | None) -> None:
        """Point the selector at a path without asking anyone to load it."""
        index = self._index_of(path)
        self._syncing_instrument = True
        try:
            self.instrument_combo.setCurrentIndex(index)
        finally:
            self._syncing_instrument = False

    def _on_instrument_index_changed(self, index: int) -> None:
        if self._syncing_instrument or index < 0:
            return
        path = self.instrument_combo.itemData(index)
        if path is None or path == self._instrument:
            return
        self.instrument_chosen.emit(path)
        # The owner has either loaded it and told us, or failed and not: show
        # whichever is true rather than what was clicked.
        self._select_instrument(self._instrument)
        self._update_instrument_status()

    def _browse_instrument(self) -> None:
        start = str(self._instrument.parent) if self._instrument is not None else ""
        chosen, _filter = QFileDialog.getOpenFileName(
            self, "Open Instrument", start, SFZ_FILE_FILTER
        )
        if not chosen:
            return
        path = Path(chosen)
        if path != self._instrument:
            self.instrument_chosen.emit(path)

    def _add_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Search this folder for instruments"
        )
        if chosen and loader.add_search_folder(Path(chosen)):
            self.refresh_instruments()

    def _remove_folder(self) -> None:
        for folder in self._selected_folders():
            loader.remove_search_folder(folder)
        self.refresh_instruments()

    def _open_folder(self) -> None:
        """Show the selected folder in the file manager."""
        for folder in self._selected_folders():
            if folder.is_dir():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _selected_folders(self) -> list[Path]:
        return [
            item.data(Qt.ItemDataRole.UserRole)
            for item in self.folder_list.selectedItems()
        ]

    def _update_folder_buttons(self) -> None:
        selected = self._selected_folders()
        # The bundled folder is not the user's to take off the list.
        self.remove_folder_button.setEnabled(
            bool(selected) and loader.ASSETS_DIR not in selected
        )
        self.open_folder_button.setEnabled(any(f.is_dir() for f in selected))

    def _update_instrument_status(self) -> None:
        count = len(self.instrument_paths())
        found = f"{count} instrument{'s' if count != 1 else ''} found."
        if self._instrument is None:
            self.instrument_status.setText(f"{found} Nothing is loaded.")
        else:
            self.instrument_status.setText(f"{found} Playing {self._instrument}")

    # -- slots -------------------------------------------------------------

    def _on_first_note_changed(self, value: int) -> None:
        # Keep the range valid without fighting the user's edit.
        if value > self._settings.last_note - MIN_KEY_SPAN:
            self.last_note_spin.setValue(value + MIN_KEY_SPAN)
        self._apply(first_note=value)

    def _on_last_note_changed(self, value: int) -> None:
        if value < self._settings.first_note + MIN_KEY_SPAN:
            self.first_note_spin.setValue(value - MIN_KEY_SPAN)
        self._apply(last_note=value)

    def _on_labels_toggled(self, checked: bool) -> None:
        self._apply(show_note_labels=checked)

    def _on_layout_changed(self, index: int) -> None:
        key = self.layout_combo.itemData(index)
        if key is not None:
            self._apply(typing_layout=str(key))

    def _on_min_velocity_changed(self, value: int) -> None:
        if value == self._sound.min_velocity:
            return
        self._sound = replace(self._sound, min_velocity=value)
        self._sound.save()
        self._update_min_velocity_label()
        self.sound_changed.emit(self._sound)

    def _on_memory_mode_changed(self, index: int) -> None:
        mode = self.memory_combo.itemData(index)
        if mode is not None:
            self._apply_memory(memory_mode=str(mode))

    def _on_downscale_bits_changed(self, value: int) -> None:
        self._apply_memory(downscale_bits=_nearest_downscale_bits(value))

    def _apply_memory(self, **changes: object) -> None:
        """Adopt a change to how samples are held, and have it take effect.

        The engine's owner reads the saved settings when it loads, so the
        choice is saved first and the instrument now playing asked for
        again. The bit depth alone changes nothing unless it is in use.
        """
        before = self._sound
        self._sound = replace(before, **changes)
        self._show_memory_settings()
        if self._sound == before:
            return
        self._sound.save()
        self.sound_changed.emit(self._sound)
        if self._instrument is not None and (
            self._sound.engine_config() != before.engine_config()
        ):
            self.instrument_chosen.emit(self._instrument)

    def _show_memory_settings(self) -> None:
        """Make the memory controls show the settings, without re-applying."""
        sound = self._sound
        downscaled = sound.memory_mode == MEMORY_DOWNSCALE
        for widget in (self.memory_combo, self.downscale_bits_spin):
            widget.blockSignals(True)
        try:
            self.memory_combo.setCurrentIndex(
                self.memory_combo.findData(sound.memory_mode)
            )
            self.downscale_bits_spin.setValue(sound.downscale_bits)
        finally:
            for widget in (self.memory_combo, self.downscale_bits_spin):
                widget.blockSignals(False)
        self.downscale_bits_spin.setEnabled(downscaled)
        self.memory_hint.setText(
            DOWNSCALE_HINTS[sound.downscale_bits]
            if downscaled
            else MEMORY_HINTS[sound.memory_mode]
        )

    def _choose_color(self) -> None:
        chosen = QColorDialog.getColor(
            QColor(self._settings.highlight_color), self, "Held-key color"
        )
        if chosen.isValid():
            self._apply(highlight_color=chosen.name())

    def _restore_defaults(self) -> None:
        defaults = PianoRollSettings()
        self.first_note_spin.setValue(defaults.first_note)
        self.last_note_spin.setValue(defaults.last_note)
        self.labels_check.setChecked(defaults.show_note_labels)
        self._select_layout(defaults.typing_layout)
        self._apply(**vars(defaults))
        self.min_velocity_spin.setValue(SoundSettings().min_velocity)
        self._apply_memory(
            memory_mode=SoundSettings().memory_mode,
            downscale_bits=SoundSettings().downscale_bits,
        )
        self._apply_lane(**vars(NoteLaneSettings()))
        self._apply_recording(**vars(RecordingSettings()))
        self._set_shortcuts(shortcuts.defaults())
        self._select_pitch_mode(KnobSettings().pitch_mode)
        self._apply_knobs(pitch_mode=KnobSettings().pitch_mode)
        self._reset_knob_ranges()

    # -- knobs -------------------------------------------------------------

    def _create_knobs_group(self) -> QGroupBox:
        """Build the pitch wheel's mode and a range for every knob."""
        self.pitch_mode_combo = QComboBox()
        for mode, title in PITCH_MODES.items():
            self.pitch_mode_combo.addItem(title, mode)
        self.pitch_mode_combo.setToolTip(
            "What the pitch wheel does to the Pitch knob, and where the "
            "pitch goes when the wheel is let go."
        )
        self.pitch_mode_hint = QLabel()
        self.pitch_mode_hint.setStyleSheet("color: gray;")
        self.pitch_mode_hint.setWordWrap(True)
        self._select_pitch_mode(self._knobs.pitch_mode)
        self.pitch_mode_combo.currentIndexChanged.connect(self._on_pitch_mode_changed)

        form = QFormLayout()
        form.addRow("Pitch wheel:", self.pitch_mode_combo)
        form.addRow("", self.pitch_mode_hint)

        self.range_lows: dict[str, QDoubleSpinBox] = {}
        self.range_highs: dict[str, QDoubleSpinBox] = {}
        grid = QGridLayout()
        for column, heading in enumerate(("Knob", "Range from", "to")):
            grid.addWidget(QLabel(heading), 0, column)
        for row, spec in enumerate(self._knob_specs, start=1):
            low, high = QDoubleSpinBox(), QDoubleSpinBox()
            for box, end in ((low, "low"), (high, "high")):
                box.setDecimals(spec.decimals)
                box.setSingleStep(spec.step)
                # Not on every keystroke: a number half typed would pull the
                # knob about, and could shut the other end out of its own box.
                box.setKeyboardTracking(False)
                box.valueChanged.connect(
                    lambda value, key=spec.key, end=end: self._on_knob_range_changed(
                        key, **{end: value}
                    )
                )
            self.range_lows[spec.key], self.range_highs[spec.key] = low, high
            grid.addWidget(QLabel(spec.label), row, 0)
            grid.addWidget(low, row, 1)
            grid.addWidget(high, row, 2)
        grid.setColumnStretch(0, 1)

        self.range_hint = QLabel(
            "How far each knob turns. The dial, the mod wheel and a "
            "controller mapped to a knob all travel its whole range, so a "
            "narrower one gives finer control. The pitch wheel bends as far "
            "as the Pitch knob's range."
        )
        self.range_hint.setStyleSheet("color: gray;")
        self.range_hint.setWordWrap(True)
        self.reset_ranges_button = QPushButton("Reset ranges")
        self.reset_ranges_button.setToolTip(
            "Give every knob back the range it came with."
        )
        self.reset_ranges_button.clicked.connect(self._reset_knob_ranges)
        reset_row = QHBoxLayout()
        reset_row.addStretch()
        reset_row.addWidget(self.reset_ranges_button)

        layout = QVBoxLayout()
        layout.addLayout(form)
        if self._knob_specs:
            layout.addWidget(self.range_hint)
            layout.addLayout(grid)
            layout.addLayout(reset_row)
        group = QGroupBox("Knobs")
        group.setLayout(layout)
        self.show_knob_ranges()
        return group

    def _select_pitch_mode(self, mode: str) -> None:
        """Show a mode in the combo and under it, without applying it again."""
        index = self.pitch_mode_combo.findData(mode)
        if index >= 0:
            self.pitch_mode_combo.blockSignals(True)
            self.pitch_mode_combo.setCurrentIndex(index)
            self.pitch_mode_combo.blockSignals(False)
        self.pitch_mode_hint.setText(PITCH_MODE_HINTS.get(mode, ""))

    def _on_pitch_mode_changed(self, _index: int) -> None:
        mode = str(self.pitch_mode_combo.currentData())
        self.pitch_mode_hint.setText(PITCH_MODE_HINTS.get(mode, ""))
        self._apply_knobs(pitch_mode=mode)

    def _apply_knobs(self, **changes: object) -> None:
        """Update, persist, and broadcast the knob settings."""
        updated = replace(self._knobs, **changes)
        if updated == self._knobs:
            return
        self._knobs = updated
        self._knobs.save()
        self.knobs_changed.emit(self._knobs)

    def _knob_range(self, spec: KnobSpec) -> KnobSpec:
        """Return a knob over the range it is remembered as having."""
        custom = spec.load_range()
        return spec if custom is None else spec.with_range(*custom)

    def show_knob_ranges(self) -> None:
        """Show every knob's range as it is remembered now.

        Called again when a range is changed somewhere else -- the knob
        values window sets them too -- so the two never disagree.
        """
        for original in self._knob_specs:
            spec = self._knob_range(original)
            low, high = self.range_lows[spec.key], self.range_highs[spec.key]
            for box in (low, high):
                box.blockSignals(True)
            # Each end may go as far as its hard limit one way, and to a
            # step short of the other end the other way.
            low.setRange(spec.lowest, spec.maximum - spec.step)
            low.setValue(spec.minimum)
            high.setRange(spec.minimum + spec.step, spec.highest)
            high.setValue(spec.maximum)
            for box in (low, high):
                box.blockSignals(False)

    def _on_knob_range_changed(
        self, key: str, low: float | None = None, high: float | None = None
    ) -> None:
        original = next(spec for spec in self._knob_specs if spec.key == key)
        current = self._knob_range(original)
        self._set_knob_range(
            original,
            current.minimum if low is None else low,
            current.maximum if high is None else high,
        )

    def _set_knob_range(self, original: KnobSpec, low: float, high: float) -> None:
        """Remember a knob's range, show it, and say that it changed."""
        before = self._knob_range(original)
        ranged = original.with_range(low, high)
        original.save_range(ranged.minimum, ranged.maximum)
        self.show_knob_ranges()
        if (ranged.minimum, ranged.maximum) != (before.minimum, before.maximum):
            self.knob_range_changed.emit(original.key, ranged.minimum, ranged.maximum)

    def _reset_knob_ranges(self) -> None:
        for original in self._knob_specs:
            self._set_knob_range(original, original.minimum, original.maximum)

    # -- shortcuts ---------------------------------------------------------

    def _create_shortcuts_group(self) -> QGroupBox:
        """Build one key box per shortcut, from the table that lists them."""
        self._shortcuts = shortcuts.load()
        self.shortcut_edits: dict[str, QKeySequenceEdit] = {}
        form = QFormLayout()
        for spec in shortcuts.SHORTCUT_SPECS:
            edit = QKeySequenceEdit()
            # One chord, not a run of them: these are things done mid-phrase.
            edit.setMaximumSequenceLength(1)
            edit.setClearButtonEnabled(True)
            edit.setToolTip(
                "Click, then press the keys to use. The cross on the right "
                "leaves this with no shortcut at all."
            )
            edit.editingFinished.connect(
                lambda key=spec.key: self._on_shortcut_edited(key)
            )
            self.shortcut_edits[spec.key] = edit
            form.addRow(f"{spec.label}:", edit)

        self.shortcuts_hint = QLabel(SHORTCUTS_HINT)
        self.shortcuts_hint.setStyleSheet("color: gray;")
        self.shortcuts_hint.setWordWrap(True)
        form.addRow(self.shortcuts_hint)
        self._show_shortcuts()

        group = QGroupBox("Shortcuts")
        group.setLayout(form)
        return group

    @property
    def shortcuts(self) -> dict[str, str]:
        """Every shortcut as currently edited, by the action's key."""
        return dict(self._shortcuts)

    def _on_shortcut_edited(self, key: str) -> None:
        typed = (
            self.shortcut_edits[key]
            .keySequence()
            .toString(QKeySequence.SequenceFormat.PortableText)
        )
        self.set_shortcut(key, typed)

    def set_shortcut(self, key: str, sequence: str) -> None:
        """Give one action a key, or none, as typing it into its box does.

        A key that would play a note on the typing keyboard is refused. One
        that another action already has is taken from that action, since
        one key cannot do both and the newer wish is the likelier one.
        """
        sequence = shortcuts.normalise(sequence)
        if shortcuts.plays_a_note(sequence):
            self._show_shortcuts()
            self.shortcuts_hint.setText(
                f"{sequence} plays a note on the typing keyboard, so it "
                "cannot be a shortcut. Add Ctrl or Alt, or use a function key."
            )
            return
        changed = dict(self._shortcuts)
        labels = {spec.key: spec.label for spec in shortcuts.SHORTCUT_SPECS}
        taken_from = [
            other
            for other, theirs in changed.items()
            if sequence and theirs == sequence and other != key
        ]
        for other in taken_from:
            changed[other] = ""
        changed[key] = sequence
        self._set_shortcuts(changed)
        if taken_from:
            names = ", ".join(labels[other] for other in taken_from)
            self.shortcuts_hint.setText(
                f"{sequence} was the shortcut for: {names}. That now has none."
            )

    def _set_shortcuts(self, mapping: dict[str, str]) -> None:
        """Adopt a whole set of shortcuts: show, remember and announce them."""
        changed = mapping != self._shortcuts
        self._shortcuts = dict(mapping)
        self._show_shortcuts()
        if changed:
            shortcuts.save(self._shortcuts)
            self.shortcuts_changed.emit(dict(self._shortcuts))

    def _show_shortcuts(self) -> None:
        """Make every box show its shortcut, without that counting as an edit."""
        for key, edit in self.shortcut_edits.items():
            edit.blockSignals(True)
            try:
                edit.setKeySequence(QKeySequence(self._shortcuts.get(key, "")))
            finally:
                edit.blockSignals(False)
        self.shortcuts_hint.setText(SHORTCUTS_HINT)

    # -- recording ---------------------------------------------------------

    def _on_recording_folder_edited(self) -> None:
        self._apply_recording(folder=self.recording_folder_edit.text().strip())

    def _on_recording_name_edited(self) -> None:
        name = self.recording_name_edit.text().strip() or DEFAULT_FILE_NAME
        self._apply_recording(file_name=name)

    def _browse_recording_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Save recordings in this folder", str(self._recording.folder_path)
        )
        if chosen:
            self._apply_recording(folder=chosen)

    def _save_clip_as(self) -> None:
        chosen = choose_clip_path(self, self._recording)
        if chosen is not None:
            self.clip_requested.emit(chosen)

    def _apply_recording(self, **changes: object) -> None:
        """Update, persist, and broadcast the recording settings."""
        if self._syncing_recording:
            return
        updated = replace(self._recording, **changes)
        if updated == self._recording:
            return
        self._recording = updated
        self._recording.save()
        self._show_recording_settings()
        self.recording_changed.emit(self._recording)

    def set_recording_settings(self, recording: RecordingSettings) -> None:
        """Show recording settings that were changed somewhere else.

        The tempo window sets the tempo too. Nothing is saved or announced
        here: whoever changed them has done both.
        """
        self._recording = recording
        self._show_recording_settings()

    def _show_recording_settings(self) -> None:
        """Bring every recording control in line with the settings, silently."""
        recording = self._recording
        self._syncing_recording = True
        try:
            self.recording_folder_edit.setText(recording.folder)
            self.recording_name_edit.setText(recording.file_name)
            self.recording_tempo_spin.setValue(recording.tempo_bpm)
            self.recording_first_note_check.setChecked(recording.start_at_first_note)
            self.recording_controllers_check.setChecked(recording.record_controllers)
            self.recording_bend_check.setChecked(recording.record_pitch_bend)
            self.recording_open_check.setChecked(recording.open_folder_when_done)
            self.loop_length_spin.setValue(recording.loop_seconds)
            self.save_clip_button.setText(
                f"Save last {recording.loop_seconds} s as a clip"
            )
        finally:
            self._syncing_recording = False

    # -- the note lane -----------------------------------------------------

    def _on_lane_direction_changed(self, index: int) -> None:
        key = self.lane_direction_combo.itemData(index)
        if key is not None:
            self._apply_lane(direction=str(key))

    def _on_lane_match_keys_toggled(self, checked: bool) -> None:
        if checked:
            self._apply_lane(bar_color="")
        elif not self._lane.bar_color:
            # Unticked, the bars need a colour of their own to start from:
            # the keys' is the one they had, so nothing visibly changes.
            self._apply_lane(bar_color=self._settings.highlight_color)

    def _choose_lane_color(self) -> None:
        current = self._lane.bar_color or self._settings.highlight_color
        chosen = QColorDialog.getColor(QColor(current), self, "Bar color")
        if chosen.isValid():
            self._apply_lane(bar_color=chosen.name())

    def _choose_lane_background(self) -> None:
        chosen = QColorDialog.getColor(
            QColor(self._lane.background_color), self, "Lane background"
        )
        if chosen.isValid():
            self._apply_lane(background_color=chosen.name())

    def _apply_lane(self, **changes: object) -> None:
        """Update, persist, and broadcast the note lane settings."""
        if self._syncing_lane:
            return
        updated = replace(self._lane, **changes)
        if updated == self._lane:
            return
        self._lane = updated
        self._lane.save()
        self._show_lane_settings()
        self.lane_changed.emit(self._lane)

    def _show_lane_settings(self) -> None:
        """Bring every lane control in line with the settings, silently."""
        lane = self._lane
        self._syncing_lane = True
        try:
            self.lane_enabled_check.setChecked(lane.enabled)
            index = self.lane_direction_combo.findData(lane.direction)
            if index >= 0:
                self.lane_direction_combo.setCurrentIndex(index)
            self.lane_speed_spin.setValue(lane.speed)
            self.lane_gap_spin.setValue(lane.bar_gap)
            self.lane_match_keys_check.setChecked(not lane.bar_color)
            self.lane_color_button.setEnabled(bool(lane.bar_color))
            _paint_color_button(
                self.lane_color_button,
                lane.bar_color or self._settings.highlight_color,
            )
            _paint_color_button(self.lane_background_button, lane.background_color)
            self.lane_velocity_check.setChecked(lane.shade_by_velocity)
            self.lane_fade_check.setChecked(lane.fade_out)
            self.lane_markers_check.setChecked(lane.second_markers)
            self.lane_names_check.setChecked(lane.note_names)
        finally:
            self._syncing_lane = False

    # -- helpers -----------------------------------------------------------

    def _select_layout(self, key: str) -> None:
        """Show a layout in the combo, without applying it again."""
        index = self.layout_combo.findData(layout_named(key).key)
        if index >= 0:
            self.layout_combo.setCurrentIndex(index)

    def _apply(self, **changes: object) -> None:
        """Update, persist, and broadcast the settings."""
        updated = replace(self._settings, **changes)
        if updated == self._settings:
            return
        self._settings = updated
        self._settings.save()
        self._update_color_button()
        self._update_note_labels()
        self.settings_changed.emit(self._settings)

    def _update_color_button(self) -> None:
        _paint_color_button(self.color_button, self._settings.highlight_color)
        # Bars that borrow the keys' colour show the new one on their button.
        if not self._lane.bar_color:
            _paint_color_button(self.lane_color_button, self._settings.highlight_color)

    def _update_min_velocity_label(self) -> None:
        floor = self._sound.min_velocity
        self.min_velocity_spin.setSuffix(
            "  (off)" if floor <= MIN_VELOCITY_FLOOR else f"  (of {MAX_VELOCITY_FLOOR})"
        )

    def _update_note_labels(self) -> None:
        self.first_note_spin.setSuffix(
            f"  ({midi.note_name(self._settings.first_note)})"
        )
        self.last_note_spin.setSuffix(f"  ({midi.note_name(self._settings.last_note)})")


def _paint_color_button(button: QPushButton, color: str) -> None:
    """Show a colour on the button that opens its picker."""
    button.setText(color)
    button.setStyleSheet(f"background-color: {color};")


def _tab_page(group: QGroupBox) -> QWidget:
    """Wrap a group as a tab page, with the slack below it rather than in it."""
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.addWidget(group)
    layout.addStretch()
    return page
