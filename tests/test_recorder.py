"""Recording to a MIDI file: what is kept, when, and what the file says.

The file is read back by a small parser here rather than trusted on its
bytes, so the tests say what a sequencer would see: the tempo, and each
event at its tick.
"""

import struct
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings

from pianoplayer import midi
from pianoplayer.recorder import PPQ, LoopRecorder, Recorder
from pianoplayer.settings import (
    DEFAULT_FILE_NAME,
    MAX_LOOP_SECONDS,
    MAX_TEMPO_BPM,
    NoteLaneSettings,
    PianoRollSettings,
    RecordingSettings,
    SettingsDialog,
    SoundSettings,
)
from pianoplayer.toolbar import ButtonBar, ButtonSpec

# -- a reader -----------------------------------------------------------------


def read_midi(path: Path):
    """Return (tempo_bpm, track_name, [(tick, status, data1, data2)])."""
    data = path.read_bytes()
    assert data[:4] == b"MThd"
    length, fmt, tracks, ppq = struct.unpack(">IHHH", data[4:14])
    assert (length, fmt, tracks, ppq) == (6, 0, 1, PPQ)
    assert data[14:18] == b"MTrk"
    (track_length,) = struct.unpack(">I", data[18:22])
    track = data[22 : 22 + track_length]
    assert len(track) == track_length

    pos, tick, tempo, name, events = 0, 0, None, "", []
    while pos < len(track):
        delta = 0
        while True:
            byte = track[pos]
            pos += 1
            delta = (delta << 7) | (byte & 0x7F)
            if not byte & 0x80:
                break
        tick += delta
        status = track[pos]
        pos += 1
        if status == 0xFF:
            kind, size = track[pos], track[pos + 1]
            payload = track[pos + 2 : pos + 2 + size]
            pos += 2 + size
            if kind == 0x51:
                tempo = round(60_000_000 / int.from_bytes(payload, "big"))
            elif kind == 0x03:
                name = payload.decode()
            elif kind == 0x2F:
                assert pos == len(track), "end of track must be last"
        else:
            events.append((tick, status, track[pos], track[pos + 1]))
            pos += 2
    return tempo, name, events


# -- fixtures -----------------------------------------------------------------


@pytest.fixture
def clock():
    now = {"t": 10.0}

    def tick():
        return now["t"]

    def advance(seconds):
        now["t"] += seconds

    tick.advance = advance
    return tick


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "recordings"


@pytest.fixture
def recorder(folder, clock):
    return Recorder(RecordingSettings(folder=str(folder)), clock=clock)


@pytest.fixture
def loop(folder, clock):
    return LoopRecorder(
        RecordingSettings(folder=str(folder), loop_seconds=10), clock=clock
    )


def ticks(seconds, bpm=120):
    return round(seconds * PPQ * bpm / 60)


# -- the recorder -------------------------------------------------------------


def test_nothing_is_written_until_stop_and_nothing_at_all_if_nothing_played(
    recorder, folder
):
    assert recorder.stop() is None
    recorder.start()
    assert recorder.recording
    assert recorder.stop() is None
    assert not folder.exists()
    assert not recorder.recording


def test_notes_come_back_at_the_ticks_they_were_played(recorder, clock, folder):
    recorder.start(device="Keys")
    recorder.note_on(60, 60, 100)
    clock.advance(0.5)
    recorder.note_off(60)
    clock.advance(0.25)
    recorder.note_on(64, 64, 80)
    clock.advance(1.0)
    recorder.note_off(64)
    saved = recorder.stop()

    assert saved.parent == folder
    tempo, name, events = read_midi(saved)
    assert tempo == 120
    assert name == "Keys"
    assert events == [
        (0, midi.NOTE_ON, 60, 100),
        (ticks(0.5), midi.NOTE_OFF, 60, 0),
        (ticks(0.75), midi.NOTE_ON, 64, 80),
        (ticks(1.75), midi.NOTE_OFF, 64, 0),
    ]


