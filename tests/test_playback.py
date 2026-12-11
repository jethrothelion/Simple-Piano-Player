"""Playing a MIDI file: what is read out of it, and when it is sent.

Files are built by hand here, byte by byte, so the reader is checked on
the shapes real files take -- several tracks, tempo changes, running
status, a note-on at velocity zero -- and not only on what the recorder
writes. The player is driven with a clock the tests turn by hand.
"""

import struct

import pytest

from pianoplayer import playback
from pianoplayer.playback import (
    CONTROL_CHANGE,
    NOTE_OFF,
    NOTE_ON,
    PITCH_BEND,
    MidiFileError,
    MidiPlayer,
    PlayableEvent,
    read_midi_file,
)
from pianoplayer.player_window import BUTTON_HANDLERS, BUTTON_SPECS
from pianoplayer.recorder import Recorder
from pianoplayer.settings import RecordingSettings

PPQ = 96

#: What the player sends to let go of the sustain pedal and the pitch wheel.
PEDAL_UP = ("cc", 64, 0)
AT_REST = ("bend", 8192)


def header(fmt=0, tracks=1, division=PPQ):
    return b"MThd" + struct.pack(">IHHH", 6, fmt, tracks, division)


def track(*events):
    body = b"".join(events) + b"\x00\xff\x2f\x00"
    return b"MTrk" + struct.pack(">I", len(body)) + body


def tempo(microseconds_per_beat):
    return b"\x00\xff\x51\x03" + microseconds_per_beat.to_bytes(3, "big")


def midi_file(tmp_path, *chunks, fmt=0, division=PPQ):
    path = tmp_path / "song.mid"
    path.write_bytes(header(fmt, len(chunks), division) + b"".join(chunks))
    return path


# -- reading ------------------------------------------------------------------


def test_what_the_recorder_writes_reads_back_the_same(tmp_path):
    clock = {"t": 0.0}
    recorder = Recorder(
        RecordingSettings(folder=str(tmp_path), file_name="take"),
        clock=lambda: clock["t"],
    )
    recorder.start()
    recorder.note_on(60, 60, 100)
    recorder.control_change(64, 127)
    clock["t"] = 0.5
    recorder.pitch_bend(9000)
    clock["t"] = 1.0
    recorder.note_off(60)
    events = read_midi_file(recorder.stop())
    assert events == [
        PlayableEvent(0.0, NOTE_ON, 60, 100),
        PlayableEvent(0.0, CONTROL_CHANGE, 64, 127),
        PlayableEvent(0.5, PITCH_BEND, 9000),
        PlayableEvent(1.0, NOTE_OFF, 60),
    ]


def test_a_beat_lasts_half_a_second_until_a_tempo_change_says_otherwise(tmp_path):
    # One beat at the default 120, then a change to 60 and one more beat.
    path = midi_file(
        tmp_path,
        track(
            b"\x00\x90\x3c\x40",
            bytes([PPQ]) + b"\x80\x3c\x00",
            tempo(1_000_000),
            b"\x00\x90\x3e\x40",
            bytes([PPQ]) + b"\x80\x3e\x00",
        ),
    )
    seconds = [event.seconds for event in read_midi_file(path)]
    assert seconds == pytest.approx([0.0, 0.5, 0.5, 1.5])


