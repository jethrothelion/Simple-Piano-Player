"""Playing a MIDI file through the keyboard.

`read_midi_file` turns a Standard MIDI File -- format 0 or 1, any number
of tracks, tempo changes wherever they fall -- into one list of events in
seconds. `MidiPlayer` then plays that list: it keeps an index into it and
a single-shot timer aimed at the next event, so between events nothing
runs at all, and when the timer fires it hands over every event that is
due and aims again. Events go out as signals; the window treats them like
key presses, so the keys light, the lane scrolls, the sampler sounds and
the recorder hears them, all through the paths that already exist.
"""

import struct
from bisect import bisect_left
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from pianoplayer import midi

__all__ = ["MidiFileError", "MidiPlayer", "PlayableEvent", "read_midi_file"]

#: The General MIDI percussion channel, counted from 0. A piano has no use
#: for a drum part, so notes on it are left out.
PERCUSSION_CHANNEL = 9

#: The tempo a file plays at until it says otherwise: MIDI's own default.
DEFAULT_MICROSECONDS_PER_BEAT = 500_000

#: Status nibbles and how many data bytes follow each.
DATA_BYTES = {
    0x80: 2,  # note off
    0x90: 2,  # note on
    0xA0: 2,  # polyphonic aftertouch
    0xB0: 2,  # control change
    0xC0: 1,  # program change
    0xD0: 1,  # channel pressure
    0xE0: 2,  # pitch bend
}
META_EVENT = 0xFF
SYSEX_START = 0xF0
SYSEX_END = 0xF7
TEMPO_META = 0x51

#: Event kinds, as the player reports them.
NOTE_ON = "note_on"
NOTE_OFF = "note_off"
CONTROL_CHANGE = "control_change"
PITCH_BEND = "pitch_bend"

#: The sustain, sostenuto and soft pedals. A file stopped part-way would
#: otherwise leave whichever was down held down, with nothing to lift it:
#: every note played afterwards would ring on as if a foot were still there.
PEDAL_CONTROLLERS = frozenset({64, 66, 67})

#: How often the player reports where it is, for a progress bar. Ten times
#: a second reads as continuous and costs nothing worth counting.
PROGRESS_INTERVAL_MS = 100


class MidiFileError(ValueError):
    """The file is not a MIDI file this can play."""


@dataclass(frozen=True, slots=True)
class PlayableEvent:
    """One thing to do at one moment: a note, a controller or the wheel."""

    seconds: float
    kind: str
    #: The note, the controller number, or the wheel's 14-bit position.
    data1: int
    #: The velocity or the controller's value; unused for the wheel.
    data2: int = 0


# -- reading ---------------------------------------------------------------------


def read_midi_file(path: Path) -> list[PlayableEvent]:
    """Read a MIDI file into one time-ordered list of playable events.

    Every track is merged; tempo changes apply from wherever they appear,
    so a format 1 file's tempo track governs the rest. Percussion is left
    out, and so is anything a piano cannot do with -- aftertouch, program
    changes, system exclusive.
    """
    data = path.read_bytes()
    division, tracks = _split_tracks(data)

    timed: list[tuple[int, int, int, int, int]] = []  # tick, order, status, d1, d2
    order = 0
    try:
        for track in tracks:
            for tick, status, data1, data2 in _read_track(track):
                timed.append((tick, order, status, data1, data2))
                order += 1
    except IndexError as error:
        raise MidiFileError("A track ends in the middle of an event.") from error
    timed.sort()

    events: list[PlayableEvent] = []
    seconds = 0.0
    last_tick = 0
    seconds_per_tick = DEFAULT_MICROSECONDS_PER_BEAT / 1_000_000 / division
    for tick, _order, status, data1, data2 in timed:
        seconds += (tick - last_tick) * seconds_per_tick
        last_tick = tick
        if status == META_EVENT:  # a tempo change, the one meta event kept
            microseconds = (data1 << 8) | data2
            seconds_per_tick = microseconds / 1_000_000 / division
            continue
        kind = status & midi.STATUS_MASK
        channel = status & 0x0F
        if kind == midi.NOTE_ON and data2 > 0:
            if channel != PERCUSSION_CHANNEL:
                events.append(PlayableEvent(seconds, NOTE_ON, data1, data2))
        elif kind in (midi.NOTE_OFF, midi.NOTE_ON):
            if channel != PERCUSSION_CHANNEL:
                events.append(PlayableEvent(seconds, NOTE_OFF, data1))
        elif kind == midi.CONTROL_CHANGE:
            events.append(PlayableEvent(seconds, CONTROL_CHANGE, data1, data2))
        elif kind == midi.PITCH_BEND:
            events.append(PlayableEvent(seconds, PITCH_BEND, data1 | (data2 << 7)))
    return events