def test_the_clock_starts_at_the_first_note_unless_told_otherwise(folder, clock):
    for at_first_note, expected in ((True, 0), (False, ticks(2.0))):
        recorder = Recorder(
            RecordingSettings(folder=str(folder), start_at_first_note=at_first_note),
            clock=clock,
        )
        recorder.start()
        clock.advance(2.0)
        recorder.note_on(60, 60, 64)
        recorder.note_off(60)
        _tempo, _name, events = read_midi(recorder.stop())
        assert events[0][0] == expected


def test_a_pedal_pressed_before_the_first_note_lands_at_the_start(recorder, clock):
    recorder.start()
    recorder.control_change(64, 127)
    clock.advance(1.0)
    recorder.note_on(60, 60, 64)
    recorder.note_off(60)
    _tempo, _name, events = read_midi(recorder.stop())
    assert events[0] == (0, midi.CONTROL_CHANGE, 64, 127)
    assert events[1][0] == 0


def test_keys_still_down_are_released_when_the_recording_stops(recorder, clock):
    recorder.start()
    recorder.note_on(60, 60, 64)
    recorder.note_on(64, 64, 64)
    clock.advance(1.0)
    _tempo, _name, events = read_midi(recorder.stop())
    offs = [event for event in events if event[1] == midi.NOTE_OFF]
    assert sorted(note for _tick, _status, note, _v in offs) == [60, 64]
    assert all(tick == ticks(1.0) for tick, *_rest in offs)


def test_a_key_ends_the_note_it_sounded_even_after_the_shift_changed(recorder):
    recorder.start()
    recorder.note_on(60, 72, 64)  # an octave up
    recorder.note_off(60)  # shift moved back to none before the release
    _tempo, _name, events = read_midi(recorder.stop())
    assert events == [(0, midi.NOTE_ON, 72, 64), (0, midi.NOTE_OFF, 72, 0)]


def test_a_key_struck_again_while_down_ends_its_first_note(recorder):
    recorder.start()
    recorder.note_on(60, 60, 64)
    recorder.note_on(60, 60, 90)
    recorder.note_off(60)
    _tempo, _name, events = read_midi(recorder.stop())
    assert [event[1] for event in events] == [
        midi.NOTE_ON,
        midi.NOTE_OFF,
        midi.NOTE_ON,
        midi.NOTE_OFF,
    ]


def test_the_note_count_follows_the_recording(recorder):
    recorder.start()
    assert recorder.note_count == 0
    recorder.note_on(60, 60, 64)
    recorder.note_on(62, 62, 64)
    assert recorder.note_count == 2
    recorder.note_off(60)
    assert recorder.note_count == 2


def test_controllers_and_the_wheel_are_written_as_sent(recorder):
    recorder.start()
    recorder.note_on(60, 60, 64)
    recorder.control_change(1, 42)
    recorder.pitch_bend(0x1234)
    recorder.note_off(60)
    _tempo, _name, events = read_midi(recorder.stop())
    assert (0, midi.CONTROL_CHANGE, 1, 42) in events
    assert (0, midi.PITCH_BEND, 0x1234 & 0x7F, 0x1234 >> 7) in events


def test_the_tempo_is_written_but_does_not_move_the_notes(folder, clock):
    recorder = Recorder(
        RecordingSettings(folder=str(folder), tempo_bpm=90), clock=clock
    )
    recorder.start()
    recorder.note_on(60, 60, 64)
    clock.advance(2.0)
    recorder.note_off(60)
    tempo, _name, events = read_midi(recorder.stop())
    assert tempo == 90
    assert events[1][0] == ticks(2.0, bpm=90)  # two seconds, in 90 bpm ticks


def test_long_gaps_use_multi_byte_delta_times(recorder, clock):
    recorder.start()
    recorder.note_on(60, 60, 64)
    clock.advance(600.0)  # ten minutes: well past one and two bytes of delta
    recorder.note_off(60)
    _tempo, _name, events = read_midi(recorder.stop())
    assert events[1][0] == ticks(600.0)


