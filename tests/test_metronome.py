"""The metronome: a click counted in samples, a window, and a tempo.

Checked on where the clicks land in the audio, on the window's two tempo
controls keeping each other honest, on the piano window owning the one
tempo that the button, the click and the recorder all share, and on a
recording lining up with the click it was played to.
"""

from time import perf_counter
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QSettings

from pianoplayer import midi, recorder, sound
from pianoplayer.metronome import Metronome
from pianoplayer.metronome_window import (
    START_TEXT,
    STOP_TEXT,
    SWING_DEGREES,
    MetronomeWindow,
    PendulumWidget,
)
from pianoplayer.playback import read_midi_file
from pianoplayer.player_window import PlayerWindow
from pianoplayer.recorder import Recorder
from pianoplayer.settings import MAX_TEMPO_BPM, RecordingSettings

SR = 48000


class FakeEngine:
    """Takes whatever the knobs set on it, and has a real click to count."""

    release_control = None
    instrument = SimpleNamespace(path=None)

    def __init__(self):
        self.metronome = Metronome(SR)


@pytest.fixture(autouse=True)
def clean_settings():
    def clean():
        QSettings().remove("recording")
        QSettings().remove("metronome")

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


def clicks_in(metronome, seconds, block=512):
    """Render for a while and return the frame each click started on."""
    total = round(seconds * metronome.sample_rate)
    audio = np.zeros((total, 2), dtype=np.float32)
    for start in range(0, total, block):
        metronome.render_into(audio[start : start + block])
    loud = np.flatnonzero(np.abs(audio[:, 0]) > 0)
    # A click is a run of sound; a new one starts after a stretch of none.
    return [int(f) for i, f in enumerate(loud) if i == 0 or f - loud[i - 1] > 1000]


# -- the click ----------------------------------------------------------------


def test_a_stopped_metronome_adds_nothing():
    metronome = Metronome(SR)
    assert clicks_in(metronome, 1.0) == []


def test_clicks_land_on_the_frame_each_beat_falls_on():
    metronome = Metronome(SR, bpm=120)
    metronome.start()
    # The first sample of a sine is zero, so each click is heard a frame in.
    assert clicks_in(metronome, 2.0) == [1, 24001, 48001, 72001]


def test_the_beat_is_the_same_however_the_blocks_are_cut():
    starts = []
    for block in (64, 512, 4800):
        metronome = Metronome(SR, bpm=93)
        metronome.start()
        starts.append(clicks_in(metronome, 3.0, block))
    assert starts[0] == starts[1] == starts[2]
    assert len(starts[0]) == 5


def test_a_beat_on_the_very_edge_of_a_block_is_played_once():
    # 120 bpm at 48 kHz is 24000 frames a beat: a whole number of 4800s.
    metronome = Metronome(SR, bpm=120)
    metronome.start()
    assert clicks_in(metronome, 1.5, block=4800) == [1, 24001, 48001]


def test_the_position_counts_beats_for_the_pendulum():
    metronome = Metronome(SR, bpm=60)
    metronome.start()
    clicks_in(metronome, 2.5, block=480)
    assert metronome.position == pytest.approx(2.5)


def test_starting_again_begins_from_a_click():
    metronome = Metronome(SR, bpm=60)
    metronome.start()
    clicks_in(metronome, 0.7)
    metronome.stop()
    metronome.start()
    assert clicks_in(metronome, 0.5)[0] == 1
    assert metronome.position == pytest.approx(0.5, abs=0.02)


def test_the_volume_scales_the_click_and_zero_silences_it():
    def peak(volume):
        metronome = Metronome(SR)
        metronome.volume = volume
        metronome.start()
        audio = np.zeros((4800, 2), dtype=np.float32)
        metronome.render_into(audio)
        return float(np.abs(audio).max())

    assert peak(0.0) == 0.0
    assert peak(0.5) == pytest.approx(peak(1.0) / 2)
    assert 0.2 < peak(1.0) <= 0.5


def test_the_engine_clicks_even_with_no_note_sounding():
    from test_knob_controls import _SilentInstrument

    engine = sound.SoundEngine(_SilentInstrument(), sound.EngineConfig(preload=False))
    engine.sampler._asleep = True
    assert not engine.sampler.render(512).any()
    engine.metronome.start()
    assert engine.sampler.render(512).any()


# -- the window ---------------------------------------------------------------


def test_the_window_is_taller_than_it_is_wide():
    box = MetronomeWindow()
    assert box.height() > box.width()


def test_typing_a_tempo_turns_the_knob_and_says_so_once():
    box = MetronomeWindow(120)
    heard = []
    box.bpm_changed.connect(heard.append)
    box.bpm_spin.setValue(90)
    assert box.bpm_knob.base_value == 90
    assert heard == [90]


