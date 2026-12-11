"""The Pitch knob: the pitch wheel on screen, and a bend that can be set.

Checked on what the engine is told to play as the knob and the wheel move,
on what the dial shows, on the two ways the wheel can treat the knob, and on
the settings tab that chooses between them and sets every knob's range.
"""

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QSettings

from pianoplayer import midi, sound
from pianoplayer.knob import Knob, KnobSpec
from pianoplayer.metronome import Metronome
from pianoplayer.player_window import KNOB_SPECS, PITCH_KEY, PlayerWindow
from pianoplayer.settings import (
    PITCH_MODE_OFFSET,
    PITCH_MODE_RETURN,
    KnobSettings,
    SettingsDialog,
)

CENTRE = midi.PITCH_BEND_CENTRE
TOP = 2 * CENTRE  # one past the wheel's 14 bits, so an exact +1
BOTTOM = 0


class FakeEngine:
    """Takes whatever the knobs set on it, and has no Release of its own."""

    release_control = None
    pitch_semitones = 0.0
    instrument = SimpleNamespace(path=None)

    def __init__(self):
        self.metronome = Metronome(44100)


@pytest.fixture(autouse=True)
def clean_settings():
    def clean():
        for spec in KNOB_SPECS:
            QSettings().remove(spec.storage_key)
            QSettings().remove(spec.range_key)
        QSettings().remove("knobs/pitch_mode")

    clean()
    yield
    clean()


@pytest.fixture
def window(monkeypatch):
    # A fake device cannot be opened, and the warning would block the test.
    monkeypatch.setattr(PlayerWindow, "_open_port", lambda self: None)
    window = PlayerWindow(midi.MidiDevice("Keys", midi.INPUT))
    window.set_engine(FakeEngine())
    yield window
    window.close()


def bend(window, value):
    window._bend(midi.PitchBend(value))


def pitch(window):
    return window.knobs.knob(PITCH_KEY)


# -- the engine ---------------------------------------------------------------


def test_the_engine_adds_the_pitch_knob_to_the_tuning_and_the_wheel():
    from test_knob_controls import _SilentInstrument

    engine = sound.SoundEngine(_SilentInstrument(), sound.EngineConfig(preload=False))
    engine.pitch_semitones = 12
    assert engine.sampler._tune_ratio == pytest.approx(2.0)
    engine.tune_cents = 100
    engine.pitch_bend = -0.5  # a semitone down, at two semitones a wheel
    assert engine.sampler._tune_ratio == pytest.approx(2.0)


# -- a knob carried from where it is set --------------------------------------


def test_an_offset_moves_what_a_knob_drives_but_not_where_it_is_set():
    knob = Knob(KnobSpec("bend", "Bend", minimum=-2, maximum=2, default=0, decimals=2))
    heard = []
    knob.value_changed.connect(heard.append)
    knob.set_value(0.5)
    knob.set_offset(1.0)
    assert (knob.base_value, knob.value) == (0.5, 1.5)
    assert heard == [0.5, 1.5]


def test_past_the_end_of_the_dial_the_knob_stops_and_the_offset_goes_on():
    knob = Knob(KnobSpec("bend", "Bend", minimum=-2, maximum=2, default=0, decimals=2))
    knob.set_value(1.5)
    knob.set_offset(2.0)
    assert knob.value == 2.0
    assert knob.unbounded_value == 3.5


# -- the knob on its own ------------------------------------------------------


def test_there_is_a_pitch_knob_at_rest_two_semitones_either_way(window):
    spec = pitch(window).spec
    assert (spec.minimum, spec.maximum, spec.default) == (-2, 2, 0)
    assert spec.format(0) == "0 st"
    assert spec.format(1.5) == "+1.50 st"


def test_turning_the_pitch_knob_bends_the_engine(window):
    window.knobs.set_value(PITCH_KEY, -1.25)
    assert window._engine.pitch_semitones == -1.25


def test_the_wheel_bends_from_the_knob_unless_told_otherwise():
    assert KnobSettings().pitch_mode == PITCH_MODE_OFFSET
    assert KnobSettings.load().pitch_mode == PITCH_MODE_OFFSET


# -- bending from where the knob is set ---------------------------------------


