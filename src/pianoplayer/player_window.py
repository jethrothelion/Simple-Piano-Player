"""The per-device window: a live piano roll plus its buttons and knobs."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from time import perf_counter

from PySide6.QtCore import QEvent, QSettings, Qt, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDesktopServices,
    QKeyEvent,
    QKeySequence,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QInputDialog,
    QMainWindow,
    QMenu,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from pianoplayer import midi, presets, shortcuts
from pianoplayer.knob import Knob, KnobPanel, KnobSpec, mod_wheel_amount
from pianoplayer.knob_window import KnobValuesDialog
from pianoplayer.metronome_window import MetronomeWindow
from pianoplayer.note_lane import NoteLaneWidget
from pianoplayer.piano_roll import PianoRollWidget
from pianoplayer.playback import MidiFileError, MidiPlayer
from pianoplayer.playback_bar import PlaybackBar
from pianoplayer.recorder import LoopRecorder, Recorder
from pianoplayer.settings import (
    MAX_REVERB_PERCENT,
    MAX_TEMPO_BPM,
    MIN_TEMPO_BPM,
    PITCH_MODE_RETURN,
    KnobSettings,
    NoteLaneSettings,
    PianoRollSettings,
    RecordingSettings,
    SettingsDialog,
    SoundSettings,
    choose_clip_path,
)
from pianoplayer.sound import (
    MAX_ATTACK_SECONDS,
    MAX_PITCH_SEMITONES,
    MAX_RELEASE_SECONDS,
    MAX_TUNE_CENTS,
    SoundEngine,
)
from pianoplayer.sound import MAX_OCTAVE_SHIFT as ENGINE_OCTAVE_SHIFT
from pianoplayer.toolbar import (
    ButtonBar,
    ButtonSpec,
    draw_clip_icon,
    draw_gear_icon,
    draw_keyboard_icon,
    draw_play_icon,
    draw_presets_icon,
    draw_record_icon,
)
from pianoplayer.typing_keyboard import VELOCITY as TYPING_VELOCITY
from pianoplayer.typing_keyboard import TypedNotes, layout_named

__all__ = ["PlayerWindow", "knob_specs_for"]

#: Tall enough that the note lane still dominates once the knob strip
#: and toolbar have taken their share.
DEFAULT_SIZE = (1000, 540)

#: Reverb, chorus and delay all read as a percentage of "as much as this
#: effect normally gives you", and all three may be turned to twice that.
#: Past 100% the wet signal is louder than the piano, which is past sounding
#: good and reachable anyway.
MAX_EFFECT_PERCENT = 200

#: The volume knob runs to twice unity. `master_gain_db` holds the mix 12 dB
#: below full scale, and a squared taper spends exactly that by the top --
#: so 200% is the samples' own level, with the limiter catching the peaks.
MAX_VOLUME_PERCENT = 200
VOLUME_CURVE = 2.0

#: The attack knob's travel, squared like the volume knob's so that the
#: short end -- where a few milliseconds are the difference between a hammer
#: and a swell -- gets most of the dial.
ATTACK_CURVE = 2.0
MILLISECONDS = 1000
SECONDS_PER_MINUTE = 60.0

#: How many octaves the shift knob reaches, either way.
MAX_OCTAVE_SHIFT = 2

#: The tone knob's ends, in the arbitrary units it shows.
MAX_TONE_TILT = 50

#: How far the tuning knob pulls the instrument, in cents. A quarter tone
#: each way is plenty for matching another instrument, and stays well inside
#: the semitone the engine allows.
TUNE_RANGE_CENTS = 50
#: The Pitch knob's key, and how far it runs unless widened: what a pitch
#: wheel has always meant here, two semitones either way.
PITCH_KEY = "pitch"
PITCH_RANGE_SEMITONES = 2

MIDI_MAX = 127


def _volume_gain(percent: float) -> float:
    """Convert the volume knob's percentage to a gain.

    Squared rather than linear: a straight percentage spends most of the
    dial's travel in the top few decibels, where the ear hears least.
    """
    return float((percent / 100.0) ** VOLUME_CURVE)


def _attack_seconds(percent: float) -> float:
    """Convert the attack knob's percentage to the time it stands for."""
    return float((percent / 100.0) ** ATTACK_CURVE * MAX_ATTACK_SECONDS)


def _release_formatter(seconds_at_full: float) -> Callable[[float], str]:
    """Build the release readout for an instrument whose knob spans this long.

    Shown as time rather than percent. What the dampers actually do is this
    plus whatever the pedal is asking for, and an undamped top octave obeys
    neither -- so this is the time for the part of the keyboard that has
    them, with the pedal up.
    """

    def format_release(value: float) -> str:
        return _format_seconds(value / 100.0 * seconds_at_full)

    return format_release


def _apply_release(engine: SoundEngine, value: float) -> None:
    """Drive the instrument's own Release control if it has one, else a floor.

    An SFZ that exposes release on a controller -- `ampeg_release_oncc*` --
    gets that controller moved, so its own curves and per-region settings
    stay in charge. One that does not gets a floor on release time instead,
    the way the Attack knob works, so the knob still does something on any
    instrument at all.
    """
    control = engine.release_control
    if control is not None:
        controller, _span = control
        engine.control_change(controller, round(value / 100.0 * MIDI_MAX))
    else:
        engine.release_seconds = value / 100.0 * MAX_RELEASE_SECONDS


def release_spec_for(engine: SoundEngine | None) -> KnobSpec:
    """Fit the Release knob to this instrument.

    Its default, span and readout come from the SFZ when it exposes a
    Release controller (the bundled piano's `set_hdcc72=0.35` over two
    seconds is the familiar "700 ms"), and fall back to a plain floor from 0
    when it does not.
    """
    control = engine.release_control if engine is not None else None
    if control is None:
        return replace(
            RELEASE_TEMPLATE,
            default=0,
            formatter=_release_formatter(MAX_RELEASE_SECONDS),
            tooltip=(
                "How long notes ring after you let go, at the least. This "
                "instrument has no Release control of its own, so the knob "
                "is a floor: at the bottom, the instrument does as it likes."
            ),
            detail=(
                "Notes ring at least this long after the key comes up, up to "
                "4 seconds at the top of the dial; 0 leaves the instrument "
                "to itself. A floor only ever lengthens: a note the "
                "instrument already lets ring longer is not cut short. Only "
                "notes struck after a change are affected."
            ),
        )
    controller, seconds_at_full = control
    resting = engine.instrument.initial_cc().get(controller, 0)
    return replace(
        RELEASE_TEMPLATE,
        default=round(resting / MIDI_MAX * 100),
        formatter=_release_formatter(seconds_at_full),
    )


def knob_specs_for(engine: SoundEngine | None) -> list[KnobSpec]:
    """Every knob on the window, fitted to the instrument that is loaded."""
    return [
        release_spec_for(engine) if spec.key == "release" else spec
        for spec in KNOB_SPECS
    ]


def _format_seconds(seconds: float) -> str:
    """Render a short duration the way both envelope knobs show one."""
    if seconds <= 0:
        return "instant"
    if seconds < 1:
        return f"{seconds * MILLISECONDS:.0f} ms"
    return f"{seconds:.2f} s"


def _format_attack(value: float) -> str:
    """Show the attack knob as the time it actually asks for."""
    return _format_seconds(_attack_seconds(value))


