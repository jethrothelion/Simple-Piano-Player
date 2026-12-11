"""Recording what is played into a Standard MIDI File.

A `Recorder` is fed the same notes, controllers and wheel movements the
sampler hears, stamps each with the clock as it arrives, and on `stop`
writes them out as a format 0 MIDI file: one track, one channel, at the
tempo the settings ask for. Nothing is written until then, so recording
costs a tuple appended per event and nothing per frame.

Alongside it, a `LoopRecorder` is fed the same and never stops: it keeps
only the last stretch of playing, as long as the settings say, so a take
that was never meant to be recorded can still be saved as a clip.

The writer is a few dozen lines rather than a dependency: a MIDI file is a
header, a track of delta-timed events, and an end marker, and this needs
to write exactly one shape of it.
"""

import math
import struct
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from time import perf_counter

from pianoplayer import midi
from pianoplayer.presets import clear_of_devices
from pianoplayer.settings import DEFAULT_FILE_NAME, RecordingSettings

__all__ = ["PPQ", "LoopRecorder", "Recorder", "write_midi_file"]

#: Ticks per quarter note. 480 is what most sequencers default to, and fine
#: enough that a millisecond is a couple of ticks at any tempo.
PPQ = 480

#: Everything is written on the first channel.
CHANNEL = 0

#: The file's extension.
EXTENSION = ".mid"

#: How far ahead of a click a note may be and still be counted as on it,
#: in beats, when a recording is lined up with the metronome.
EARLY_BEATS = 0.25

#: What a clip's file name gets after the recording pattern, so a clip and
#: a recording made in the same second are told apart at a glance.
CLIP_SUFFIX = " clip"

#: Characters no file name may hold, on any of the desktops this runs on.
UNSAFE_CHARACTERS = '/\\:*?"<>|'

MICROSECONDS_PER_MINUTE = 60_000_000

#: A timed event: seconds since the clock started, then the bytes to write.
Event = tuple[float, int, int, int]


class Recorder:
    """Collects what is played, and writes it out as a MIDI file on stop.

    Notes come in as two numbers: the key that was pressed and the note it
    sounded, which differ under an octave shift. The release is keyed by the
    key, so a note held while the shift changes still ends the note it
    started.
    """

    def __init__(
        self,
        settings: RecordingSettings | None = None,
        clock: Callable[[], float] = perf_counter,
    ) -> None:
        self._settings = settings or RecordingSettings()
        self._clock = clock
        self._events: list[Event] = []
        self._started: float | None = None
        self._started_at: datetime | None = None
        self._first_note: float | None = None
        self._sounding: dict[int, int] = {}
        self._fields: dict[str, str] = {}
        self._note_count = 0
        #: The metronome's beats, when a recording is to line up with them:
        #: the clock time of any one beat, and the seconds between two.
        #: None starts the file wherever the settings say.
        self.grid: tuple[float, float] | None = None

    # -- settings ----------------------------------------------------------

    @property
    def settings(self) -> RecordingSettings:
        """Where and how the next file is written."""
        return self._settings

    @settings.setter
    def settings(self, settings: RecordingSettings) -> None:
        self._settings = settings

    # -- state -------------------------------------------------------------

    @property
    def recording(self) -> bool:
        """Whether a recording is in progress."""
        return self._started is not None

    @property
    def note_count(self) -> int:
        """How many notes have been struck since the recording began."""
        return self._note_count

    @property
    def elapsed(self) -> float:
        """Seconds since the recording began; 0 when not recording."""
        return 0.0 if self._started is None else self._clock() - self._started

    # -- recording ---------------------------------------------------------

    def start(self, **fields: str) -> None:
        """Begin a recording, forgetting any that was not stopped.

        The keyword arguments are what the file name's `{fields}` are filled
        from: `device`, `instrument`, and so on.
        """
        self._events = []
        self._sounding = {}
        self._note_count = 0
        self._first_note = None
        self._fields = dict(fields)
        self._started_at = datetime.now()
        self._started = self._clock()

    def note_on(self, key: int, note: int, velocity: int) -> None:
        """Record a key going down, sounding a note at a velocity."""
        if self._started is None:
            return
        now = self._clock()
        if self._first_note is None:
            self._first_note = now
        # A key struck again before it came up ends the note it had first.
        self.note_off(key)
        self._sounding[key] = note
        self._note_count += 1
        self._events.append((now, midi.NOTE_ON | CHANNEL, note, velocity))

    def note_off(self, key: int) -> None:
        """Record a key coming up, ending whatever note it was sounding."""
        note = self._sounding.pop(key, None)
        if note is not None and self._started is not None:
            self._events.append((self._clock(), midi.NOTE_OFF | CHANNEL, note, 0))

    def control_change(self, controller: int, value: int) -> None:
        """Record a controller moving: the pedal, the mod wheel, or any other."""
        if self._started is not None:
            self._events.append(
                (self._clock(), midi.CONTROL_CHANGE | CHANNEL, controller, value)
            )

    def pitch_bend(self, value: int) -> None:
        """Record the pitch wheel moving to a 14-bit position."""
        if self._started is not None:
            self._events.append(
                (
                    self._clock(),
                    midi.PITCH_BEND | CHANNEL,
                    value & 0x7F,
                    (value >> 7) & 0x7F,
                )
            )

    def stop(self) -> Path | None:
        """End the recording and write it out.

        Returns where it was written, or None when no note was played, in
        which case nothing is written: an empty file is a nuisance to find
        later. Keys still down are released at the end, so nothing hangs.
        """
        if self._started is None:
            return None
        for key in list(self._sounding):
            self.note_off(key)
        events, started = self._events, self._started
        first_note, fields, started_at = (
            self._first_note,
            self._fields,
            self._started_at,
        )
        self._started = None
        self._events = []
        if first_note is None:
            return None

        origin = first_note if self._settings.start_at_first_note else started
        if self.grid is not None:
            origin = _beat_before(origin, *self.grid)
        path = _next_path(self._settings, started_at or datetime.now(), fields)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_midi_file(
            path,
            [(max(0.0, at - origin), *rest) for at, *rest in events],
            self._settings.tempo_bpm,
            track_name=fields.get("device", ""),
        )
        return path


