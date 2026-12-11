"""MIDI backend: device discovery, note helpers, and live input.

This talks to python-rtmidi directly rather than going through mido, because
of what closing a port with a callback on it takes. rtmidi runs a callback on
a thread of its own, and closing the port joins that thread -- while the
thread closing it holds the GIL, which a callback that is just arriving is
waiting for. Neither can move. mido's ports always have a callback, and its
setter re-registers the wrapper even when you clear it, so there is no
closing one safely.

A port here can be opened either way. With no callback rtmidi buffers
messages in C and `poll` drains them, so no Python ever runs on that thread
and nothing has to be asked more often than the caller cares to ask. With
one, each message is put in a queue and the caller is told at once, so it
need not ask at all until told -- and `close` takes the callback off and
lets go of the GIL for a moment before it closes, which is what gives a
callback already on its way the chance to finish.
"""

import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

try:
    import rtmidi
except ImportError:  # keep the app usable without the MIDI stack installed
    rtmidi = None

__all__ = [
    "ControlChange",
    "MidiDevice",
    "MidiInputPort",
    "MidiUnavailableError",
    "NoteEvent",
    "PitchBend",
    "backend_available",
    "backend_name",
    "detect_keyboard_range",
    "is_black_key",
    "list_devices",
    "list_inputs",
    "list_outputs",
    "note_name",
    "open_input",
    "transpose",
    "transposes",
]

INPUT = "input"
OUTPUT = "output"

#: Semitone offsets within an octave that fall on a white key.
WHITE_KEY_OFFSETS = frozenset({0, 2, 4, 5, 7, 9, 11})

NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")

SEMITONES_PER_OCTAVE = 12

#: The MIDI note numbers that exist at all.
LOWEST_MIDI_NOTE = 0
HIGHEST_MIDI_NOTE = 127

#: MIDI status bytes, once the channel nibble is masked off.
STATUS_MASK = 0xF0
NOTE_ON = 0x90
NOTE_OFF = 0x80
CONTROL_CHANGE = 0xB0
PITCH_BEND = 0xE0

#: How long `close` lets go of the GIL for, so that a callback already on its
#: way can run before the port is closed under it. A callback takes a few
#: microseconds once it has the GIL; this is thousands of times that.
CALLBACK_SETTLE_SECONDS = 0.02

#: The modulation wheel, by universal convention.
MOD_WHEEL_CC = 1

#: Pitch bend is 14 bits across two bytes, with the wheel at rest in the
#: middle. The upper half has one more step in it than the lower, which is
#: why pushing all the way up is a hair short of pulling all the way down.
PITCH_BEND_CENTRE = 8192

#: First and last note of each standard keyboard size. These are the ranges
#: the hardware actually ships with, not arbitrary spans.
KEYBOARD_RANGES = {
    25: (48, 72),  # C3 - C5
    37: (48, 84),  # C3 - C6
    49: (36, 84),  # C2 - C6
    61: (36, 96),  # C2 - C7
    76: (28, 103),  # E1 - G7
    88: (21, 108),  # A0 - C8
}

#: Matches a key count in a device name, but not one glued to other digits,
#: so "Launchkey 61" hits while a port id like "610" or "20:1" does not.
_KEY_COUNT_PATTERN = re.compile(r"(?<!\d)(88|76|61|49|37|25)(?!\d)")


class MidiUnavailableError(RuntimeError):
    """Raised when an operation needs a MIDI backend and there isn't one."""


@dataclass(frozen=True)
class MidiDevice:
    """A single MIDI port as reported by the backend."""

    name: str
    direction: str  # INPUT or OUTPUT

    def __str__(self) -> str:
        return f"[{self.direction}] {self.name}"


#: Stands in for a device when a keyboard is opened without one, to be
#: played from the typing keyboard and the mouse. It names no port, so
#: none is opened for it.
NO_DEVICE = MidiDevice("Computer keyboard", "none")