def _split_tracks(data: bytes) -> tuple[int, list[bytes]]:
    """Check the header and return the ticks per beat and each track's bytes."""
    if len(data) < 14 or data[:4] != b"MThd":
        raise MidiFileError("Not a MIDI file: it does not start with a MIDI header.")
    length, fmt, count, division = struct.unpack(">IHHH", data[4:14])
    if fmt not in (0, 1):
        raise MidiFileError(f"MIDI format {fmt} files are not supported.")
    if division & 0x8000:
        raise MidiFileError("SMPTE-timed MIDI files are not supported.")
    if division == 0:
        raise MidiFileError("The file has no timing resolution.")

    tracks: list[bytes] = []
    pos = 8 + length
    while pos + 8 <= len(data) and len(tracks) < count:
        chunk, size = (
            data[pos : pos + 4],
            struct.unpack(">I", data[pos + 4 : pos + 8])[0],
        )
        body = data[pos + 8 : pos + 8 + size]
        pos += 8 + size
        if chunk == b"MTrk":
            tracks.append(body)
    if not tracks:
        raise MidiFileError("The file has no tracks.")
    return division, tracks


def _read_track(track: bytes):  # noqa: ANN202 (a generator of plain tuples)
    """Yield (tick, status, data1, data2) for each event of one track.

    Tempo changes come out with status 0xFF and the microseconds per beat
    split across the two data bytes; every other meta event, and system
    exclusive, is skipped over. Running status is honoured.
    """
    pos, tick, status = 0, 0, 0
    length = len(track)
    while pos < length:
        delta, pos = _read_variable_length(track, pos)
        tick += delta
        if pos >= length:
            break
        byte = track[pos]
        if byte == META_EVENT:
            kind = track[pos + 1]
            size, pos = _read_variable_length(track, pos + 2)
            payload = track[pos : pos + size]
            pos += size
            if kind == TEMPO_META and size == 3:
                microseconds = int.from_bytes(payload, "big")
                yield tick, META_EVENT, microseconds >> 8, microseconds & 0xFF
            continue
        if byte in (SYSEX_START, SYSEX_END):
            size, pos = _read_variable_length(track, pos + 1)
            pos += size
            continue
        if byte & 0x80:
            status = byte
            pos += 1
        elif status == 0:
            raise MidiFileError("The file has a data byte before any status byte.")
        count = DATA_BYTES.get(status & midi.STATUS_MASK)
        if count is None:
            raise MidiFileError(f"Unexpected status byte {status:#04x} in a track.")
        data1 = track[pos]
        data2 = track[pos + 1] if count == 2 else 0
        pos += count
        yield tick, status, data1, data2


def _read_variable_length(data: bytes, pos: int) -> tuple[int, int]:
    """Decode a 7-bits-per-byte number, returning it and the position after."""
    value = 0
    while True:
        byte = data[pos]
        pos += 1
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            return value, pos


# -- playing -------------------------------------------------------------------