def test_the_wheel_moves_the_dial_and_the_pitch_from_where_the_knob_is_set(window):
    window.knobs.set_value(PITCH_KEY, 0.5)
    bend(window, CENTRE + CENTRE // 2)
    assert pitch(window).value == 1.5, "the dial follows the wheel"
    assert window._engine.pitch_semitones == 1.5
    assert pitch(window).base_value == 0.5, "the knob itself has not been turned"


def test_letting_go_of_the_wheel_returns_to_where_the_knob_is_set(window):
    window.knobs.set_value(PITCH_KEY, 0.5)
    bend(window, BOTTOM)
    bend(window, CENTRE)
    assert pitch(window).value == 0.5
    assert window._engine.pitch_semitones == 0.5
    assert KNOB_SPECS_BY_KEY[PITCH_KEY].load() == 0.5, "only the set value is kept"


def test_the_wheel_bends_past_the_end_of_the_dial(window):
    window.knobs.set_value(PITCH_KEY, 1.0)
    bend(window, TOP)
    assert pitch(window).value == 2.0, "the dial has nowhere further to go"
    assert window._engine.pitch_semitones == 3.0


def test_a_wider_pitch_range_is_a_wider_wheel(window):
    window.knobs.set_range(PITCH_KEY, -12, 7)
    bend(window, TOP)
    assert window._engine.pitch_semitones == 7
    bend(window, BOTTOM)
    assert window._engine.pitch_semitones == -12


def test_changing_the_range_under_a_held_wheel_rebends_at_once(window):
    bend(window, TOP)
    window.knobs.set_range(PITCH_KEY, -2, 5)
    assert window._engine.pitch_semitones == 5


# -- the wheel taking the knob over -------------------------------------------


@pytest.fixture
def taken_over(window):
    window.apply_knob_settings(KnobSettings(pitch_mode=PITCH_MODE_RETURN))
    return window


def test_taking_over_the_wheel_is_the_knob(taken_over):
    taken_over.knobs.set_value(PITCH_KEY, 1.0)
    assert taken_over._engine.pitch_semitones == 1.0, "set by hand until it moves"
    bend(taken_over, CENTRE - CENTRE // 2)
    assert pitch(taken_over).value == -1.0
    assert taken_over._engine.pitch_semitones == -1.0


def test_taking_over_letting_go_returns_to_no_bend(taken_over):
    taken_over.knobs.set_value(PITCH_KEY, 1.0)
    bend(taken_over, TOP)
    bend(taken_over, CENTRE)
    assert pitch(taken_over).base_value == 0
    assert taken_over._engine.pitch_semitones == 0


def test_only_the_wheel_takes_a_hand_set_knob_back_to_no_bend(taken_over):
    taken_over.knobs.set_value(PITCH_KEY, 1.0)
    taken_over.knobs.set_range(PITCH_KEY, -3, 3)
    taken_over.set_engine(FakeEngine())
    assert pitch(taken_over).base_value == 1.0
    assert taken_over._engine.pitch_semitones == 1.0


def test_switching_modes_with_the_wheel_held_keeps_the_dial_honest(window):
    window.knobs.set_value(PITCH_KEY, 0.5)
    bend(window, TOP)
    window.apply_knob_settings(KnobSettings(pitch_mode=PITCH_MODE_RETURN))
    assert pitch(window).value == 2.0
    assert window._engine.pitch_semitones == 2.0


def test_a_new_instrument_keeps_a_wheel_that_is_being_held(window):
    bend(window, TOP)
    window.set_engine(FakeEngine())
    assert pitch(window).value == 2.0
    assert window._engine.pitch_semitones == 2.0


# -- the settings tab ---------------------------------------------------------


def dialog_for(window):
    window.show_settings()
    return window._settings_dialog


def test_the_knob_settings_round_trip_and_distrust_what_they_do_not_know():
    KnobSettings(pitch_mode=PITCH_MODE_RETURN).save()
    assert KnobSettings.load().pitch_mode == PITCH_MODE_RETURN
    QSettings().setValue("knobs/pitch_mode", "sideways")
    assert KnobSettings.load().pitch_mode == PITCH_MODE_OFFSET


def test_settings_has_a_knobs_tab_with_a_range_for_every_knob(window):
    dialog = dialog_for(window)
    titles = [dialog.tabs.tabText(index) for index in range(dialog.tabs.count())]
    assert "Knobs" in titles
    assert list(dialog.range_lows) == [spec.key for spec in window.knobs.specs()]
    assert dialog.range_lows[PITCH_KEY].value() == -2
    assert dialog.range_highs[PITCH_KEY].value() == 2


def test_choosing_a_mode_in_settings_changes_what_the_wheel_does(window):
    dialog = dialog_for(window)
    dialog.pitch_mode_combo.setCurrentIndex(
        dialog.pitch_mode_combo.findData(PITCH_MODE_RETURN)
    )
    assert KnobSettings.load().pitch_mode == PITCH_MODE_RETURN
    window.knobs.set_value(PITCH_KEY, 1.0)
    bend(window, CENTRE)
    assert window._engine.pitch_semitones == 0


def test_a_range_set_in_settings_moves_the_knob_and_is_remembered(window):
    dialog = dialog_for(window)
    dialog.range_highs[PITCH_KEY].setValue(12)
    assert pitch(window).spec.maximum == 12
    assert KNOB_SPECS_BY_KEY[PITCH_KEY].load_range() == (-2, 12)


def test_a_range_cannot_be_set_past_what_the_knob_drives(window):
    dialog = dialog_for(window)
    dialog.range_highs[PITCH_KEY].setValue(500)
    assert pitch(window).spec.maximum == sound.MAX_PITCH_SEMITONES


def test_a_range_set_on_the_knob_shows_in_settings(window):
    dialog = dialog_for(window)
    window.knobs.set_range("tune", -100, 25)
    assert dialog.range_lows["tune"].value() == -100
    assert dialog.range_highs["tune"].value() == 25


def test_reset_ranges_in_settings_gives_every_knob_its_own_back(window):
    dialog = dialog_for(window)
    dialog.range_highs[PITCH_KEY].setValue(12)
    dialog.reset_ranges_button.click()
    assert pitch(window).spec.maximum == 2
    assert dialog.range_highs[PITCH_KEY].value() == 2


def test_restore_defaults_covers_the_knobs_tab(window):
    dialog = dialog_for(window)
    dialog.pitch_mode_combo.setCurrentIndex(
        dialog.pitch_mode_combo.findData(PITCH_MODE_RETURN)
    )
    dialog.range_lows[PITCH_KEY].setValue(-7)
    dialog._restore_defaults()
    assert KnobSettings.load().pitch_mode == PITCH_MODE_OFFSET
    assert dialog.pitch_mode_combo.currentData() == PITCH_MODE_OFFSET
    assert pitch(window).spec.minimum == -2


def test_without_knobs_to_list_the_tab_still_chooses_the_mode():
    from pianoplayer.settings import PianoRollSettings

    dialog = SettingsDialog(PianoRollSettings())
    assert dialog.range_lows == {}
    assert dialog.pitch_mode_combo.count() == 2


KNOB_SPECS_BY_KEY = {spec.key: spec for spec in KNOB_SPECS}