def test_events_before_the_clock_started_are_clamped_not_negative(folder, clock):
    """With the clock at the first note, an earlier release cannot go back."""
    recorder = Recorder(RecordingSettings(folder=str(folder)), clock=clock)
    recorder.start()
    recorder.control_change(64, 0)
    clock.advance(3.0)
    recorder.note_on(60, 60, 64)
    recorder.note_off(60)
    _tempo, _name, events = read_midi(recorder.stop())
    assert min(tick for tick, *_rest in events) == 0


# -- the file name ------------------------------------------------------------


def test_the_file_name_fills_in_its_fields(folder, clock):
    recorder = Recorder(
        RecordingSettings(folder=str(folder), file_name="{device} on {instrument}"),
        clock=clock,
    )
    recorder.start(device="Launchkey 61", instrument="Splendid Grand Piano")
    recorder.note_on(60, 60, 64)
    assert recorder.stop().name == "Launchkey 61 on Splendid Grand Piano.mid"


def test_the_default_name_carries_the_date_and_time(recorder):
    recorder.start()
    recorder.note_on(60, 60, 64)
    name = recorder.stop().stem
    assert name.startswith("Recording 20")
    date, time = name.split(" ")[1:]
    assert len(date) == 10 and date.count("-") == 2
    assert len(time) == 8 and time.count("-") == 2


def test_a_name_already_taken_gets_a_number(folder, clock):
    recorder = Recorder(
        RecordingSettings(folder=str(folder), file_name="Take"), clock=clock
    )
    names = []
    for _ in range(3):
        recorder.start()
        recorder.note_on(60, 60, 64)
        names.append(recorder.stop().name)
    assert names == ["Take.mid", "Take (2).mid", "Take (3).mid"]


def test_characters_no_file_system_wants_are_replaced(folder, clock):
    recorder = Recorder(
        RecordingSettings(folder=str(folder), file_name="{device}"), clock=clock
    )
    recorder.start(device='USB:MIDI/2 "in"')
    recorder.note_on(60, 60, 64)
    assert recorder.stop().name == "USB-MIDI-2 -in-.mid"


def test_a_take_is_never_named_after_a_windows_device(folder, clock):
    # "NUL.mid" on Windows is the null device: the take would be thrown away.
    recorder = Recorder(
        RecordingSettings(folder=str(folder), file_name="{device}"), clock=clock
    )
    recorder.start(device="NUL")
    recorder.note_on(60, 60, 64)
    assert recorder.stop().name == "NUL_.mid"


def test_a_field_that_does_not_exist_is_left_as_typed(folder, clock):
    recorder = Recorder(
        RecordingSettings(folder=str(folder), file_name="{song} {date}"), clock=clock
    )
    recorder.start()
    recorder.note_on(60, 60, 64)
    assert recorder.stop().name.startswith("{song} 20")


@pytest.mark.parametrize("pattern", ["Take {", "{0}", "{date", "{device[9]}"])
def test_a_pattern_that_will_not_parse_falls_back_rather_than_losing_the_take(
    folder, clock, pattern
):
    recorder = Recorder(
        RecordingSettings(folder=str(folder), file_name=pattern), clock=clock
    )
    recorder.start(device="Keys")
    recorder.note_on(60, 60, 64)
    saved = recorder.stop()
    assert saved is not None and saved.name.startswith("Recording 20")


def test_the_folder_is_created_as_deep_as_it_needs_to_be(tmp_path, clock):
    deep = tmp_path / "a" / "b" / "c"
    recorder = Recorder(RecordingSettings(folder=str(deep)), clock=clock)
    recorder.start()
    recorder.note_on(60, 60, 64)
    assert recorder.stop().parent == deep


# -- the settings -------------------------------------------------------------


# -- the loop -----------------------------------------------------------------


def test_the_loop_saves_nothing_when_nothing_was_played(loop, folder):
    assert loop.clip() is None
    loop.control_change(64, 127)
    assert loop.clip() is None
    assert not folder.exists()


def test_a_clip_holds_only_the_last_stretch(loop, clock, folder):
    loop.note_on(48, 48, 90)
    loop.note_off(48)
    clock.advance(20.0)  # long out of the loop
    loop.note_on(60, 60, 100)
    clock.advance(0.5)
    loop.note_off(60)
    saved = loop.clip(device="Keys")

    assert saved.parent == folder
    assert saved.stem.endswith(" clip")
    _tempo, name, events = read_midi(saved)
    assert name == "Keys"
    assert events == [
        (0, midi.NOTE_ON, 60, 100),
        (ticks(0.5), midi.NOTE_OFF, 60, 0),
    ]