class LoopRecorder:
    """Keeps the last stretch of what is played, ready to be saved as a clip.

    Fed exactly what a `Recorder` is, but always listening: events older
    than the loop's length are let go as new ones arrive. What they leave
    behind is remembered, though -- the notes still sounding, where the
    pedal and the wheel were -- so a clip that starts mid-chord or with the
    pedal down starts that way rather than with silence.
    """

    def __init__(
        self,
        settings: RecordingSettings | None = None,
        clock: Callable[[], float] = perf_counter,
    ) -> None:
        self._settings = settings or RecordingSettings()
        self._clock = clock
        self._events: deque[Event] = deque()
        self._sounding: dict[int, int] = {}
        # What the events already let go of left playing, keyed by the
        # note or controller, so a clip can open with it.
        self._carried_notes: dict[int, int] = {}
        self._carried_controllers: dict[int, int] = {}
        self._carried_bend: tuple[int, int] | None = None

    @property
    def settings(self) -> RecordingSettings:
        """How long the loop is, and where and how clips are written."""
        return self._settings

    @settings.setter
    def settings(self, settings: RecordingSettings) -> None:
        self._settings = settings

    @property
    def length(self) -> float:
        """How many seconds of playing the loop holds."""
        return float(self._settings.loop_seconds)

    # -- listening ---------------------------------------------------------

    def note_on(self, key: int, note: int, velocity: int) -> None:
        """Hear a key going down, sounding a note at a velocity."""
        self.note_off(key)
        self._sounding[key] = note
        self._add(midi.NOTE_ON | CHANNEL, note, velocity)

    def note_off(self, key: int) -> None:
        """Hear a key coming up, ending whatever note it was sounding."""
        note = self._sounding.pop(key, None)
        if note is not None:
            self._add(midi.NOTE_OFF | CHANNEL, note, 0)

    def control_change(self, controller: int, value: int) -> None:
        """Hear a controller moving: the pedal, the mod wheel, or any other."""
        self._add(midi.CONTROL_CHANGE | CHANNEL, controller, value)

    def pitch_bend(self, value: int) -> None:
        """Hear the pitch wheel moving to a 14-bit position."""
        self._add(midi.PITCH_BEND | CHANNEL, value & 0x7F, (value >> 7) & 0x7F)

    def clear(self) -> None:
        """Forget everything heard so far, keys still down included."""
        self._events.clear()
        self._sounding.clear()
        self._carried_notes.clear()
        self._carried_controllers.clear()
        self._carried_bend = None

    def _add(self, status: int, data1: int, data2: int) -> None:
        now = self._clock()
        self._events.append((now, status, data1, data2))
        self._forget_before(now - self.length)

    def _forget_before(self, cutoff: float) -> None:
        """Let go of events older than the loop, remembering what they left."""
        events = self._events
        while events and events[0][0] < cutoff:
            _at, status, data1, data2 = events.popleft()
            kind = status & midi.STATUS_MASK
            if kind == midi.NOTE_ON:
                self._carried_notes[data1] = data2
            elif kind == midi.NOTE_OFF:
                self._carried_notes.pop(data1, None)
            elif kind == midi.CONTROL_CHANGE:
                self._carried_controllers[data1] = data2
            elif kind == midi.PITCH_BEND:
                self._carried_bend = (data1, data2)

    # -- clipping ----------------------------------------------------------

    def clip(self, path: Path | None = None, **fields: str) -> Path | None:
        """Write the loop out as a MIDI file, and keep listening.

        Written to `path` when one is given, otherwise into the recordings
        folder under the recording file name with `CLIP_SUFFIX` after it,
        the keyword arguments filling its fields. Returns where it went, or
        None when the loop holds no note, in which case nothing is written.
        Keys still down are ended at the clip's end, but stay down here.
        """
        now = self._clock()
        cutoff = now - self.length
        self._forget_before(cutoff)
        events = list(self._events)
        notes_in_loop = [
            at for at, status, *_ in events if status & midi.STATUS_MASK == midi.NOTE_ON
        ]
        if not notes_in_loop and not self._carried_notes:
            return None

        # Notes and controllers carried in from before the loop sound from
        # its first moment, so the clip starts there; otherwise it can
        # start at the first note, the way a recording does.
        if self._carried_notes or not self._settings.start_at_first_note:
            origin = cutoff
        else:
            origin = notes_in_loop[0]
        opening: list[Event] = [
            (origin, midi.CONTROL_CHANGE | CHANNEL, controller, value)
            for controller, value in self._carried_controllers.items()
        ]
        if self._carried_bend is not None:
            opening.append((origin, midi.PITCH_BEND | CHANNEL, *self._carried_bend))
        opening += [
            (origin, midi.NOTE_ON | CHANNEL, note, velocity)
            for note, velocity in self._carried_notes.items()
        ]
        closing: list[Event] = [
            (now, midi.NOTE_OFF | CHANNEL, note, 0) for note in self._sounding.values()
        ]

        if path is None:
            when = datetime.now()
            path = _next_path(self._settings, when, fields, suffix=CLIP_SUFFIX)
        elif path.suffix.lower() != EXTENSION:
            path = path.with_name(path.name + EXTENSION)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_midi_file(
            path,
            [
                (max(0.0, at - origin), *rest)
                for at, *rest in opening + events + closing
            ],
            self._settings.tempo_bpm,
            track_name=fields.get("device", ""),
        )
        return path