def test_tracks_are_merged_and_a_tempo_track_governs_the_others(tmp_path):
    path = midi_file(
        tmp_path,
        track(tempo(250_000)),  # 240 bpm: a beat is a quarter second
        track(b"\x00\x90\x3c\x40", bytes([PPQ]) + b"\x80\x3c\x00"),
        track(bytes([PPQ // 2]) + b"\x90\x40\x40", bytes([PPQ // 2]) + b"\x80\x40\x00"),
        fmt=1,
    )
    events = read_midi_file(path)
    assert [(e.seconds, e.kind, e.data1) for e in events] == pytest.approx(
        [
            (0.0, NOTE_ON, 60),
            (0.125, NOTE_ON, 64),
            (0.25, NOTE_OFF, 60),
            (0.25, NOTE_OFF, 64),
        ]
    )


def test_running_status_and_velocity_zero_are_understood(tmp_path):
    path = midi_file(
        tmp_path,
        track(
            b"\x00\x90\x3c\x40", b"\x10\x3c\x00", b"\x00\x3e\x50"
        ),  # no status repeated
    )
    events = read_midi_file(path)
    assert [(e.kind, e.data1, e.data2) for e in events] == [
        (NOTE_ON, 60, 64),
        (NOTE_OFF, 60, 0),
        (NOTE_ON, 62, 80),
    ]


def test_percussion_and_things_a_piano_cannot_use_are_left_out(tmp_path):
    path = midi_file(
        tmp_path,
        track(
            b"\x00\x99\x24\x7f",  # a kick drum on channel 10
            b"\x00\xc0\x05",  # program change
            b"\x00\xd0\x40",  # channel pressure
            b"\x00\xa0\x3c\x40",  # polyphonic aftertouch
            b"\x00\xf0\x03\x01\x02\xf7",  # system exclusive
            b"\x00\xff\x03\x04Name",  # a track name
            b"\x00\x91\x3c\x40",  # a note on channel 2, which is kept
        ),
    )
    assert read_midi_file(path) == [PlayableEvent(0.0, NOTE_ON, 60, 64)]


def test_multi_byte_delta_times_are_decoded(tmp_path):
    path = midi_file(
        tmp_path,
        track(b"\x00\x90\x3c\x40", b"\x81\x00\x80\x3c\x00"),  # 128 ticks
    )
    events = read_midi_file(path)
    assert events[1].seconds == pytest.approx(128 / PPQ * 0.5)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"RIFF" + bytes(20), "not start with a MIDI header"),
        (header(fmt=2) + track(), "format 2"),
        (header(division=0xE7A0) + track(), "SMPTE"),
        (header(division=0) + track(), "timing resolution"),
        (header(tracks=1), "no tracks"),
        # A track that says it is four bytes long and stops after three.
        (header() + b"MTrk" + struct.pack(">I", 4) + b"\x00\x90\x3c", "middle of"),
    ],
)
def test_files_that_cannot_be_played_are_refused_with_a_reason(tmp_path, data, message):
    path = tmp_path / "bad.mid"
    path.write_bytes(data)
    with pytest.raises(MidiFileError, match=message):
        read_midi_file(path)


# -- playing ------------------------------------------------------------------


@pytest.fixture
def clock(monkeypatch):
    now = {"t": 50.0}
    monkeypatch.setattr(playback, "perf_counter", lambda: now["t"])

    def advance(seconds):
        now["t"] += seconds

    advance.now = lambda: now["t"]
    return advance


@pytest.fixture
def player(qt_app, clock, tmp_path):
    path = midi_file(
        tmp_path,
        track(
            b"\x00\x90\x3c\x64",
            b"\x00\xb0\x40\x7f",
            bytes([PPQ]) + b"\x80\x3c\x00",
            b"\x00\x90\x40\x50",
            bytes([PPQ]) + b"\xe0\x00\x60",
            b"\x00\x80\x40\x00",
        ),
    )
    player = MidiPlayer()
    player.load(path)
    return player


@pytest.fixture
def heard(player):
    events = []
    player.note_on.connect(lambda note, velocity: events.append(("on", note, velocity)))
    player.note_off.connect(lambda note: events.append(("off", note)))
    player.control_change.connect(lambda cc, value: events.append(("cc", cc, value)))
    player.pitch_bend.connect(lambda value: events.append(("bend", value)))
    player.finished.connect(lambda: events.append("finished"))
    return events


def test_loading_reports_the_file_and_its_length(player, tmp_path):
    assert player.path == tmp_path / "song.mid"
    assert player.duration == pytest.approx(1.0)
    assert not player.playing


def test_events_go_out_when_their_time_comes_and_not_before(player, heard, clock):
    player.play()
    assert heard == [("on", 60, 100), ("cc", 64, 127)]
    assert player._timer.isActive()
    clock(0.25)
    player._dispatch()
    assert heard == [("on", 60, 100), ("cc", 64, 127)]
    clock(0.25)
    player._dispatch()
    assert heard[2:] == [("off", 60), ("on", 64, 80)]
    clock(0.5)
    player._dispatch()
    # The file ends with the pedal down and the wheel bent; both are let go.
    assert heard[4:] == [
        ("bend", 0x60 << 7),
        ("off", 64),
        PEDAL_UP,
        AT_REST,
        "finished",
    ]
    assert not player.playing
    assert not player._timer.isActive()


def test_the_timer_is_aimed_at_the_next_event(player, clock):
    player.play()
    assert player._timer.interval() == 500
    clock(0.4)
    player._dispatch()
    assert player._timer.interval() == 100