def test_a_note_held_across_the_loop_start_opens_the_clip(loop, clock):
    loop.control_change(64, 127)
    loop.note_on(60, 60, 70)
    clock.advance(12.0)  # the note-on and the pedal are out of the loop
    loop.note_off(60)
    clock.advance(1.0)
    _tempo, _name, events = read_midi(loop.clip())
    assert events == [
        (0, midi.CONTROL_CHANGE, 64, 127),
        (0, midi.NOTE_ON, 60, 70),
        (ticks(9.0), midi.NOTE_OFF, 60, 0),
    ]


def test_keys_still_down_end_the_clip_but_stay_down_in_the_loop(loop, clock):
    loop.note_on(60, 60, 64)
    clock.advance(1.0)
    _tempo, _name, events = read_midi(loop.clip())
    assert events[-1] == (ticks(1.0), midi.NOTE_OFF, 60, 0)
    clock.advance(1.0)
    loop.note_off(60)
    _tempo, _name, events = read_midi(loop.clip())
    assert events[-1] == (ticks(2.0), midi.NOTE_OFF, 60, 0)


def test_a_clip_can_go_to_a_chosen_file(loop, tmp_path):
    loop.note_on(60, 60, 64)
    loop.note_off(60)
    saved = loop.clip(tmp_path / "elsewhere" / "idea")
    assert saved == tmp_path / "elsewhere" / "idea.mid"
    assert read_midi(saved)[2][0] == (0, midi.NOTE_ON, 60, 64)


def test_clips_and_recordings_share_a_folder_and_never_overwrite(folder, clock):
    settings = RecordingSettings(folder=str(folder), file_name="Take")
    loop = LoopRecorder(settings, clock=clock)
    recorder = Recorder(settings, clock=clock)
    recorder.start()
    for player in (loop, recorder):
        player.note_on(60, 60, 64)
        player.note_off(60)
    assert recorder.stop() == folder / "Take.mid"
    assert loop.clip() == folder / "Take clip.mid"
    assert loop.clip() == folder / "Take clip (2).mid"


@pytest.fixture
def scratch_settings():
    yield
    QSettings().remove("recording")


def test_recording_settings_round_trip(scratch_settings):
    saved = RecordingSettings(
        folder="/tmp/somewhere",
        file_name="{device} {date}",
        tempo_bpm=98,
        start_at_first_note=False,
        record_controllers=False,
        record_pitch_bend=False,
        open_folder_when_done=True,
        loop_seconds=45,
    )
    saved.save()
    assert RecordingSettings.load() == saved


def test_recording_settings_that_no_longer_make_sense_fall_back(scratch_settings):
    QSettings().setValue("recording/tempo_bpm", 9999)
    QSettings().setValue("recording/file_name", "")
    QSettings().setValue("recording/loop_seconds", 99999)
    loaded = RecordingSettings.load()
    assert loaded.tempo_bpm == MAX_TEMPO_BPM
    assert loaded.loop_seconds == MAX_LOOP_SECONDS
    assert loaded.file_name == DEFAULT_FILE_NAME


def test_an_empty_folder_means_the_default_under_music(scratch_settings):
    assert RecordingSettings().folder_path.name == "PianoPlayer"
    assert RecordingSettings(folder="/x/y").folder_path == Path("/x/y")


