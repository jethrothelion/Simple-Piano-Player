"""A stereo chorus: a short delay whose length keeps wandering.

Reading a copy of the signal back a few milliseconds late, from a distance
that drifts up and down, detunes that copy slightly -- the delay is getting
longer or shorter, so the copy plays back slower or faster. Adding it to the
dry signal gives the small pitch and timing disagreements of two instruments
playing the same part.

The two channels run their drift a quarter cycle apart, so the ear hears the
disagreement as width rather than as one wobble in the middle.

Like the reverb this is written to be computed a block at a time: a delay
line is read by indexing, which numpy does in one call, so nothing here has
to loop over samples in Python. Blocks are cut into chunks short enough that
the line still holds the oldest sample a chunk can ask for, however long the
caller's blocks are.
"""

import math
from dataclasses import dataclass

import numpy as np

__all__ = ["Chorus", "ChorusConfig"]

CHANNELS = 2
REFERENCE_RATE = 44100

#: The wet signal at mix 1.0, relative to the dry. Held below unity: the two
#: are meant to sound like one detuned instrument, not like a flanger.
WET_GAIN = 0.8

#: Past 1 the detuned copy is louder than what it is a copy of, which
#: stops being a chorus and starts being a fight. Reachable on purpose.
MAX_MIX = 2.0

#: Longest block the delay line is sized for. Longer ones are cut up.
MAX_CHUNK = 8192


@dataclass(frozen=True)
class ChorusConfig:
    """How the chorus drifts. `mix` is the only control the UI exposes."""

    #: Delay at the middle of the drift, in seconds. Long enough not to comb
    #: the dry signal into a flange, short enough not to hear as an echo.
    delay: float = 0.018
    #: How far the delay wanders either side of that, in seconds.
    depth: float = 0.006
    #: How long the wander takes, in cycles per second.
    rate: float = 0.45
    #: How much of the wandering copy to add. 0 is bypassed.
    mix: float = 0.0


class Chorus:
    """Stereo chorus applied in place to a (frames, 2) buffer."""

    def __init__(
        self, sample_rate: int = REFERENCE_RATE, config: ChorusConfig | None = None
    ) -> None:
        config = config or ChorusConfig()
        self.config = config
        self._mix = _clamp(config.mix)

        self._centre = config.delay * sample_rate
        self._depth = config.depth * sample_rate
        self._phase_step = 2.0 * math.pi * config.rate / sample_rate
        self._phase = 0.0

        # Room for the longest reach back, plus the longest block that can be
        # written over it before it is read.
        self._chunk = MAX_CHUNK
        self._size = int(self._centre + self._depth) + 2 + self._chunk
        self._buffer = np.zeros((self._size, CHANNELS), dtype=np.float32)
        self._write = 0

    @property
    def mix(self) -> float:
        """How much chorus to add, 0 to `MAX_MIX`. Safe to set from another thread."""
        return self._mix

    @mix.setter
    def mix(self, value: float) -> None:
        self._mix = _clamp(value)

    def process(self, buffer: np.ndarray) -> np.ndarray:
        """Add chorus to a (frames, 2) buffer, in place."""
        for start in range(0, len(buffer), self._chunk):
            self._process_chunk(buffer[start : start + self._chunk])
        return buffer

    def _process_chunk(self, chunk: np.ndarray) -> None:
        mix = self._mix  # read once: the UI thread may change it mid-block
        count = len(chunk)

        # The line is fed even while bypassed, so that turning the knob up
        # starts from what was just played rather than from stale audio. A
        # chunk is never longer than the line, so it wraps at most once.
        start = self._write
        head = min(count, self._size - start)
        self._buffer[start : start + head] = chunk[:head]
        self._buffer[: count - head] = chunk[head:]
        self._write = (start + count) % self._size

        phase_start = self._phase
        self._phase = math.fmod(self._phase + count * self._phase_step, 2.0 * math.pi)
        if mix <= 0.0:
            return

        offsets = np.arange(count)
        written = (start + offsets) % self._size
        phase = phase_start + offsets * self._phase_step
        for channel in range(CHANNELS):
            # A quarter cycle apart, so the two sides drift out of step.
            drift = np.sin(phase + channel * math.pi / 2)
            # Every read is at least `centre - depth` frames back, so it can
            # only ever land on a sample written before the one being made.
            positions = written - (self._centre + self._depth * drift)
            below = np.floor(positions).astype(np.int64)
            fraction = (positions - below).astype(np.float32)
            earlier = self._buffer[below % self._size, channel]
            later = self._buffer[(below + 1) % self._size, channel]
            wet = earlier * (1.0 - fraction) + later * fraction
            # Added to the dry signal, like the reverb: turning the knob up
            # thickens the sound instead of replacing it.
            chunk[:, channel] += wet * (WET_GAIN * mix)

    def tail_peak(self) -> float:
        """Return the loudest sample still in the line, 0 once it has emptied."""
        return float(max(self._buffer.max(), -self._buffer.min()))

    def reset(self) -> None:
        """Clear the line, so a restarted engine does not replay what was in it."""
        self._buffer.fill(0.0)
        self._phase = 0.0


def _clamp(value: float) -> float:
    return float(min(MAX_MIX, max(0.0, value)))