class MidiPlayer(QObject):
    """Plays a list of events on time, as signals.

    `note_off` is also emitted for every note still sounding when playback
    stops or pauses, or the position jumps, so nothing hangs. For the same
    reason a pedal the file has down is lifted then, and a bent pitch wheel
    brought back to rest. What was sounding at a pause -- notes, pedals and
    the wheel -- comes back on resume, so a chord held across the pause
    returns rather than dropping out.

    Playback is `playing` from `play` until `stop` or the end of the file,
    paused or not. While paused the clock is stopped; `position` holds.
    """

    note_on = Signal(int, int)  # note, velocity
    note_off = Signal(int)
    control_change = Signal(int, int)  # controller, value
    pitch_bend = Signal(int)  # 14-bit position
    finished = Signal()
    #: Where playback is and how long the file is, in seconds. Sent ten
    #: times a second while running, and at once on any jump.
    progress = Signal(float, float)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._events: list[PlayableEvent] = []
        self._times: list[float] = []
        self._path: Path | None = None
        self._index = 0
        #: The clock reading that was position 0; None when not playing.
        self._started: float | None = None
        #: Where the clock stopped, while paused.
        self._paused_at: float | None = None
        #: note -> velocity, for everything sounding right now.
        self._sounding: dict[int, int] = {}
        #: controller -> value, for every pedal the file has down.
        self._pedals: dict[int, int] = {}
        #: Where the file has the pitch wheel, as a 14-bit position.
        self._bend = midi.PITCH_BEND_CENTRE
        #: What was sounding when the pause came, to bring back on resume:
        #: the notes, the pedals, and where the wheel was.
        self._held_over: dict[int, int] = {}
        self._pedals_over: dict[int, int] = {}
        self._bend_over = midi.PITCH_BEND_CENTRE

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        # Coarse timers may fire 5% late; a run of quavers would drift.
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._dispatch)

        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(PROGRESS_INTERVAL_MS)
        self._progress_timer.timeout.connect(self._report)

    # -- state -------------------------------------------------------------

    @property
    def path(self) -> Path | None:
        """The file loaded, if any."""
        return self._path

    @property
    def playing(self) -> bool:
        """Whether a file is under way, paused or not."""
        return self._started is not None

    @property
    def paused(self) -> bool:
        """Whether playback is under way but held still."""
        return self._paused_at is not None

    @property
    def duration(self) -> float:
        """How long the loaded file runs, in seconds."""
        return self._times[-1] if self._times else 0.0

    @property
    def position(self) -> float:
        """Seconds into the file; held while paused, 0 when stopped."""
        if self._started is None:
            return 0.0
        if self._paused_at is not None:
            return self._paused_at
        return perf_counter() - self._started

    # -- control -----------------------------------------------------------

    def load(self, path: Path) -> None:
        """Read a file in, stopping whatever was playing."""
        self.stop()
        self._events = read_midi_file(path)
        self._times = [event.seconds for event in self._events]
        self._path = path

    def play(self) -> None:
        """Start the loaded file from the top."""
        self.stop()
        if not self._events:
            self.finished.emit()
            return
        self._index = 0
        self._started = perf_counter()
        self._progress_timer.start()
        self._report()
        self._dispatch()

    def pause(self) -> None:
        """Hold still, letting go of every note until playback resumes."""
        if self._started is None or self._paused_at is not None:
            return
        self._paused_at = perf_counter() - self._started
        self._timer.stop()
        self._progress_timer.stop()
        self._held_over = dict(self._sounding)
        self._pedals_over = dict(self._pedals)
        self._bend_over = self._bend
        self._release_sounding()
        self._report()

    def resume(self) -> None:
        """Carry on from where the pause came, notes that were held and all."""
        if self._paused_at is None:
            return
        self._started = perf_counter() - self._paused_at
        self._paused_at = None
        # The pedals first, so the notes come back under them.
        for controller, value in sorted(self._pedals_over.items()):
            self._pedals[controller] = value
            self.control_change.emit(controller, value)
        if self._bend_over != midi.PITCH_BEND_CENTRE:
            self._bend = self._bend_over
            self.pitch_bend.emit(self._bend)
        for note, velocity in sorted(self._held_over.items()):
            self._sounding[note] = velocity
            self.note_on.emit(note, velocity)
        self._forget_held_over()
        self._progress_timer.start()
        self._report()
        self._dispatch()

    def toggle_pause(self) -> None:
        """Pause if running, resume if paused."""
        if self.paused:
            self.resume()
        else:
            self.pause()

    def seek(self, seconds: float) -> None:
        """Jump to a point in the file, paused or not.

        Notes sounding at the old place are released, and its pedals and
        wheel let go; a note or a pedal the new place is inside will not
        take hold until its own event comes round again, which is what a
        sequencer does too.
        """
        if self._started is None:
            return
        seconds = max(0.0, min(self.duration, float(seconds)))
        self._timer.stop()
        self._release_sounding()
        self._forget_held_over()
        self._index = bisect_left(self._times, seconds)
        if self._paused_at is not None:
            self._paused_at = seconds
        else:
            self._started = perf_counter() - seconds
        self._report()
        if self._paused_at is None:
            self._dispatch()

    def stop(self) -> None:
        """Stop, releasing every note still sounding."""
        if self._started is None:
            return
        self._timer.stop()
        self._progress_timer.stop()
        self._started = None
        self._paused_at = None
        self._forget_held_over()
        self._release_sounding()

    # -- the clock ---------------------------------------------------------

    def _release_sounding(self) -> None:
        """Let go of everything the file is holding: notes, pedals, the wheel.

        The notes first, so a pedal coming up finds them already released
        and damps them, rather than the other way about.
        """
        for note in sorted(self._sounding):
            self.note_off.emit(note)
        self._sounding.clear()
        for controller in sorted(self._pedals):
            self.control_change.emit(controller, 0)
        self._pedals.clear()
        if self._bend != midi.PITCH_BEND_CENTRE:
            self._bend = midi.PITCH_BEND_CENTRE
            self.pitch_bend.emit(self._bend)

    def _forget_held_over(self) -> None:
        self._held_over = {}
        self._pedals_over = {}
        self._bend_over = midi.PITCH_BEND_CENTRE

    def _report(self) -> None:
        self.progress.emit(self.position, self.duration)

    def _dispatch(self) -> None:
        """Send everything that is due, then aim the timer at what is next."""
        if self._started is None or self._paused_at is not None:
            return
        events = self._events
        now = perf_counter() - self._started
        while self._index < len(events) and events[self._index].seconds <= now:
            self._send(events[self._index])
            self._index += 1
        if self._index >= len(events):
            self.stop()
            self.finished.emit()
            return
        wait = events[self._index].seconds - (perf_counter() - self._started)
        self._timer.start(max(0, round(wait * 1000)))

    def _send(self, event: PlayableEvent) -> None:
        if event.kind == NOTE_ON:
            self._sounding[event.data1] = event.data2
            self.note_on.emit(event.data1, event.data2)
        elif event.kind == NOTE_OFF:
            self._sounding.pop(event.data1, None)
            self.note_off.emit(event.data1)
        elif event.kind == CONTROL_CHANGE:
            if event.data1 in PEDAL_CONTROLLERS:
                if event.data2:
                    self._pedals[event.data1] = event.data2
                else:
                    self._pedals.pop(event.data1, None)
            self.control_change.emit(event.data1, event.data2)
        else:
            self._bend = event.data1
            self.pitch_bend.emit(event.data1)