def test_stopping_releases_what_is_sounding_and_only_that(player, heard, clock):
    player.play()
    clock(0.5)
    player._dispatch()  # 60 released, 64 sounding
    player.stop()
    assert heard[-2:] == [("off", 64), PEDAL_UP]
    assert heard.count(("off", 60)) == 1
    assert not player.playing
    said = list(heard)
    player.stop()  # a second stop is nothing
    assert heard == said


def test_letting_go_lifts_the_pedal_after_the_notes_and_rests_the_wheel(
    qt_app, tmp_path
):
    path = midi_file(
        tmp_path,
        track(
            b"\x00\xb0\x40\x7f",  # sustain down
            b"\x00\xb0\x43\x7f",  # soft pedal down
            b"\x00\xb0\x07\x50",  # volume: not a pedal, and left alone
            b"\x00\xe0\x00\x60",
            b"\x00\x90\x3c\x64",
            bytes([PPQ]) + b"\x80\x3c\x00",
        ),
    )
    player = MidiPlayer()
    player.load(path)
    events = []
    player.note_off.connect(lambda note: events.append(("off", note)))
    player.control_change.connect(lambda cc, value: events.append(("cc", cc, value)))
    player.pitch_bend.connect(lambda value: events.append(("bend", value)))
    player.play()
    del events[:]
    player.stop()
    # Notes first: a pedal coming up damps a note already let go of.
    assert events == [("off", 60), PEDAL_UP, ("cc", 67, 0), AT_REST]


def test_a_pedal_the_file_lifted_itself_is_not_lifted_again(qt_app, tmp_path):
    path = midi_file(
        tmp_path,
        track(
            b"\x00\xb0\x40\x7f",
            b"\x00\xb0\x40\x00",
            b"\x00\xe0\x00\x60",
            b"\x00\xe0\x00\x40",  # back to rest
            bytes([PPQ]) + b"\x90\x3c\x64",
        ),
    )
    player = MidiPlayer()
    player.load(path)
    events = []
    player.control_change.connect(lambda cc, value: events.append(("cc", cc, value)))
    player.pitch_bend.connect(lambda value: events.append(("bend", value)))
    player.play()
    del events[:]
    player.stop()
    assert events == []


def test_playing_again_starts_from_the_top(player, heard, clock):
    player.play()
    clock(0.5)
    player._dispatch()
    player.play()
    assert heard[-4:] == [("off", 64), PEDAL_UP, ("on", 60, 100), ("cc", 64, 127)]
    assert player.position == 0.0


def test_an_empty_file_finishes_at_once(qt_app, tmp_path, heard, player):
    empty = midi_file(tmp_path, track())
    player.load(empty)
    player.play()
    assert heard[-1] == "finished"
    assert not player.playing


# -- the button ---------------------------------------------------------------


def test_the_play_button_is_on_the_bar_and_not_remembered():
    (spec,) = [spec for spec in BUTTON_SPECS if spec.key == "play"]
    assert spec.checkable and not spec.remembered
    assert spec.shortcut == "Ctrl+O"
    assert "play" in BUTTON_HANDLERS


# -- pause, seek, progress ----------------------------------------------------


def test_pausing_stops_the_clock_and_lets_go_of_notes(player, heard, clock):
    player.play()
    clock(0.6)
    player._dispatch()  # 64 sounding
    player.pause()
    assert player.paused and player.playing
    assert heard[-2:] == [("off", 64), PEDAL_UP]  # or the note would ring on
    assert player.position == pytest.approx(0.6)
    assert not player._timer.isActive()
    clock(5.0)
    assert player.position == pytest.approx(0.6)  # held still
    said = list(heard)
    player._dispatch()  # a stray tick does nothing while paused
    assert heard == said


def test_resuming_brings_back_what_was_sounding_and_carries_on(player, heard, clock):
    player.play()
    clock(0.6)
    player._dispatch()
    player.pause()
    clock(3.0)
    player.resume()
    assert not player.paused
    # The chord comes back, under the pedal it was held with.
    assert heard[-2:] == [("cc", 64, 127), ("on", 64, 80)]
    assert player.position == pytest.approx(0.6)
    clock(0.4)
    player._dispatch()
    assert heard[-5:] == [
        ("bend", 0x60 << 7),
        ("off", 64),
        PEDAL_UP,
        AT_REST,
        "finished",
    ]


def test_toggle_pause_goes_both_ways(player):
    player.play()
    player.toggle_pause()
    assert player.paused
    player.toggle_pause()
    assert not player.paused