def test_turning_the_knob_changes_the_number_and_says_so_once():
    box = MetronomeWindow(120)
    heard = []
    box.bpm_changed.connect(heard.append)
    box.bpm_knob.set_value(144)
    assert box.bpm_spin.value() == 144
    assert heard == [144]


def test_a_tempo_shown_from_outside_is_not_announced_back():
    box = MetronomeWindow(120)
    heard = []
    box.bpm_changed.connect(heard.append)
    box.set_bpm(72)
    assert (box.bpm_spin.value(), box.bpm_knob.base_value) == (72, 72)
    assert heard == []


def test_reset_puts_the_tempo_back_to_the_default_and_says_so():
    box = MetronomeWindow(90)
    heard = []
    box.bpm_changed.connect(heard.append)
    box.reset_button.click()
    assert (box.bpm_spin.value(), box.bpm_knob.base_value) == (120, 120)
    assert heard == [120]


def test_the_start_button_asks_and_shows_what_it_is_told():
    box = MetronomeWindow()
    asked = []
    box.running_requested.connect(asked.append)
    assert box.start_button.text() == START_TEXT
    box.start_button.click()
    assert asked == [True]
    box.set_running(True)
    assert box.start_button.text() == STOP_TEXT
    box.set_running(False)
    assert box.start_button.text() == START_TEXT
    assert box.pendulum.position is None, "the arm stands still again"


def test_the_pendulum_is_at_the_end_of_its_swing_on_every_click():
    pendulum = PendulumWidget()
    assert pendulum.angle == 0, "upright at rest"
    pendulum.set_position(0.0)
    assert pendulum.angle == pytest.approx(SWING_DEGREES)
    assert pendulum.flashing
    pendulum.set_position(0.5)
    assert pendulum.angle == pytest.approx(0, abs=1e-9)
    assert not pendulum.flashing
    pendulum.set_position(1.0)
    assert pendulum.angle == pytest.approx(-SWING_DEGREES)