@dataclass(frozen=True)
class NoteEvent:
    """A key going down or coming up."""

    note: int
    velocity: int
    is_on: bool


@dataclass(frozen=True)
class ControlChange:
    """A controller moving, such as the sustain pedal."""

    controller: int
    value: int


@dataclass(frozen=True)
class PitchBend:
    """The pitch wheel moving. `value` is 14 bits, at rest in the middle."""

    value: int

    @property
    def offset(self) -> float:
        """How far the wheel is pushed, -1 fully down to 1 fully up."""
        return (self.value - PITCH_BEND_CENTRE) / PITCH_BEND_CENTRE


class MidiInputPort:
    """An open input port, drained by `poll`.

    Given `on_arrival`, the port calls it whenever the device sends
    something, so `poll` need only be called then. It is called on rtmidi's
    thread, not the caller's, and so must do no more than pass the word on.
    Without it nothing is said and the port has to be polled on a timer.
    """

    def __init__(
        self,
        handle: "rtmidi.MidiIn",
        name: str,
        on_arrival: Callable[[], None] | None = None,
    ) -> None:
        self._handle: rtmidi.MidiIn | None = handle
        self.name = name
        #: Raw messages the callback has taken in and `poll` has not yet
        #: handed out. A deque, so the two threads need no lock between them.
        self._arrived: deque[list[int]] = deque()
        self._on_arrival = on_arrival
        if on_arrival is not None:
            handle.set_callback(self._receive)

    def _receive(self, message: tuple[list[int], float], _data: object = None) -> None:
        """Take in one message. Runs on rtmidi's thread."""
        self._arrived.append(message[0])
        if self._on_arrival is not None:
            self._on_arrival()

    def poll(self) -> list[NoteEvent | ControlChange | PitchBend]:
        """Return every event buffered since the last call, in order.

        Notes and controllers come back interleaved rather than in separate
        lists, because the order matters: a pedal press arriving between two
        key releases has to be applied between them.
        """
        if self._handle is None:
            return []
        events: list[NoteEvent | ControlChange | PitchBend] = []
        if self._on_arrival is not None:
            while self._arrived:
                event = _parse_message(self._arrived.popleft())
                if event is not None:
                    events.append(event)
            return events
        while (received := self._handle.get_message()) is not None:
            data, _delta_time = received
            event = _parse_message(data)
            if event is not None:
                events.append(event)
        return events

    def close(self) -> None:
        """Release the port. Safe to call more than once."""
        if self._handle is None:
            return
        handle, self._handle = self._handle, None
        if self._on_arrival is not None:
            # No callback starts after this, but one may already be on its
            # way and waiting for the GIL. Sleeping lets go of it; closing
            # without the pause is the deadlock the module docstring tells.
            self._on_arrival = None
            handle.cancel_callback()
            time.sleep(CALLBACK_SETTLE_SECONDS)
        handle.close_port()
        handle.delete()

    @property
    def closed(self) -> bool:
        """Whether the port has been released."""
        return self._handle is None


def backend_available() -> bool:
    """Return whether a MIDI backend can be used."""
    return rtmidi is not None


def backend_name() -> str:
    """Return the active backend's name, or why there isn't one."""
    if rtmidi is None:
        return "unavailable (python-rtmidi is not installed)"
    handle = rtmidi.MidiIn()
    try:
        return f"rtmidi/{rtmidi.get_api_name(handle.get_current_api())}"
    finally:
        handle.delete()


def list_inputs() -> list[MidiDevice]:
    """Return every MIDI input port currently visible to the system."""
    return [MidiDevice(name, INPUT) for name in _port_names(_new_input)]


def list_outputs() -> list[MidiDevice]:
    """Return every MIDI output port currently visible to the system."""
    return [MidiDevice(name, OUTPUT) for name in _port_names(_new_output)]