def _next_path(
    settings: RecordingSettings,
    when: datetime,
    fields: dict[str, str],
    suffix: str = "",
) -> Path:
    """Work out a file name from the pattern that is not already taken."""
    values = {
        "date": when.strftime("%Y-%m-%d"),
        "time": when.strftime("%H-%M-%S"),
        **fields,
    }
    name = _safe_name(_fill(settings.file_name, values) + suffix)
    folder = settings.folder_path
    candidate = folder / f"{name}{EXTENSION}"
    counter = 2
    while candidate.exists():
        candidate = folder / f"{name} ({counter}){EXTENSION}"
        counter += 1
    return candidate


def _beat_before(moment: float, beat_at: float, beat_seconds: float) -> float:
    """Return the beat a moment belongs to: the one before it, or just after.

    A note meant for a beat is rarely on it. One a little late belongs to
    the beat before; one a little early belongs to the beat it was reaching
    for, not to the one a whole beat back, which would open the file with
    a beat of silence. "A little" is `EARLY_BEATS`.
    """
    if beat_seconds <= 0:
        return moment
    beats = (moment - beat_at) / beat_seconds
    return beat_at + math.floor(beats + EARLY_BEATS) * beat_seconds


class _Fields(dict):
    """A format map that leaves a field it does not know as it was typed."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _fill(pattern: str, values: dict[str, str]) -> str:
    """Fill the fields in, or fall back to the default name.

    A pattern that will not parse -- a stray brace, say -- must not cost the
    player the take.
    """
    try:
        return pattern.format_map(_Fields(values))
    except (ValueError, LookupError, AttributeError, TypeError):
        return DEFAULT_FILE_NAME.format_map(_Fields(values))


def _safe_name(name: str) -> str:
    """Strip a name down to something every file system accepts."""
    cleaned = "".join("-" if char in UNSAFE_CHARACTERS else char for char in name)
    return clear_of_devices(cleaned.strip().strip(".")) or "Recording"


# -- the file ------------------------------------------------------------------


def write_midi_file(
    path: Path, events: list[Event], tempo_bpm: int, track_name: str = ""
) -> None:
    """Write timed events as a format 0 MIDI file.

    Each event is seconds from the start followed by its status byte and
    two data bytes. They must be in time order, which a recorder's are by
    construction.
    """
    ticks_per_second = PPQ * tempo_bpm / 60.0
    track = bytearray()
    if track_name:
        name = track_name.encode("utf-8")
        track += b"\x00\xff\x03" + _variable_length(len(name)) + name
    microseconds_per_beat = round(MICROSECONDS_PER_MINUTE / tempo_bpm)
    track += b"\x00\xff\x51\x03" + microseconds_per_beat.to_bytes(3, "big")

    last_tick = 0
    for seconds, status, data1, data2 in events:
        tick = round(seconds * ticks_per_second)
        track += _variable_length(tick - last_tick)
        track += bytes((status, data1, data2))
        last_tick = tick
    track += b"\x00\xff\x2f\x00"

    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, PPQ)
    with path.open("wb") as file:
        file.write(header)
        file.write(b"MTrk" + struct.pack(">I", len(track)))
        file.write(track)


def _variable_length(value: int) -> bytes:
    """Encode a delta time the way MIDI files want it: 7 bits per byte."""
    out = bytearray([value & 0x7F])
    value >>= 7
    while value:
        out.insert(0, (value & 0x7F) | 0x80)
        value >>= 7
    return bytes(out)