def test_pausing_when_not_playing_is_nothing(player, heard):
    player.pause()
    player.resume()
    assert not player.playing and heard == []


def test_seeking_jumps_the_clock_and_releases_the_old_notes(player, heard, clock):
    player.play()  # 60 sounding
    player.seek(0.75)
    assert heard[-2:] == [("off", 60), PEDAL_UP]
    assert player.position == pytest.approx(0.75)
    assert player._timer.interval() == 250  # aimed at the events at 1.0
    clock(0.25)
    player._dispatch()
    # The pedal went down before the place jumped to, so it is not down now.
    assert heard[-4:] == [("bend", 0x60 << 7), ("off", 64), AT_REST, "finished"]


def test_seeking_while_paused_holds_the_new_place(player, heard, clock):
    player.play()
    player.pause()
    player.seek(0.5)
    assert player.paused
    assert player.position == pytest.approx(0.5)
    assert not player._timer.isActive()
    assert player._index == 2  # the events at 0.5 are next
    player.resume()
    assert heard[-1] == ("on", 64, 80)  # and go out the moment it resumes


def test_seeking_is_kept_inside_the_file(player):
    player.play()
    player.seek(-3)
    assert player.position == 0.0
    player.seek(99)  # past the end is the end, and the end is finishing
    assert not player.playing


def test_progress_is_reported_on_every_jump_and_while_running(player, clock):
    reports = []
    player.progress.connect(lambda position, duration: reports.append(position))
    player.play()
    assert reports == [0.0]
    assert player._progress_timer.isActive()
    clock(0.3)
    player._report()
    player.pause()
    assert reports[-2:] == pytest.approx([0.3, 0.3])
    assert not player._progress_timer.isActive()
    player.seek(0.5)
    assert reports[-1] == pytest.approx(0.5)
    player.stop()
    assert not player._progress_timer.isActive()


# -- the playback bar ---------------------------------------------------------


def test_the_bar_shows_where_the_file_is(qt_app):
    from pianoplayer.playback_bar import PlaybackBar, format_time

    assert format_time(0) == "0:00"
    assert format_time(65.9) == "1:05"
    assert format_time(-1) == "0:00"

    bar = PlaybackBar()
    bar.set_file_name("song.mid")
    bar.show_progress(12.0, 90.0)
    assert bar.name_label.text() == "song.mid"
    assert bar.time_label.text() == "0:12 / 1:30"
    assert (bar.slider.maximum(), bar.slider.value()) == (90_000, 12_000)


def test_the_bar_asks_rather_than_acts(qt_app):
    from pianoplayer.playback_bar import PlaybackBar

    bar = PlaybackBar()
    asked = []
    bar.pause_toggled.connect(asked.append)
    bar.seek_requested.connect(asked.append)

    bar.pause_button.click()
    assert asked == [True]  # asks to pause, but does not show itself paused
    assert not bar.paused and bar.pause_button.text() == "Pause"
    bar.set_paused(True)
    assert bar.pause_button.text() == "Resume"
    bar.pause_button.click()
    assert asked == [True, False]

    bar.show_progress(0.0, 60.0)
    bar.slider.setSliderDown(True)
    bar.slider.setSliderPosition(45_000)
    bar.show_progress(1.0, 60.0)  # ignored while the user holds the bar
    assert bar.slider.sliderPosition() == 45_000
    bar.slider.setSliderDown(False)
    bar.slider.sliderReleased.emit()
    assert asked[-1] == pytest.approx(45.0)


def test_a_click_on_the_bar_seeks_there_and_lets_go(qt_app):
    """Through the mouse, not the API: the slider must let go after a click."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from pianoplayer.playback_bar import PlaybackBar

    bar = PlaybackBar()
    bar.resize(600, 40)
    bar.show()
    bar.show_progress(0.0, 100.0)
    asked = []
    bar.seek_requested.connect(asked.append)

    slider = bar.slider
    at = QPoint(round(slider.width() * 0.75), slider.height() // 2)
    left, plain = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    QTest.mousePress(slider, left, plain, at)
    QTest.mouseRelease(slider, left, plain, at)
    assert not slider.isSliderDown()
    assert len(asked) == 1 and asked[0] == pytest.approx(75.0, abs=3.0)

    bar.show_progress(10.0, 100.0)
    assert slider.value() == 10_000, "progress reaches the bar again"