def list_devices() -> list[MidiDevice]:
    """Return every input port followed by every output port."""
    return list_inputs() + list_outputs()


def open_input(
    name: str, on_arrival: Callable[[], None] | None = None
) -> MidiInputPort:
    """Open the named input port.

    `on_arrival` is called, on rtmidi's thread, each time the device sends
    something; see `MidiInputPort`. Left out, the port is one to be polled.
    """
    handle = _new_input()
    try:
        ports = handle.get_ports()
        if name not in ports:
            raise OSError(f"unknown port {name!r}")
        # Drop clock, active sensing and sysex; notes and controllers remain.
        handle.ignore_types(sysex=True, timing=True, active_sense=True)
        handle.open_port(ports.index(name))
    except BaseException:
        handle.delete()
        raise
    return MidiInputPort(handle, name, on_arrival)


def note_name(note: int) -> str:
    """Return a note number as a name with its octave, e.g. 60 -> "C4"."""
    return f"{NOTE_NAMES[note % 12]}{note // 12 - 1}"


def transpose(note: int, octaves: int) -> int:
    """Return a note moved by whole octaves, kept inside the MIDI range.

    The one place the octave shift is worked out, so what the keyboard says
    it is playing and what the sampler plays can never disagree. Keys pushed
    off either end land on the last note that exists; `transposes` says when
    that has happened, for callers that would rather say nothing.
    """
    shifted = note + octaves * SEMITONES_PER_OCTAVE
    return max(LOWEST_MIDI_NOTE, min(HIGHEST_MIDI_NOTE, shifted))


def transposes(note: int, octaves: int) -> bool:
    """Return whether a shift leaves a note somewhere a MIDI note exists."""
    shifted = note + octaves * SEMITONES_PER_OCTAVE
    return LOWEST_MIDI_NOTE <= shifted <= HIGHEST_MIDI_NOTE


def is_black_key(note: int) -> bool:
    """Return whether a note number lands on a black key."""
    return note % 12 not in WHITE_KEY_OFFSETS


def detect_keyboard_range(device_name: str) -> tuple[int, int] | None:
    """Guess a device's key range from a size in its name, e.g. "Launchkey 61".

    Returns the first and last note, or None if the name says nothing useful.
    """
    match = _KEY_COUNT_PATTERN.search(device_name)
    if match is None:
        return None
    return KEYBOARD_RANGES[int(match.group(1))]


def _new_input() -> "rtmidi.MidiIn":
    if rtmidi is None:
        raise MidiUnavailableError("python-rtmidi is not installed")
    return rtmidi.MidiIn()


def _new_output() -> "rtmidi.MidiOut":
    if rtmidi is None:
        raise MidiUnavailableError("python-rtmidi is not installed")
    return rtmidi.MidiOut()


def _port_names(factory: Callable[[], object]) -> list[str]:
    """List a backend's port names, dropping duplicates, then release it."""
    if rtmidi is None:
        return []
    handle = factory()
    try:
        seen = set()
        ordered = []
        for name in handle.get_ports():
            if name not in seen:
                seen.add(name)
                ordered.append(name)
        return ordered
    finally:
        handle.delete()


def _parse_message(data: list[int]) -> NoteEvent | ControlChange | PitchBend | None:
    """Turn raw MIDI bytes into an event, or None if we do not use it."""
    if len(data) < 3:
        return None
    status = data[0] & STATUS_MASK
    if status == CONTROL_CHANGE:
        return ControlChange(controller=data[1], value=data[2])
    if status == PITCH_BEND:
        # Little end first: the low seven bits, then the high seven.
        return PitchBend(value=(data[2] << 7) | data[1])
    if status not in (NOTE_ON, NOTE_OFF):
        return None
    note, velocity = data[1], data[2]
    # A note_on with zero velocity is how most keyboards release a key.
    is_on = status == NOTE_ON and velocity > 0
    return NoteEvent(note=note, velocity=velocity, is_on=is_on)