def test_the_dialog_shows_and_drives_the_recording_settings(scratch_settings):
    dialog = SettingsDialog(
        PianoRollSettings(),
        SoundSettings(),
        lane=NoteLaneSettings(),
        recording=RecordingSettings(tempo_bpm=100),
    )
    assert dialog.recording_tempo_spin.value() == 100
    assert dialog.recording_folder_edit.text() == ""
    assert dialog.recording_folder_edit.placeholderText().endswith("PianoPlayer")

    heard = []
    dialog.recording_changed.connect(heard.append)
    dialog.recording_folder_edit.setText("/tmp/keep")
    dialog.recording_folder_edit.editingFinished.emit()
    dialog.recording_name_edit.setText("  ")
    dialog.recording_name_edit.editingFinished.emit()
    dialog.recording_first_note_check.setChecked(False)
    dialog.loop_length_spin.setValue(30)
    assert heard[-1].loop_seconds == 30
    assert "30 s" in dialog.save_clip_button.text()
    assert heard[-1].folder == "/tmp/keep"
    assert heard[-1].file_name == DEFAULT_FILE_NAME  # a blank name is no name
    assert not heard[-1].start_at_first_note
    assert dialog.recording == heard[-1]
    assert RecordingSettings.load() == heard[-1]


def test_restore_defaults_covers_recording(scratch_settings):
    dialog = SettingsDialog(
        PianoRollSettings(), SoundSettings(), recording=RecordingSettings(tempo_bpm=77)
    )
    dialog._restore_defaults()
    assert dialog.recording == RecordingSettings()
    assert dialog.recording_tempo_spin.value() == RecordingSettings().tempo_bpm


def test_the_clip_buttons_ask_for_a_clip(scratch_settings, monkeypatch, tmp_path):
    dialog = SettingsDialog(PianoRollSettings(), SoundSettings())
    asked = []
    dialog.clip_requested.connect(asked.append)
    dialog.save_clip_button.click()
    chosen = tmp_path / "mine.mid"
    monkeypatch.setattr(
        "pianoplayer.settings.QFileDialog.getSaveFileName",
        lambda *args: (str(chosen), ""),
    )
    dialog.save_clip_as_button.click()
    monkeypatch.setattr(
        "pianoplayer.settings.QFileDialog.getSaveFileName", lambda *args: ("", "")
    )
    dialog.save_clip_as_button.click()  # cancelled: nothing asked
    assert asked == [None, chosen]


# -- the button ---------------------------------------------------------------


def test_the_save_clip_button_is_on_the_bar_and_saves_the_loop():
    from pianoplayer.player_window import BUTTON_HANDLERS, BUTTON_SPECS

    (spec,) = [spec for spec in BUTTON_SPECS if spec.key == "clip"]
    assert not spec.checkable
    assert spec.shortcut == "Ctrl+S"
    assert not spec.icon().isNull()
    saved = []

    class Window:
        def save_clip(self, path=None):
            saved.append(path)

    BUTTON_HANDLERS["clip"](Window(), False)
    assert saved == [None]


def test_right_clicking_save_clip_offers_save_as(
    scratch_settings, monkeypatch, tmp_path
):
    from PySide6.QtCore import Qt

    from pianoplayer.player_window import PlayerWindow

    # A fake device cannot be opened, and the warning would block the test.
    monkeypatch.setattr(PlayerWindow, "_open_port", lambda self: None)
    window = PlayerWindow(midi.MidiDevice("Keys", midi.INPUT))
    button = window.buttons.widgetForAction(window.buttons.action("clip"))
    assert button.contextMenuPolicy() == Qt.ContextMenuPolicy.ActionsContextMenu
    # The button lists its own action too; the menu shows both.
    (save_as,) = [a for a in button.actions() if a.text() == "Save previous MIDI as..."]
    assert save_as.shortcut().toString() == "Ctrl+Shift+S"

    window.piano_roll.note_on(60, 100)
    window.piano_roll.note_off(60)
    chosen = tmp_path / "idea.mid"
    monkeypatch.setattr(
        "pianoplayer.settings.QFileDialog.getSaveFileName",
        lambda *args: (str(chosen), ""),
    )
    save_as.trigger()
    assert read_midi(chosen)[2][0] == (0, midi.NOTE_ON, 60, 100)
    window.close()


def test_a_button_that_is_not_remembered_starts_off_every_run():
    spec = ButtonSpec("record", "Record", checkable=True, remembered=False)
    spec.save(True)
    assert spec.load() is False
    assert QSettings().value(spec.storage_key) is None
    bar = ButtonBar([spec])
    assert not bar.is_checked("record")
    assert "record" in bar.states()