def _format_octaves(value: float) -> str:
    """Show the octave knob, naming the centre rather than printing a zero."""
    return "none" if value == 0 else f"{value:+.0f}"


def _format_tone(value: float) -> str:
    """Show the tone knob, naming the centre rather than printing a zero."""
    return "flat" if value == 0 else f"{value:+.0f}"


def _format_cents(value: float) -> str:
    """Show the tuning knob in cents, signed away from concert pitch."""
    return "0 ct" if value == 0 else f"{value:+.0f} ct"


def _format_semitones(value: float) -> str:
    """Show the pitch knob in semitones, signed away from where it rests."""
    return "0 st" if value == 0 else f"{value:+.2f} st"


#: The Release knob before it is fitted to an instrument: `release_spec_for`
#: fills in the default, span and readout from the SFZ that is loaded.
RELEASE_TEMPLATE = KnobSpec(
    key="release",
    label="Release",
    default=0,
    tooltip=(
        "How long notes ring after you let go, with the pedal up. This is "
        "the instrument's own Release control; the pedal and any undamped "
        "strings add their own."
    ),
    detail=(
        "This moves the instrument's own Release control, so what a "
        "number means is the instrument's to say; the time is shown "
        "beside it. That is the time with the sustain pedal up: the "
        "pedal lengthens it, and any strings the instrument leaves "
        "undamped ring on regardless. Notes already dying away are re- "
        "timed as you change it."
    ),
    settings_key="sound/release_percent",
)

#: Every knob on the piano window. Adding one means adding a spec here and
#: an entry in KNOB_APPLIERS below; nothing else needs to change.
KNOB_SPECS = [
    KnobSpec(
        key=PITCH_KEY,
        label="Pitch",
        minimum=-PITCH_RANGE_SEMITONES,
        maximum=PITCH_RANGE_SEMITONES,
        hard_minimum=-MAX_PITCH_SEMITONES,
        hard_maximum=MAX_PITCH_SEMITONES,
        default=0,
        origin=0,
        decimals=2,
        formatter=_format_semitones,
        tooltip=(
            "Bends the whole instrument, like the pitch wheel, and moves "
            "with the wheel when that is what is bending it."
        ),
        detail=(
            "In semitones. Notes already sounding bend as it moves. The "
            "pitch wheel reaches as far as this knob's range: fully up is "
            "the top of the range and fully down the bottom, so widening "
            "the range widens the wheel. What the wheel does to the knob "
            "is chosen under Settings > Knobs: either it bends from "
            "wherever the knob is set and springs back to it, or it takes "
            "the knob over and springs back to no bend at all. It adds to "
            "Tune rather than replacing it."
        ),
    ),
    KnobSpec(
        key="octave",
        label="Octave",
        minimum=-MAX_OCTAVE_SHIFT,
        maximum=MAX_OCTAVE_SHIFT,
        hard_minimum=-ENGINE_OCTAVE_SHIFT,
        hard_maximum=ENGINE_OCTAVE_SHIFT,
        default=0,
        origin=0,
        formatter=_format_octaves,
        tooltip=(
            "Shifts the keyboard by whole octaves, so a short keyboard can "
            "still reach the ends of the piano."
        ),
        detail=(
            "Whole octaves only, two either way. The keys on screen stay "
            "where they are and are relabelled with what they now sound. "
            "Only notes struck after a change are affected; one being held "
            "keeps the pitch it started with. Keys pushed past the end of "
            "the instrument's range usually make no sound."
        ),
        settings_key="sound/octave_shift",
    ),
    KnobSpec(
        key="reverb",
        maximum=MAX_EFFECT_PERCENT,
        label="Reverb",
        default=25,
        zero_text="off",
        tooltip="How much reverb to add",
        detail=(
            "0 switches the reverb off altogether, which also saves its "
            "share of the processor. 100% adds a room about as loud as the "
            "piano itself; past that, up to 200%, the room is louder than "
            "the playing and starts to swallow it. A change is heard at "
            "once, on notes already ringing."
        ),
        settings_key="sound/reverb_percent",
    ),
    KnobSpec(
        key="chorus",
        maximum=MAX_EFFECT_PERCENT,
        label="Chorus",
        default=0,
        zero_text="off",
        tooltip=(
            "Adds a slightly detuned copy of the sound, for the shimmer of "
            "two instruments playing the same part."
        ),
        detail=(
            "0 is off. 100% adds the detuned copy at a little under the "
            "piano's own level; towards 200% the copy is the louder of the "
            "two, and the pitch starts to sound unsure rather than rich. A "
            "change is heard at once."
        ),
        settings_key="sound/chorus_percent",
    ),
    KnobSpec(
        key="delay",
        maximum=MAX_EFFECT_PERCENT,
        label="Delay",
        default=0,
        zero_text="off",
        tooltip=(
            "Repeats what you play a third of a second later, bouncing "
            "between the speakers as it dies away."
        ),
        detail=(
            "0 is off. Each repeat comes a fixed 0.36 seconds after the "
            "last, whatever tempo you play at, and at a bit over a third of "
            "the level of the one before. Towards 200% the first repeat "
            "comes back louder than the note that made it."
        ),
        settings_key="sound/delay_percent",
    ),
    KnobSpec(
        key="attack",
        label="Attack",
        default=0,
        formatter=_format_attack,
        tooltip=(
            "How long a note takes to arrive. Left alone the hammer lands "
            "at once; turned up, notes swell in instead."
        ),
        detail=(
            "0 leaves the instrument's own attack alone. The top of the "
            "dial is 2 seconds, on a curved scale that gives the low end "
            "the fine control: 10 is 20 ms, 50 is half a second. Only notes "
            "struck after a change are affected. With a long attack, fast "
            "passages all but vanish: each note is let go before it has "
            "swelled."
        ),
        settings_key="sound/attack_percent",
    ),
    RELEASE_TEMPLATE,
    KnobSpec(
        key="tone",
        label="Tone",
        minimum=-MAX_TONE_TILT,
        maximum=MAX_TONE_TILT,
        default=0,
        origin=0,
        formatter=_format_tone,
        tooltip=(
            "Tilts the balance between low and high: turn down for a mellow "
            "piano, up for a bright one. The centre leaves the sound alone."
        ),
        detail=(
            "0 is exactly flat and leaves the sound untouched. Either way "
            "from there leans the balance about a pivot near 800 Hz; at the "
            "ends one side is cut 12 dB and the other boosted 12 dB, so "
            "lows and highs sit 24 dB apart. Turned well up, loud chords "
            "reach the limiter sooner."
        ),
        settings_key="sound/tone_tilt",
    ),
    KnobSpec(
        key="saturate",
        label="Saturate",
        default=0,
        zero_text="off",
        tooltip=(
            "Drives the sound into the curve an amplifier bends along, for "
            "the harmonics that read as warmth and body."
        ),
        detail=(
            "0 is off, and exact. The level is kept about where it was, so "
            "this changes the character rather than the loudness: quiet "
            "notes come up a little and loud ones round over. Near the top "
            "it is nearer fuzz than warmth, and full chords smear, because "
            "every note's added harmonics mix with every other's."
        ),
        settings_key="sound/saturation_percent",
    ),
    KnobSpec(
        key="tune",
        label="Tune",
        minimum=-TUNE_RANGE_CENTS,
        maximum=TUNE_RANGE_CENTS,
        # The engine bends a whole semitone either way, should anyone want
        # the knob to reach that far.
        hard_minimum=-MAX_TUNE_CENTS,
        hard_maximum=MAX_TUNE_CENTS,
        default=0,
        origin=0,
        formatter=_format_cents,
        tooltip=(
            "Fine-tunes the whole instrument, for playing along with "
            "something else. 100 cents is a semitone."
        ),
        detail=(
            "In cents: 100 is a semitone, so the ends are a quarter tone "
            "flat and a quarter tone sharp. Notes already sounding bend as "
            "you change it. It adds to the pitch wheel rather than "
            "replacing it, and 0 is the pitch the instrument was recorded "
            "at."
        ),
        settings_key="sound/tune_cents",
    ),
    KnobSpec(
        key="volume",
        label="Volume",
        maximum=MAX_VOLUME_PERCENT,
        default=100,
        zero_text="off",
        pin_right=True,
        tooltip=(
            "How loud the piano is. 100% is the level everything else is "
            "set up for; above it the limiter starts doing the work."
        ),
        detail=(
            "100% is the level everything else is balanced for. The scale "
            "is curved to follow the ear: 50% is 12 dB down and 200% is 12 "
            "dB up. Above 100%, loud passages lean on the limiter, which "
            "rounds peaks off rather than clipping them -- fine for a "
            "boost, audible as squash if pushed. 0 is silence, and the "
            "reverb goes quiet with it."
        ),
        settings_key="sound/volume_percent",
    ),
]

