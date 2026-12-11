"""The metronome's click, counted out in samples.

A click fired from a timer in the window would land wherever the event
loop happened to get to it -- several milliseconds either way, which is
worse than no metronome. So the beat is kept here, on the audio thread,
as a phase that advances with every frame rendered: a click starts on the
exact frame a beat falls on, however the blocks are cut.

The window reads `position` to draw its pendulum, so what swings on screen
is the same count that is being heard.
"""

import math

import numpy as np

__all__ = ["Metronome"]

CHANNELS = 2

CLICK_SECONDS = 0.04
CLICK_HZ = 1000.0
#: How fast the click dies away: it is down to a thousandth by its end.
CLICK_DECAY = math.log(1000.0) / CLICK_SECONDS
#: The click at full volume, against a full scale of 1.
CLICK_PEAK = 0.5

SECONDS_PER_MINUTE = 60.0

#: A beat this small a fraction of a frame away is on the frame: the phase
#: is a sum of floats, and must not push a click a frame late by its error.
ROUNDING_SLACK = 1e-6


class Metronome:
    """A click on every beat at a tempo, mixed into whatever is rendered.

    Started, stopped and retuned from the window's thread; rendered from
    the audio thread. What passes between them is a handful of plain
    numbers, each read once per block.
    """

    def __init__(self, sample_rate: int, bpm: float = 120.0) -> None:
        self.sample_rate = int(sample_rate)
        self._bpm = float(bpm)
        self._volume = 1.0
        self._running = False
        #: Set by `start`: the next block begins again from a beat.
        self._restart = False
        #: Beats since the click was started. Only the audio thread adds
        #: to it.
        self._phase = 0.0
        #: The beat the next click is for. Kept rather than worked out from
        #: the phase, so a beat that lands exactly on the edge of a block
        #: is neither skipped nor played twice.
        self._next_beat = 0
        self._click = _click_sound(self.sample_rate)
        #: How much of the click now sounding has been played.
        self._cursor = len(self._click)

    # -- from the window ---------------------------------------------------

    @property
    def running(self) -> bool:
        """Whether the click is sounding."""
        return self._running

    @property
    def bpm(self) -> float:
        """Beats a minute."""
        return self._bpm

    @bpm.setter
    def bpm(self, value: float) -> None:
        self._bpm = max(1.0, float(value))

    @property
    def volume(self) -> float:
        """How loud the click is, 0 silent to 1 full."""
        return self._volume

    @volume.setter
    def volume(self, value: float) -> None:
        self._volume = float(min(1.0, max(0.0, float(value))))

    @property
    def position(self) -> float:
        """Beats since the click was started: whole numbers are the clicks."""
        return self._phase

    def start(self) -> None:
        """Begin clicking, the first one at once."""
        self._phase = 0.0
        self._restart = True
        self._running = True

    def stop(self) -> None:
        """Stop clicking. A click already sounding is cut with it."""
        self._running = False

    # -- from the audio thread ---------------------------------------------

    def render_into(self, buffer: np.ndarray) -> None:
        """Mix this block's clicks into a (frames, 2) buffer."""
        if not self._running:
            self._cursor = len(self._click)
            return
        frames = len(buffer)
        click = self._click
        volume = self._volume  # read once: the window may change either
        per_frame = self._bpm / SECONDS_PER_MINUTE / self.sample_rate

        if self._restart:
            self._restart = False
            self._phase = 0.0
            self._cursor = len(click)
            self._next_beat = 0
        else:
            # The tail of a click that began in an earlier block.
            count = min(frames, len(click) - self._cursor)
            if count > 0:
                buffer[:count] += click[self._cursor : self._cursor + count] * volume
                self._cursor += count

        phase = self._phase
        while True:
            frames_away = (self._next_beat - phase) / per_frame
            offset = max(0, math.ceil(frames_away - ROUNDING_SLACK))
            if offset >= frames:
                break
            count = min(frames - offset, len(click))
            buffer[offset : offset + count] += click[:count] * volume
            self._cursor = count
            self._next_beat += 1
        self._phase = phase + frames * per_frame


def _click_sound(sample_rate: int) -> np.ndarray:
    """Make the click: a short tone that dies away, the same in both ears."""
    count = max(1, round(CLICK_SECONDS * sample_rate))
    time = np.arange(count, dtype=np.float64) / sample_rate
    wave = np.sin(2.0 * math.pi * CLICK_HZ * time) * np.exp(-CLICK_DECAY * time)
    return np.repeat((wave * CLICK_PEAK).astype(np.float32)[:, None], CHANNELS, axis=1)
