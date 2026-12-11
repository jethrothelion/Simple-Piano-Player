"""A stereo echo that bounces between the channels.

Each channel has a delay line of its own, and each line is fed the *other*
one's output on the way round, so a repeat crosses over every lap. What goes
in is the mono sum, and only into the left line: feeding both would keep the
two lines identical for anything played up the middle, and identical lines
cannot bounce. So the first repeat comes back left, the next right, the next
left again, walking across the stereo image as it dies away -- while the dry
signal keeps whatever stereo it arrived with.

Feedback is what makes an echo repeat, and feedback is recursive, but the
recursion here is a third of a second long while a block is a hundredth. So,
exactly as with the reverb's combs, a whole block can be read out of the
line, mixed, and written back in one go: the only rule is that no run may
be longer than the line it is reading, or it would read a sample it had just
overwritten. Runs stop where the line wraps, which keeps that rule and makes
each one a plain slice.
"""

from dataclasses import dataclass

import numpy as np

__all__ = ["Delay", "DelayConfig"]

CHANNELS = 2
REFERENCE_RATE = 44100

#: The echo at mix 1.0, relative to the dry signal. Below unity: a repeat as
#: loud as the note it came from stops sounding like a room and starts
#: sounding like a second player.
WET_GAIN = 0.7

#: Past 1 the repeats come back louder than the playing did. Reachable
#: on purpose, however little sense it makes.
MAX_MIX = 2.0

#: Feedback is held below this however the config is set, so the line always
#: decays. At 1 it would repeat for ever and climb into the limiter.
MAX_FEEDBACK = 0.9


@dataclass(frozen=True)
class DelayConfig:
    """How the echo repeats. `mix` is the only control the UI exposes."""

    #: How long each repeat takes, in seconds.
    time: float = 0.36
    #: How much of each repeat comes back round. 0 is a single echo.
    feedback: float = 0.38
    #: How much echo to add on top of the dry signal. 0 is bypassed.
    mix: float = 0.0


class Delay:
    """Stereo echo applied in place to a (frames, 2) buffer."""

    def __init__(
        self, sample_rate: int = REFERENCE_RATE, config: DelayConfig | None = None
    ) -> None:
        config = config or DelayConfig()
        self.config = config
        self._mix = _clamp(config.mix)
        self._feedback = min(MAX_FEEDBACK, max(0.0, config.feedback))

        size = max(1, round(config.time * sample_rate))
        self._lines = [np.zeros(size, dtype=np.float32) for _ in range(CHANNELS)]
        self._index = 0

    @property
    def mix(self) -> float:
        """How much echo to add, 0 to `MAX_MIX`. Safe to set from another thread."""
        return self._mix

    @mix.setter
    def mix(self, value: float) -> None:
        self._mix = _clamp(value)

    def process(self, buffer: np.ndarray) -> np.ndarray:
        """Add the echo to a (frames, 2) buffer, in place.

        The lines are kept running even at mix 0 -- adding an echo scaled by
        zero changes nothing, so the bypass is still exact, but turning the
        knob up starts from what was just played and turning it down lets
        the repeats already in flight die away instead of cutting them off.
        """
        # Added to the dry signal, like the reverb: an echo behind the
        # playing, not instead of it.
        wet = WET_GAIN * self._mix  # read once: the UI thread may change it
        size = len(self._lines[0])
        total = len(buffer)
        start = 0
        while start < total:
            count = min(total - start, size - self._index)
            chunk = buffer[start : start + count]
            left = self._lines[0][self._index : self._index + count]
            right = self._lines[1][self._index : self._index + count]

            # Both lines are read before either is written, so the cross-feed
            # sees the previous lap rather than this one.
            into_left = chunk.mean(axis=1) + right * self._feedback
            into_right = left * self._feedback
            if wet > 0.0:
                chunk[:, 0] += left * wet
                chunk[:, 1] += right * wet
            left[:] = into_left
            right[:] = into_right

            self._index = (self._index + count) % size
            start += count
        return buffer

    def tail_peak(self) -> float:
        """Return the loudest sample still going round, 0 once it has died."""
        return float(max(max(line.max(), -line.min()) for line in self._lines))

    def reset(self) -> None:
        """Empty the lines, so a restarted engine does not replay old echoes."""
        for line in self._lines:
            line.fill(0.0)
        self._index = 0


def _clamp(value: float) -> float:
    return float(min(MAX_MIX, max(0.0, value)))