#: What each knob drives. Keys match KNOB_SPECS; values take the engine and
#: the knob's value in display units.
KNOB_APPLIERS: dict[str, Callable[[SoundEngine, float], None]] = {
    "reverb": lambda engine, value: setattr(
        engine, "reverb_mix", value / MAX_REVERB_PERCENT
    ),
    "release": _apply_release,
    "attack": lambda engine, value: setattr(
        engine, "attack_seconds", _attack_seconds(value)
    ),
    "octave": lambda engine, value: setattr(engine, "octave_shift", round(value)),
    "chorus": lambda engine, value: setattr(
        engine, "chorus_mix", value / MAX_REVERB_PERCENT
    ),
    "delay": lambda engine, value: setattr(
        engine, "delay_mix", value / MAX_REVERB_PERCENT
    ),
    "saturate": lambda engine, value: setattr(
        engine, "saturation", value / MAX_REVERB_PERCENT
    ),
    "volume": lambda engine, value: setattr(engine, "volume", _volume_gain(value)),
    "tone": lambda engine, value: setattr(engine, "tone_tilt", value / MAX_TONE_TILT),
    "tune": lambda engine, value: setattr(engine, "tune_cents", value),
}

#: Knobs the keyboard has to know about too. Same keys as KNOB_SPECS, for
#: the few that change what the roll shows as well as what the engine does.
KNOB_ROLL_APPLIERS: dict[str, Callable[[PianoRollWidget, float], None]] = {
    "octave": lambda roll, value: setattr(roll, "octave_shift", round(value)),
}

#: Every button along the top of the piano window. Adding one means adding
#: a spec here and an entry in BUTTON_HANDLERS below; nothing else needs to
#: change. A checkable button remembers its state between runs.
BUTTON_SPECS = [
    ButtonSpec(
        key="typing",
        label="Keyboard",
        checkable=True,
        shortcut=shortcuts.default_for("typing"),
        icon_names=("input-keyboard", "preferences-desktop-keyboard", "keyboard"),
        fallback_icon=draw_keyboard_icon,
        tooltip=(
            "Play from the typing keyboard. The 1 key is the lowest note and "
            "/ the highest, reading the rows like text; the a key is middle C."
        ),
        status_tip="Play notes from the typing keyboard",
        settings_key="keyboard/typing_enabled",
    ),
    ButtonSpec(
        key="record",
        label="Record MIDI",
        checkable=True,
        remembered=False,
        shortcut=shortcuts.default_for("record"),
        icon_names=("media-record",),
        fallback_icon=draw_record_icon,
        tooltip=(
            "Record what you play to a MIDI file. Press again to stop and "
            "save it; where it goes is set in Settings."
        ),
        status_tip="Record what you play to a MIDI file",
    ),
    ButtonSpec(
        key="clip",
        label="Save previous MIDI",
        shortcut=shortcuts.default_for("clip"),
        icon_names=("document-save",),
        fallback_icon=draw_clip_icon,
        tooltip=(
            "Save the last stretch of what you played as a MIDI file, even "
            "if you never pressed Record. How long, and where, is set in "
            "Settings; right-click to choose where this one goes."
        ),
        status_tip="Save what you just played as a MIDI clip",
    ),
    ButtonSpec(
        key="play",
        label="Play MIDI",
        checkable=True,
        remembered=False,
        shortcut=shortcuts.default_for("play"),
        icon_names=("media-playback-start",),
        fallback_icon=draw_play_icon,
        tooltip=(
            "Open a MIDI file and play it on this keyboard: the keys light, "
            "the piano sounds, and it can be recorded. Press again to stop."
        ),
        status_tip="Open a MIDI file and play it on this keyboard",
    ),
    ButtonSpec(
        key="bpm",
        # Rewritten with the tempo as soon as there is a window to show it.
        label="BPM: 120",
        tooltip=(
            "The tempo recordings are written at, and a metronome that clicks at it."
        ),
        status_tip="Set the tempo and open the metronome",
    ),
    ButtonSpec(
        key="presets",
        label="Presets",
        icon_names=("view-media-equalizer", "adjustlevels", "preferences-other"),
        fallback_icon=draw_presets_icon,
        tooltip=(
            "Keep how the knobs are set under a name, bring a kept set "
            "back, or put every knob back to its default."
        ),
        status_tip="Save, load or reset the knobs",
    ),
    ButtonSpec(
        key="settings",
        label="Settings",
        icon_names=("preferences-system", "configure", "emblem-system"),
        fallback_icon=draw_gear_icon,
        pin_right=True,
        tooltip="Settings",
        status_tip="Open the settings window",
    ),
]

#: What each button does. Keys match BUTTON_SPECS; values take the window
#: and, for a checkable button, whether it is now on.
BUTTON_HANDLERS: dict[str, Callable[["PlayerWindow", bool], None]] = {
    "typing": lambda window, on: window.set_typing_enabled(on),
    "record": lambda window, on: window.set_recording(on),
    "clip": lambda window, _on: window.save_clip(),
    "play": lambda window, on: window.set_playing(on),
    "presets": lambda window, _on: window.show_preset_menu(),
    "bpm": lambda window, _on: window.show_metronome(),
    "settings": lambda window, _on: window.show_settings(),
}

#: What the tempo button says, given the tempo.
BPM_LABEL = "BPM: {bpm}"
#: Where the click's volume is remembered, 0 to 1.
CLICK_VOLUME_KEY = "metronome/volume"


def _load_click_volume() -> float:
    """Read the click's remembered volume, full if there is none."""
    try:
        return min(1.0, max(0.0, float(QSettings().value(CLICK_VOLUME_KEY, 1.0))))
    except (TypeError, ValueError):
        return 1.0


#: What the presets menu offers, apart from the presets themselves.
SAVE_PRESET_TEXT = "Save preset..."
#: Heads the presets themselves, each of which loads when chosen.
LOAD_PRESET_TEXT = "Load preset"
DELETE_PRESET_TEXT = "Delete preset"
OPEN_PRESETS_FOLDER_TEXT = "Open presets folder"
KNOB_VALUES_TEXT = "Knob values..."
RESET_KNOBS_TEXT = "Reset knobs to defaults"