def test_a_shaft_stands_in_the_middle_while_the_arm_leans_away():
    pendulum = PendulumWidget()
    pendulum.resize(220, 260)
    pendulum.set_position(0.0)
    assert pendulum.angle != 0.0, "the arm is off to one side"
    drawn = pendulum.grab().toImage()
    middle = drawn.pixelColor(drawn.width() // 2, drawn.height() // 2)
    assert middle != drawn.pixelColor(2, 2), "something is drawn up the middle"


def test_the_window_swings_to_wherever_the_count_has_got_to():
    box = MetronomeWindow()
    box.position_source = lambda: 3.0
    box.set_running(True)
    assert box.pendulum.position == 3.0


# -- the piano window's one tempo ---------------------------------------------


def test_the_button_beside_the_midi_buttons_shows_the_tempo(window):
    keys = window.buttons.button_keys()
    assert keys.index("bpm") == keys.index("play") + 1
    assert keys.index("play") == keys.index("clip") + 1
    assert window.buttons.action("bpm").text() == "BPM: 120"
    window.set_tempo(96)
    assert window.buttons.action("bpm").text() == "BPM: 96"


def test_the_button_opens_the_tempo_window(window):
    window.buttons.action("bpm").trigger()
    assert window._metronome_window.isVisible()
    assert window._metronome_window.bpm == 120


def test_a_tempo_set_in_the_window_is_the_recording_tempo_and_the_clicks(window):
    window.show_metronome()
    window._metronome_window.bpm_spin.setValue(84)
    assert window.recorder.settings.tempo_bpm == 84
    assert RecordingSettings.load().tempo_bpm == 84, "remembered"
    assert window._engine.metronome.bpm == 84


def test_a_tempo_set_in_settings_reaches_the_button_and_the_window(window):
    window.show_metronome()
    window.show_settings()
    window._settings_dialog.recording_tempo_spin.setValue(150)
    assert window.buttons.action("bpm").text() == "BPM: 150"
    assert window._metronome_window.bpm == 150


def test_a_tempo_set_in_the_window_shows_in_an_open_settings_window(window):
    window.show_settings()
    window.set_tempo(66)
    dialog = window._settings_dialog
    assert dialog.recording_tempo_spin.value() == 66
    # And settings does not write its old copy back over it later.
    dialog.recording_open_check.setChecked(True)
    assert RecordingSettings.load().tempo_bpm == 66


def test_a_tempo_past_the_limits_stops_at_them(window):
    window.set_tempo(9000)
    assert window.tempo_bpm == MAX_TEMPO_BPM


def test_start_starts_the_engines_click_and_stop_stops_it(window):
    window.show_metronome()
    box = window._metronome_window
    box.start_button.click()
    assert window._engine.metronome.running
    assert box.running
    box.start_button.click()
    assert not window._engine.metronome.running
    assert not box.running


def test_the_click_volume_is_remembered_and_reaches_the_engine(window):
    window.show_metronome()
    window._metronome_window.volume_slider.setValue(30)
    assert window._engine.metronome.volume == pytest.approx(0.3)
    assert float(QSettings().value("metronome/volume")) == pytest.approx(0.3)


def test_a_new_instrument_keeps_the_click_going(window):
    window.set_tempo(77)
    window.set_metronome_running(True)
    window.set_engine(FakeEngine())
    assert window._engine.metronome.running
    assert window._engine.metronome.bpm == 77


def test_closing_the_piano_window_stops_the_click(window):
    engine = window._engine
    window.set_metronome_running(True)
    window.close()
    assert not engine.metronome.running


# -- recording to the click ---------------------------------------------------


def test_record_can_start_the_click_and_stops_what_it_started(window, tmp_path):
    window.apply_recording_settings(
        RecordingSettings(folder=str(tmp_path), click_with_recording=True)
    )
    window.set_recording(True)
    assert window.metronome_running
    window.set_recording(False)
    assert not window.metronome_running


def test_record_leaves_alone_a_click_that_was_already_going(window, tmp_path):
    window.apply_recording_settings(
        RecordingSettings(folder=str(tmp_path), click_with_recording=True)
    )
    window.set_metronome_running(True)
    window.set_recording(True)
    window.set_recording(False)
    assert window.metronome_running


def test_the_recorder_knows_the_beats_only_while_the_click_runs(window):
    assert window.recorder.grid is None
    window.set_metronome_running(True)
    _beat_at, beat_seconds = window.recorder.grid
    assert beat_seconds == pytest.approx(0.5)
    window.set_tempo(60)
    assert window.recorder.grid[1] == pytest.approx(1.0)
    window.set_metronome_running(False)
    assert window.recorder.grid is None


def test_the_beats_are_found_again_when_a_recording_starts(window, tmp_path):
    """The click counts frames and the recorder seconds; the two drift."""
    window.apply_recording_settings(RecordingSettings(folder=str(tmp_path)))
    window.set_metronome_running(True)
    stale = window.recorder.grid
    # The audio thread has counted on a beat and a bit since the click began.
    window._engine.metronome.render_into(
        np.zeros((round(SR * 0.6), 2), dtype=np.float32)
    )
    window.set_recording(True)
    beat_at, beat_seconds = window.recorder.grid
    assert beat_seconds == pytest.approx(0.5)
    # 0.6 s in at 120 bpm is 0.1 s past a beat, so a beat was 0.1 s ago.
    assert beat_at == pytest.approx(perf_counter() - 0.1, abs=0.02)
    assert beat_at != stale[0]
    window.set_recording(False)


def test_lining_up_can_be_switched_off(window):
    window.show_metronome()
    window.set_metronome_running(True)
    window._metronome_window.align_check.setChecked(False)
    assert window.recorder.grid is None
    assert not RecordingSettings.load().align_to_click


def first_note_seconds(path):
    """Return how long a written file waits before its first note."""
    events = read_midi_file(path)
    return next(e.seconds for e in events if e.kind == "note_on")


@pytest.fixture
def take(tmp_path):
    """Record one note at a moment, against beats every half second from 10."""
    now = {"t": 10.0}

    def record(struck_at, grid=(10.0, 0.5)):
        taker = Recorder(
            RecordingSettings(folder=str(tmp_path)), clock=lambda: now["t"]
        )
        taker.grid = grid
        now["t"] = 10.0
        taker.start()
        now["t"] = struck_at
        taker.note_on(60, 60, 64)
        now["t"] = struck_at + 0.2
        taker.note_off(60)
        return first_note_seconds(taker.stop())

    return record


def test_a_take_played_to_the_click_starts_on_the_beat_before_its_first_note(take):
    assert take(11.1) == pytest.approx(0.1, abs=0.002)


def test_a_note_a_little_early_belongs_to_the_beat_it_was_reaching_for(take):
    assert take(10.95) == pytest.approx(0.0, abs=0.002)


def test_without_the_click_a_take_starts_on_its_first_note_as_before(take):
    assert take(11.1, grid=None) == pytest.approx(0.0, abs=0.002)


def test_the_beat_a_moment_belongs_to():
    assert recorder._beat_before(11.1, 10.0, 0.5) == pytest.approx(11.0)
    assert recorder._beat_before(10.95, 10.0, 0.5) == pytest.approx(11.0)
    assert recorder._beat_before(10.6, 10.0, 0.5) == pytest.approx(10.5)