#: Right-click on the Save previous MIDI button, or this, to choose where it goes.
SAVE_CLIP_AS_SHORTCUT = shortcuts.default_for("clip_as")

#: What the Record and Play buttons say while they are doing each thing.
RECORD_LABELS = {False: "Record MIDI", True: "Stop recording"}
PLAY_LABELS = {False: "Play MIDI", True: "Stop playback"}

#: The file dialog's filter when opening a MIDI file to play.
MIDI_FILE_FILTER = "MIDI files (*.mid *.midi);;All files (*)"
#: Where the last MIDI file was opened from, so the dialog starts there.
PLAYBACK_FOLDER_KEY = "playback/folder"


class PlayerWindow(QMainWindow):
    """Shows one MIDI input device as a live keyboard."""

    #: A `Path` picked in this window's settings. The engine is shared, so
    #: the window that owns it loads the instrument, not this one.
    instrument_requested = Signal(object)
    #: The device has sent something. Emitted on the MIDI thread and heard
    #: on this one, which is the whole of what crosses between them.
    _midi_arrived = Signal()

    def __init__(
        self,
        device: midi.MidiDevice,
        engine: SoundEngine | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{device.name} - PianoPlayer")
        self.resize(*DEFAULT_SIZE)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        self._device = device
        self._engine = engine
        self._port: midi.MidiInputPort | None = None
        self._settings_dialog: SettingsDialog | None = None
        self._knob_values: KnobValuesDialog | None = None
        self._typing_enabled = False
        #: Where the pitch wheel is, -1 fully down to 1 fully up.
        self._wheel = 0.0
        self._metronome_window: MetronomeWindow | None = None
        self._click_running = False
        #: When the click was started, for a pendulum with no engine to ask.
        self._click_started = 0.0
        #: Whether it was Record that started the click, and so stops it.
        self._click_by_recording = False
        self._click_volume = _load_click_volume()
        self._knob_settings = KnobSettings.load()

        self.piano_roll = PianoRollWidget(self._initial_settings(device))
        self.piano_roll.note_pressed.connect(self._on_key_clicked)
        self.piano_roll.note_released.connect(self._on_key_released)
        # The recorder hears notes from the keyboard widget, whoever pressed
        # them, and controllers and the wheel from the port as they arrive.
        # The loop hears the same, always, so a clip can be saved after.
        recording_settings = RecordingSettings.load()
        self.recorder = Recorder(recording_settings)
        self.loop = LoopRecorder(recording_settings)
        self.piano_roll.note_lit.connect(self._record_note_on)
        self.piano_roll.note_dimmed.connect(self._record_note_off)
        # A MIDI file plays as if its notes were keys pressed on this
        # keyboard, so everything that follows a key follows them.
        self.player = MidiPlayer(self)
        self.player.note_on.connect(self._on_played_note_on)
        self.player.note_off.connect(self._on_played_note_off)
        self.player.control_change.connect(
            lambda controller, value: self._control_change(
                midi.ControlChange(controller, value)
            )
        )
        self.player.pitch_bend.connect(lambda value: self._bend(midi.PitchBend(value)))
        self.player.finished.connect(self._on_playback_finished)
        # Built before the central widget, which lays it out.
        self.playback_bar = PlaybackBar()
        self.playback_bar.hide()
        self.playback_bar.pause_toggled.connect(self._on_pause_toggled)
        self.playback_bar.seek_requested.connect(self.player.seek)
        self.player.progress.connect(self.playback_bar.show_progress)
        roll_settings = self.piano_roll.settings
        self.typed_notes = TypedNotes(layout_named(roll_settings.typing_layout))
        self.setCentralWidget(self._create_central_widget())

        self._create_toolbar()
        self.apply_shortcuts(shortcuts.load())
        self._apply_tempo()
        # With no device the typing keyboard is half of what there is to
        # play with, so it starts on whatever it was left at.
        self.set_typing_enabled(
            self.buttons.is_checked("typing") or device == midi.NO_DEVICE
        )
        self._apply_all_knobs()
        self._open_port()

    @property
    def device(self) -> midi.MidiDevice:
        """The MIDI input this window is listening to."""
        return self._device

    @property
    def instrument_path(self) -> Path | None:
        """Where the instrument now playing was loaded from, if any."""
        return self._engine.instrument.path if self._engine is not None else None

    @staticmethod
    def _initial_settings(device: midi.MidiDevice) -> PianoRollSettings:
        """Size the keyboard to the device, when its name gives the key count."""
        settings = PianoRollSettings.load()
        detected = midi.detect_keyboard_range(device.name)
        if detected is None:
            return settings
        first_note, last_note = detected
        return replace(settings, first_note=first_note, last_note=last_note)

    # -- construction ------------------------------------------------------

    def _create_central_widget(self) -> QWidget:
        """Stack the knobs and the note lane on top of the keyboard.

        The lane listens to the keyboard widget for what is held, so typed,
        clicked and MIDI notes all rise from it alike; the typing keyboard
        itself is not drawn.
        """
        self.knobs = self._build_knobs()
        lane_settings = NoteLaneSettings.load()
        self.note_lane = NoteLaneWidget(self.piano_roll, lane_settings)

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.playback_bar)
        layout.addWidget(self.knobs)
        layout.addWidget(self.note_lane, stretch=1)
        # Takes the slack instead when the lane is switched off, so the
        # knobs stay at the top and the keys at the bottom.
        layout.addStretch(0)
        layout.addWidget(self.piano_roll)
        self.note_lane.setVisible(lane_settings.enabled)

        central = QWidget()
        central.setLayout(layout)
        return central

    def _create_toolbar(self) -> None:
        """Build the top bar from BUTTON_SPECS, dispatching on the key."""
        self.buttons = ButtonBar(BUTTON_SPECS, self)
        self.buttons.triggered.connect(self._on_button)
        self.addToolBar(self.buttons)

        # Save previous MIDI goes straight to the folder; its right-click
        # menu asks.
        self.save_clip_as_action = QAction("Save previous MIDI as...", self)
        self.save_clip_as_action.setShortcut(SAVE_CLIP_AS_SHORTCUT)
        self.save_clip_as_action.setStatusTip("Choose where the clip is saved")
        self.save_clip_as_action.triggered.connect(self.save_clip_as)
        clip_button = self.buttons.widgetForAction(self.buttons.action("clip"))
        clip_button.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        clip_button.addAction(self.save_clip_as_action)

        # No button of its own: it lives in the presets menu, and is an
        # action here so that it can still be given a key.
        self.knob_values_action = QAction(KNOB_VALUES_TEXT, self)
        self.knob_values_action.setStatusTip(
            "Set every knob to an exact value, with its limits explained"
        )
        self.knob_values_action.triggered.connect(self.show_knob_values)
        self.addAction(self.knob_values_action)

    def apply_shortcuts(self, mapping: dict[str, str]) -> None:
        """Give every action the key the settings have for it, or none.

        Most shortcuts are a toolbar button's and go by the button's key;
        the two that are not are named here.
        """
        elsewhere = {
            "clip_as": self.save_clip_as_action.setShortcut,
            "knobs": self.knob_values_action.setShortcut,
            "pause": self.playback_bar.set_pause_shortcut,
        }
        for key, sequence in mapping.items():
            if key in elsewhere:
                elsewhere[key](sequence)
            elif key in self.buttons.button_keys():
                self.buttons.action(key).setShortcut(QKeySequence(sequence))

    def _on_button(self, key: str, checked: bool) -> None:
        """Route a pressed button to whatever it does."""
        handler = BUTTON_HANDLERS.get(key)
        if handler is not None:
            handler(self, checked)

    def _build_knobs(self) -> KnobPanel:
        """Build the knob strip for whichever instrument is loaded."""
        knobs = KnobPanel(knob_specs_for(self._engine))
        knobs.value_changed.connect(self._apply_knob)
        knobs.reset_held.connect(self._on_reset_held)
        knobs.range_changed.connect(self._on_knob_range_changed)
        return knobs

    def set_engine(self, engine: SoundEngine | None) -> None:
        """Play through another engine -- another instrument -- from now on.

        The knob strip is rebuilt, because the Release knob is fitted to the
        instrument, and every knob's remembered value is pushed into the new
        engine so the piano sounds the way the knobs say it should.
        """
        for note in self.piano_roll.held_notes:
            self._silence(note)
        if self._engine is not None and self._click_running:
            self._engine.metronome.stop()
        self._engine = engine
        self._apply_click()

        old, self.knobs = self.knobs, self._build_knobs()
        layout = old.parentWidget().layout()
        layout.replaceWidget(old, self.knobs)
        old.deleteLater()
        # A new strip knows nothing of a wheel that is being held bent.
        self._follow_wheel()
        self._apply_all_knobs()
        if self._knob_values is not None:
            self._knob_values.set_panel(self.knobs)
        if self._settings_dialog is not None:
            self._settings_dialog.set_instrument(self.instrument_path)

    def _knob_widgets(self) -> list[Knob]:
        """Every knob on the strip, in the order they sit along it."""
        return [self.knobs.knob(spec.key) for spec in self.knobs.specs()]

    def _apply_all_knobs(self) -> None:
        """Push every knob's remembered value into the engine."""
        for key, value in self.knobs.values().items():
            self._apply_knob(key, value)

    def _apply_knob(self, key: str, value: float) -> None:
        """Route a turned knob to whatever it drives."""
        if key == PITCH_KEY:
            self._apply_pitch()
        applier = KNOB_APPLIERS.get(key)
        if applier is not None and self._engine is not None:
            applier(self._engine, value)
        # Independent of the engine: the keyboard should still relabel itself
        # on a machine with no audio output.
        shown = KNOB_ROLL_APPLIERS.get(key)
        if shown is not None:
            shown(self.piano_roll, value)

    # -- knob presets ------------------------------------------------------

    def preset_menu(self) -> QMenu:
        """Build the presets menu: save, the kept presets, delete, and reset.

        The presets sit in a section of their own, headed as the ones to
        load, so a preset's name is not taken for another command.

        Read from the folder each time it is opened, so a preset file
        dropped in from somewhere else is there the next time anyone looks.
        """
        menu = QMenu(self)
        menu.addAction(SAVE_PRESET_TEXT).triggered.connect(lambda: self.save_preset())
        names = presets.preset_names()
        if names:
            menu.addSeparator()
            # A greyed entry rather than `addSection`, whose label several
            # styles -- Windows' among them -- draw as a bare line.
            menu.addAction(LOAD_PRESET_TEXT).setEnabled(False)
            forget = QMenu(DELETE_PRESET_TEXT, menu)
            for name in names:
                menu.addAction(name).triggered.connect(
                    lambda _checked=False, name=name: self.load_preset(name)
                )
                forget.addAction(name).triggered.connect(
                    lambda _checked=False, name=name: self.delete_preset(name)
                )
            menu.addSeparator()
            menu.addMenu(forget)
        menu.addAction(OPEN_PRESETS_FOLDER_TEXT).triggered.connect(
            self.open_presets_folder
        )
        menu.addSeparator()
        menu.addAction(self.knob_values_action)
        menu.addAction(RESET_KNOBS_TEXT).triggered.connect(self.reset_knobs)
        return menu

    def show_preset_menu(self) -> None:
        """Drop the presets menu down from its button."""
        button = self.buttons.widgetForAction(self.buttons.action("presets"))
        self.preset_menu().exec(button.mapToGlobal(button.rect().bottomLeft()))

    def save_preset(self, name: str | None = None) -> None:
        """Keep where the knobs are set in a file, asking for a name if needed.

        A name already taken is asked about before it is written over.
        """
        if name is None:
            name, accepted = QInputDialog.getText(
                self, "Save preset", "Name this set of knob positions:"
            )
            if not accepted:
                return
        name = presets.clean_name(name)
        if not name:
            self.statusBar().showMessage("A preset needs a name, so nothing was saved")
            return
        # Asked of the file rather than the list of names, so that "echo"
        # is taken by "Echo" wherever the filesystem thinks it is.
        if presets.preset_path(name).exists():
            answer = QMessageBox.question(
                self,
                "Replace preset",
                f"There is already a preset called {name}. Replace it?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            saved = presets.save_preset(name, self.knobs.base_values())
        except OSError as error:
            self.statusBar().showMessage(f"Could not save the preset: {error}")
            QMessageBox.warning(
                self, "Preset not saved", f"Could not write the preset.\n\n{error}"
            )
            return
        self.statusBar().showMessage(f"Saved preset to {saved}")

    def load_preset(self, name: str) -> None:
        """Turn the knobs to where a preset has them."""
        values = presets.load_preset(name)
        if not values:
            self.statusBar().showMessage(
                f"{presets.preset_path(name).name} is not a preset this can read"
            )
            return
        self.knobs.apply_values(values)
        self.statusBar().showMessage(f"Loaded preset {name}")

    def delete_preset(self, name: str) -> None:
        """Delete a preset's file. The knobs stay where they are."""
        try:
            presets.delete_preset(name)
        except OSError as error:
            self.statusBar().showMessage(f"Could not delete the preset: {error}")
            return
        self.statusBar().showMessage(f"Deleted preset {name}")

    def open_presets_folder(self) -> None:
        """Show the presets folder in the file manager, making it if need be.

        This is how presets are shared: every file in it is a preset, and
        one copied in from someone else is offered like any other.
        """
        folder = presets.presets_folder()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self.statusBar().showMessage(f"Could not make {folder}: {error}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # -- the tempo and the metronome ---------------------------------------

    @property
    def tempo_bpm(self) -> int:
        """The one tempo: what recordings are written at and the click keeps."""
        return self.recorder.settings.tempo_bpm

    def show_metronome(self) -> None:
        """Open the tempo window, reusing it if it's already up."""
        if self._metronome_window is None:
            window = MetronomeWindow(self.tempo_bpm, parent=self)
            window.position_source = self._click_position
            window.bpm_changed.connect(self.set_tempo)
            window.running_requested.connect(self.set_metronome_running)
            window.volume_changed.connect(self.set_click_volume)
            window.start_with_recording_changed.connect(
                lambda on: self._change_recording(click_with_recording=on)
            )
            window.align_to_click_changed.connect(
                lambda on: self._change_recording(align_to_click=on)
            )
            window.set_volume(self._click_volume)
            window.set_running(self._click_running)
            self._metronome_window = window
            self._apply_tempo()
        self._metronome_window.show()
        self._metronome_window.raise_()
        self._metronome_window.activateWindow()

    def set_tempo(self, bpm: int) -> None:
        """Set the tempo, for the next recording and for the click at once."""
        self._change_recording(
            tempo_bpm=max(MIN_TEMPO_BPM, min(MAX_TEMPO_BPM, int(bpm)))
        )

    def _change_recording(self, **changes: object) -> None:
        """Change recording settings from here, as the settings window would."""
        settings = replace(self.recorder.settings, **changes)
        if settings == self.recorder.settings:
            return
        settings.save()
        self.apply_recording_settings(settings)
        if self._settings_dialog is not None:
            self._settings_dialog.set_recording_settings(settings)

    def _apply_tempo(self) -> None:
        """Show the tempo everywhere it is shown, and click at it."""
        settings = self.recorder.settings
        self.buttons.action("bpm").setText(BPM_LABEL.format(bpm=settings.tempo_bpm))
        if self._metronome_window is not None:
            self._metronome_window.set_bpm(settings.tempo_bpm)
            self._metronome_window.set_options(
                settings.click_with_recording, settings.align_to_click
            )
        self._apply_click()

    def _apply_click(self) -> None:
        """Bring the engine's click in line with the window: tempo, volume, going."""
        if self._engine is not None:
            metronome = self._engine.metronome
            metronome.bpm = self.tempo_bpm
            metronome.volume = self._click_volume
            if self._click_running and not metronome.running:
                metronome.start()
        self._sync_grid()

    @property
    def metronome_running(self) -> bool:
        """Whether the click is going."""
        return self._click_running

    def set_metronome_running(self, on: bool) -> None:
        """Start or stop the click and the pendulum that goes with it."""
        on = bool(on)
        if on != self._click_running:
            self._click_running = on
            self._click_by_recording = False
            self._click_started = perf_counter()
            if self._engine is not None:
                if on:
                    self._engine.metronome.start()
                else:
                    self._engine.metronome.stop()
            self._apply_click()
        if self._metronome_window is not None:
            self._metronome_window.set_running(on)

    def set_click_volume(self, volume: float) -> None:
        """Set how loud the click is, 0 to 1, and remember it."""
        self._click_volume = min(1.0, max(0.0, float(volume)))
        QSettings().setValue(CLICK_VOLUME_KEY, self._click_volume)
        self._apply_click()

    def _click_position(self) -> float:
        """Beats since the click began: the engine's count, where there is one."""
        if self._engine is not None:
            return self._engine.metronome.position
        elapsed = perf_counter() - self._click_started
        return elapsed * self.tempo_bpm / SECONDS_PER_MINUTE

    def _sync_grid(self) -> None:
        """Tell the recorder where the clicks are, if it is to line up with them.

        Worked out from where the count is now rather than from when it
        began, so it stays right through a change of tempo.
        """
        if not (self._click_running and self.recorder.settings.align_to_click):
            self.recorder.grid = None
            return
        beat_seconds = SECONDS_PER_MINUTE / self.tempo_bpm
        since_beat = (self._click_position() % 1.0) * beat_seconds
        self.recorder.grid = (perf_counter() - since_beat, beat_seconds)

    def show_knob_values(self) -> None:
        """Open the window of exact knob values, reusing it if it is up."""
        if self._knob_values is None:
            self._knob_values = KnobValuesDialog(self.knobs, parent=self)
            self._knob_values.finished.connect(self._on_knob_values_closed)
        self._knob_values.show()
        self._knob_values.raise_()
        self._knob_values.activateWindow()

    def _on_knob_values_closed(self) -> None:
        self._knob_values = None

    def reset_knobs(self) -> None:
        """Put every knob back to its default for this instrument."""
        held: list[str] = []
        self.knobs.reset_held.connect(held.append)
        try:
            self.knobs.reset_all()
        finally:
            self.knobs.reset_held.disconnect(held.append)
        message = "Knobs reset to their defaults"
        if held:
            names = ", ".join(self.knobs.knob(key).spec.label for key in held)
            message += f"; the mod wheel is still holding {names}"
        self.statusBar().showMessage(message)

    def _on_reset_held(self, key: str) -> None:
        """Say why a reset knob has not moved: the wheel is pushing it."""
        knob = self.knobs.knob(key)
        self.statusBar().showMessage(
            f"{knob.spec.label} is back at its default, but the mod wheel is "
            f"holding it at {knob.spec.format(knob.value)}"
        )

    # -- the typing keyboard -----------------------------------------------

    @property
    def typing_enabled(self) -> bool:
        """Whether typed keys play notes right now."""
        return self._typing_enabled

    def set_typing_enabled(self, enabled: bool) -> None:
        """Start or stop playing notes from the typing keyboard.

        Turning it off lets go of whatever typed keys were holding, so no
        note is left ringing with nothing able to release it.
        """
        self._typing_enabled = bool(enabled)
        if not self._typing_enabled:
            self._release_typed_notes()
        if self.buttons.is_checked("typing") != self._typing_enabled:
            self.buttons.set_checked("typing", self._typing_enabled, notify=False)

    def _release_typed_notes(self) -> None:
        """Silence every note the typing keyboard is holding."""
        for note in self.typed_notes.release_all():
            self.piano_roll.note_off(note)
            self._silence(note)
        self._show_held_notes()

    def _is_note_key(self, event: QKeyEvent) -> bool:
        """Whether a key event is one the typing keyboard should hear."""
        return (
            self._typing_enabled
            and not event.isAutoRepeat()
            and not (event.modifiers() & shortcuts.SHORTCUT_MODIFIERS)
        )

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt override)
        """Strike the note a typed key stands for, if it stands for one."""
        if self._is_note_key(event):
            note = self.typed_notes.press(event.key())
            if note is not None:
                self.piano_roll.note_on(note, TYPING_VELOCITY)
                self._play(note, TYPING_VELOCITY)
                self._show_held_notes()
                event.accept()
                return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt override)
        """Let go of the note a typed key was holding."""
        if self._typing_enabled and not event.isAutoRepeat():
            note = self.typed_notes.release(event.key())
            if note is not None:
                self.piano_roll.note_off(note)
                self._silence(note)
                self._show_held_notes()
                event.accept()
                return
        super().keyReleaseEvent(event)

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 (Qt override)
        """Let go of typed notes when the window loses the keyboard.

        The key-up for anything still held will go to whichever window took
        over, so waiting for it would leave the note ringing.
        """
        super().changeEvent(event)
        if (
            event.type() == QEvent.Type.ActivationChange
            and not self.isActiveWindow()
            and self.typed_notes.held_notes
        ):
            self._release_typed_notes()

    # -- MIDI --------------------------------------------------------------

    def _open_port(self) -> None:
        """Start listening to the device, reporting failure in the status bar.

        The port says when something has arrived rather than being asked on
        a timer, so a keyboard nobody is playing costs nothing, and a key is
        heard as soon as the event loop comes round rather than at the next
        tick. Queued, because the port says so from a thread of its own and
        everything `poll_midi` touches belongs to this one.

        A window opened with no device has no port to open, and says what
        there is to play with instead.
        """
        if self._device == midi.NO_DEVICE:
            self.statusBar().showMessage(self._idle_message())
            return
        self._midi_arrived.connect(self.poll_midi, Qt.ConnectionType.QueuedConnection)
        try:
            self._port = midi.open_input(self._device.name, self._midi_arrived.emit)
        except (midi.MidiUnavailableError, OSError) as error:
            self._port = None
            self.statusBar().showMessage(f"Could not open device: {error}")
            QMessageBox.warning(
                self,
                "Device unavailable",
                f"Could not open {self._device.name}.\n\n{error}",
            )
            return

        self.statusBar().showMessage(f"Listening to {self._device.name}")

    def poll_midi(self) -> None:
        """Drain whatever the device has sent since this last ran."""
        if self._port is None:
            return
        events = self._port.poll()
        for event in events:
            if isinstance(event, midi.PitchBend):
                self._bend(event)
            elif isinstance(event, midi.ControlChange):
                self._control_change(event)
            elif event.is_on:
                self.piano_roll.note_on(event.note, event.velocity)
                self._play(event.note, event.velocity)
            else:
                self.piano_roll.note_off(event.note)
                self._silence(event.note)

        if events:
            self._show_held_notes()

    def _bend(self, event: midi.PitchBend) -> None:
        """Follow the pitch wheel, bending whatever is already sounding."""
        if self.recorder.settings.record_pitch_bend:
            self.recorder.pitch_bend(event.value)
            self.loop.pitch_bend(event.value)
        self._wheel = event.offset
        self._follow_wheel(moved=True)

    def _follow_wheel(self, moved: bool = False) -> None:
        """Show the pitch wheel on the Pitch knob, and bend by it.

        The wheel reaches as far as the knob's range does: fully up is as
        far as the top of the range is from no bend, fully down as far as
        the bottom. Bending from the knob, that distance is carried on top
        of where the knob is set, and is gone when the wheel is back at
        rest. Taking the knob over, the wheel is the knob: it turns to
        wherever the wheel is, and rest is no bend at all. That is only for
        the wheel to do, though: asked to catch up for any other reason
        while the wheel is at rest, a knob set by hand is left where it was.
        """
        knob = self.knobs.knob(PITCH_KEY)
        spec = knob.spec
        reach = abs(spec.maximum) if self._wheel >= 0 else abs(spec.minimum)
        bend = self._wheel * reach
        if self._knob_settings.pitch_mode == PITCH_MODE_RETURN:
            knob.set_offset(0.0, notify=False)
            if moved or self._wheel != 0:
                knob.set_value(bend)
        else:
            knob.set_offset(bend, notify=False)
        # Said outright rather than left to the knob: carried past the end
        # of its dial the knob does not move, and the pitch still does.
        self._apply_pitch()

    def _apply_pitch(self) -> None:
        """Bend the engine to wherever the Pitch knob and the wheel put it."""
        if self._engine is not None:
            self._engine.pitch_semitones = self.knobs.knob(PITCH_KEY).unbounded_value

    def _on_knob_range_changed(self, key: str) -> None:
        """Keep a held wheel in step with a Pitch range that has moved."""
        if key == PITCH_KEY:
            self._follow_wheel()
        if self._settings_dialog is not None:
            self._settings_dialog.show_knob_ranges()

    def apply_knob_settings(self, settings: KnobSettings) -> None:
        """Take up changed knob settings: what the wheel does to Pitch."""
        self._knob_settings = settings
        self._follow_wheel()

    def apply_knob_range(self, key: str, minimum: float, maximum: float) -> None:
        """Run one knob over the range the settings window asked for."""
        if key in self.knobs.values():
            self.knobs.set_range(key, minimum, maximum)

    def _control_change(self, event: midi.ControlChange) -> None:
        """Apply a controller: the mod wheel turns knobs, the rest is the SFZ's."""
        if self.recorder.settings.record_controllers:
            self.recorder.control_change(event.controller, event.value)
            self.loop.control_change(event.controller, event.value)
        if event.controller == midi.MOD_WHEEL_CC:
            self.knobs.set_modulation(mod_wheel_amount(event.value))
        # Any knob that has learned this controller, or is waiting to.
        self.knobs.control_change(event.controller, event.value)
        # Forwarded either way: an instrument may use CC1 for itself, and
        # the pedal and the rest only mean anything to the sampler.
        if self._engine is not None:
            self._engine.control_change(event.controller, event.value)

    def _play(self, note: int, velocity: int) -> None:
        """Sound a note, if this window has a sampler."""
        if self._engine is not None:
            self._engine.note_on(note, velocity)

    def _silence(self, note: int) -> None:
        """Release a note on the sampler."""
        if self._engine is not None:
            self._engine.note_off(note)

    def _idle_message(self) -> str:
        """Return what the status bar says when nothing is held."""
        if self.recorder.recording:
            count = self.recorder.note_count
            return f"Recording: {count} note{'s' if count != 1 else ''} so far"
        if self.player.playing and self.player.path is not None:
            doing = "Paused" if self.player.paused else "Playing"
            return f"{doing} {self.player.path.name}"
        if self._device == midi.NO_DEVICE:
            return "No MIDI device: play with the typing keyboard or the mouse"
        return f"Listening to {self._device.name}"

    # -- playing a file ----------------------------------------------------

    @property
    def playing(self) -> bool:
        """Whether a MIDI file is being played on this keyboard."""
        return self.player.playing

    @property
    def paused(self) -> bool:
        """Whether the file being played is held still."""
        return self.player.paused

    def set_paused(self, paused: bool) -> None:
        """Hold the file still, or let it carry on."""
        if paused:
            self.player.pause()
        else:
            self.player.resume()
        self._sync_playback_bar()
        self._show_held_notes()

    def _on_pause_toggled(self, pause: bool) -> None:
        self.set_paused(pause)

    def set_playing(self, on: bool) -> None:
        """Open a MIDI file and play it, or stop the one playing."""
        if not on:
            self.player.stop()
            self._sync_play_button()
            self._show_held_notes()
            return
        path = self._choose_midi_file()
        if path is None:
            self._sync_play_button()
            return
        self.play_file(path)

    def play_file(self, path: Path) -> None:
        """Play a MIDI file on this keyboard, saying so if it cannot be read."""
        try:
            self.player.load(path)
        except (MidiFileError, OSError) as error:
            self.statusBar().showMessage(f"Could not open {path.name}: {error}")
            QMessageBox.warning(self, "Could not open MIDI file", f"{path}\n\n{error}")
            self._sync_play_button()
            return
        self.player.play()
        self._sync_play_button()
        self._show_held_notes()

    def _choose_midi_file(self) -> Path | None:
        """Ask for a MIDI file, starting where the last one came from."""
        stored = QSettings()
        start = str(stored.value(PLAYBACK_FOLDER_KEY, ""))
        chosen, _filter = QFileDialog.getOpenFileName(
            self, "Play MIDI file", start, MIDI_FILE_FILTER
        )
        if not chosen:
            return None
        path = Path(chosen)
        stored.setValue(PLAYBACK_FOLDER_KEY, str(path.parent))
        return path

    def _sync_play_button(self) -> None:
        """Make the button and the playback strip show what the player does."""
        on = self.player.playing
        self.buttons.action("play").setText(PLAY_LABELS[on])
        if self.buttons.is_checked("play") != on:
            self.buttons.set_checked("play", on, notify=False)
        self._sync_playback_bar()

    def _sync_playback_bar(self) -> None:
        """Show the strip while a file is under way, saying how it stands."""
        playing = self.player.playing
        if playing and self.player.path is not None:
            self.playback_bar.set_file_name(self.player.path.name)
        self.playback_bar.set_paused(self.player.paused)
        self.playback_bar.setVisible(playing)

    def _on_played_note_on(self, note: int, velocity: int) -> None:
        self.piano_roll.note_on(note, velocity)
        self._play(note, velocity)
        self._show_held_notes()

    def _on_played_note_off(self, note: int) -> None:
        self.piano_roll.note_off(note)
        self._silence(note)
        self._show_held_notes()

    def _on_playback_finished(self) -> None:
        self._sync_play_button()
        name = self.player.path.name if self.player.path is not None else "file"
        self.statusBar().showMessage(f"Finished playing {name}")

    def _show_held_notes(self) -> None:
        held = self.piano_roll.held_notes
        if not held:
            self.statusBar().showMessage(self._idle_message())
            return
        names = " ".join(
            label for note in held if (label := self.piano_roll.note_label(note))
        )
        self.statusBar().showMessage(f"Holding: {names}")

    # -- recording ---------------------------------------------------------

    @property
    def recording(self) -> bool:
        """Whether what is played is being written down."""
        return self.recorder.recording

    def set_recording(self, on: bool) -> None:
        """Start recording to a new file, or stop and save the one in progress."""
        if on == self.recorder.recording:
            self._sync_record_button()
            return
        if on:
            self.recorder.start(**self._file_name_fields())
            self.statusBar().showMessage("Recording")
            if self.recorder.settings.click_with_recording and not self._click_running:
                self.set_metronome_running(True)
                self._click_by_recording = True
            else:
                # The click counts in audio frames and the recorder in
                # seconds, and the two clocks drift: where the beats are is
                # read again now, not trusted from whenever the click began.
                self._sync_grid()
        else:
            self._save_recording()
            if self._click_by_recording:
                self.set_metronome_running(False)
        self._sync_record_button()

    def _save_recording(self) -> None:
        """Stop the recorder and say where the file went, or why it did not."""
        try:
            saved = self.recorder.stop()
        except OSError as error:
            self.statusBar().showMessage(f"Could not save the recording: {error}")
            QMessageBox.warning(
                self,
                "Recording not saved",
                f"Could not write the recording.\n\n{error}",
            )
            return
        if saved is None:
            self.statusBar().showMessage("Nothing was played, so nothing was saved")
            return
        self.statusBar().showMessage(f"Saved recording to {saved}")
        if self.recorder.settings.open_folder_when_done:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(saved.parent)))

    def _sync_record_button(self) -> None:
        """Make the button show what the recorder is doing."""
        on = self.recorder.recording
        self.buttons.action("record").setText(RECORD_LABELS[on])
        if self.buttons.is_checked("record") != on:
            self.buttons.set_checked("record", on, notify=False)

    def _record_note_on(self, note: int, velocity: int) -> None:
        """Hand a lit key to the recorder and the loop as the note it sounds."""
        shift = self.piano_roll.octave_shift
        if midi.transposes(note, shift):
            sounded = midi.transpose(note, shift)
            self.recorder.note_on(note, sounded, velocity)
            self.loop.note_on(note, sounded, velocity)

    def _record_note_off(self, note: int) -> None:
        self.recorder.note_off(note)
        self.loop.note_off(note)

    def _file_name_fields(self) -> dict[str, str]:
        """Return what a recording's or clip's file name fields are filled from."""
        path = self.instrument_path
        return {
            "device": self._device.name,
            "instrument": path.stem if path is not None else "no instrument",
        }

    def save_clip(self, path: Path | None = None) -> None:
        """Save the loop as a clip, to `path` or into the recordings folder."""
        try:
            saved = self.loop.clip(path, **self._file_name_fields())
        except OSError as error:
            self.statusBar().showMessage(f"Could not save the clip: {error}")
            QMessageBox.warning(
                self, "Clip not saved", f"Could not write the clip.\n\n{error}"
            )
            return
        if saved is None:
            seconds = self.loop.settings.loop_seconds
            self.statusBar().showMessage(
                f"Nothing was played in the last {seconds} s, so nothing was saved"
            )
            return
        self.statusBar().showMessage(f"Saved clip to {saved}")
        if self.loop.settings.open_folder_when_done:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(saved.parent)))

    def save_clip_as(self) -> None:
        """Ask where the loop should go, then save it there."""
        chosen = choose_clip_path(self, self.loop.settings)
        if chosen is not None:
            self.save_clip(chosen)

    def apply_recording_settings(self, settings: RecordingSettings) -> None:
        """Adopt new recording settings; they apply to the next file written."""
        self.recorder.settings = settings
        self.loop.settings = settings
        self._apply_tempo()

    def _on_key_clicked(self, note: int, velocity: int) -> None:
        self._play(note, velocity)
        label = self.piano_roll.note_label(note)
        self.statusBar().showMessage(f"Clicked {label}" if label else "Out of range")

    def _on_key_released(self, note: int) -> None:
        self._silence(note)

    # -- settings ----------------------------------------------------------

    def show_settings(self) -> None:
        """Open the settings window, reusing it if it's already up."""
        if self._settings_dialog is None:
            self._settings_dialog = SettingsDialog(
                self.piano_roll.settings,
                SoundSettings.load(),
                self.instrument_path,
                self.note_lane.settings,
                self.recorder.settings,
                knob_specs=[knob.original_spec for knob in self._knob_widgets()],
                parent=self,
            )
            self._settings_dialog.knobs_changed.connect(self.apply_knob_settings)
            self._settings_dialog.knob_range_changed.connect(self.apply_knob_range)
            self._settings_dialog.settings_changed.connect(self.apply_roll_settings)
            self._settings_dialog.sound_changed.connect(self._apply_sound_settings)
            self._settings_dialog.lane_changed.connect(self.apply_lane_settings)
            self._settings_dialog.recording_changed.connect(
                self.apply_recording_settings
            )
            self._settings_dialog.shortcuts_changed.connect(self.apply_shortcuts)
            self._settings_dialog.clip_requested.connect(self.save_clip)
            self._settings_dialog.instrument_chosen.connect(self.instrument_requested)
            self._settings_dialog.finished.connect(self._on_settings_closed)
        self._settings_dialog.show()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()

    def apply_roll_settings(self, settings: PianoRollSettings) -> None:
        """Push changed piano roll settings to every widget that shows them."""
        self.piano_roll.apply_settings(settings)
        layout = layout_named(settings.typing_layout)
        if layout != self.typed_notes.layout:
            # A note held under the old layout has no key to release it
            # under the new one, so let go of them all first.
            self._release_typed_notes()
            self.typed_notes.layout = layout

    def apply_lane_settings(self, settings: NoteLaneSettings) -> None:
        """Push changed note lane settings to the lane, showing or hiding it."""
        self.note_lane.apply_settings(settings)
        self.note_lane.setVisible(settings.enabled)

    def _apply_sound_settings(self, sound: SoundSettings) -> None:
        """Push changed sound settings to the shared engine."""
        if self._engine is not None:
            self._engine.min_velocity = sound.min_velocity

    def _on_settings_closed(self) -> None:
        self._settings_dialog = None

    # -- teardown ----------------------------------------------------------

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt override)
        """Stop listening and release the MIDI port for other apps.

        A recording still running is saved first: closing the window is
        as much a stop as the button, and losing it would be worse.
        """
        self.player.stop()
        if self.recorder.recording:
            self._save_recording()
        # The engine may be shared, and would go on clicking without us.
        self.set_metronome_running(False)
        if self._port is not None:
            self._port.close()
            self._port = None
        # Only silence what this window is holding; the engine may be shared.
        for note in self.piano_roll.held_notes:
            self._silence(note)
        super().closeEvent(event)
