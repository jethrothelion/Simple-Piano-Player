"""A Schroeder reverb, in the Freeverb arrangement.

Eight parallel comb filters build up echo density, four series allpass
filters smear what comes out, and the two channels use slightly different
delay lengths so the result is wide rather than centred.

Two departures from the original Freeverb, both to keep this vectorised
rather than looping over samples in Python:

* The damping filter inside each comb is a one-zero FIR rather than a
  one-pole IIR. High frequencies still decay faster, which is the point of
  damping, but the block can be computed in one go.
* Each filter takes a block in runs that stop where its delay line wraps.
  A run is then a plain slice of the line, never longer than the line, so
  no filter ever has to read a sample it is writing in the same run.
"""

from dataclasses import dataclass

import numpy as np

__all__ = ["Reverb", "ReverbConfig"]

#: Freeverb's tuning, in frames at 44.1 kHz. Mutually prime on purpose:
#: shared factors would line the echoes up and make the tail sound metallic.
COMB_DELAYS = (1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617)
ALLPASS_DELAYS = (556, 441, 341, 225)

#: How far the right channel's delays are offset from the left.
STEREO_SPREAD = 23

REFERENCE_RATE = 44100

#: Feedback = room_size * this + offset. Never reaches 1, so the tail decays.
ROOM_SCALE = 0.28
ROOM_OFFSET = 0.7

ALLPASS_FEEDBACK = 0.5

#: The knob may be pushed past 1, where the wet signal is louder than
#: the piano and the room swallows it. Deliberately reachable.
MAX_MIX = 2.0

#: Trims the input into the comb bank, which sums eight nearly-resonant paths.
INPUT_GAIN = 0.015

#: Brings the wet signal to roughly the dry level at mix 1.0, measured
#: empirically against pink-ish noise.
WET_GAIN = 4.2

CHANNELS = 2


@dataclass(frozen=True)
class ReverbConfig:
    """How the room sounds. `mix` is the only control the UI exposes."""

    #: 0 is a small bright room, 1 a long hall.
    room_size: float = 0.72
    #: How quickly high frequencies die away. 0 is bright, 1 is dull.
    damping: float = 0.45
    #: How much reverb to add on top of the dry signal. 0 is bypassed, 1
    #: adds a wet signal of roughly the dry signal's own level.
    mix: float = 0.25


class _Comb:
    """A damped feedback comb filter."""

    def __init__(self, size: int, feedback: float, damping: float) -> None:
        self.buffer = np.zeros(size, dtype=np.float32)
        self.index = 0
        self.feedback = float(feedback)
        self.damping = float(damping)
        self._last = np.float32(0.0)

    def process(self, block: np.ndarray) -> np.ndarray:
        """Return this comb's output for a block, and store the feedback."""
        buffer = self.buffer
        size = len(buffer)
        total = len(block)
        delayed = np.empty(total, dtype=np.float32)
        previous = np.empty(min(total, size), dtype=np.float32)
        index = self.index
        start = 0
        while start < total:
            count = min(total - start, size - index)
            line = buffer[index : index + count]
            out = delayed[start : start + count]
            out[:] = line

            # One-zero lowpass across the delayed signal, carrying the last
            # sample of the previous run so the filter stays continuous.
            before = previous[:count]
            before[0] = self._last
            before[1:] = out[:-1]
            self._last = out[-1]
            damped = (1.0 - self.damping) * out + self.damping * before

            damped *= self.feedback
            damped += block[start : start + count]
            line[:] = damped
            index = (index + count) % size
            start += count
        self.index = index
        return delayed

    def reset(self) -> None:
        self.buffer.fill(0.0)
        self._last = np.float32(0.0)


class _Allpass:
    """Freeverb's allpass: diffuses without colouring the magnitude much."""

    def __init__(self, size: int, feedback: float = ALLPASS_FEEDBACK) -> None:
        self.buffer = np.zeros(size, dtype=np.float32)
        self.index = 0
        self.feedback = float(feedback)

    def process(self, block: np.ndarray) -> np.ndarray:
        """Return this allpass's output for a block."""
        buffer = self.buffer
        size = len(buffer)
        total = len(block)
        output = np.empty(total, dtype=np.float32)
        index = self.index
        start = 0
        while start < total:
            count = min(total - start, size - index)
            line = buffer[index : index + count]
            fed = block[start : start + count]
            out = output[start : start + count]
            np.subtract(line, fed, out=out)
            line *= self.feedback
            line += fed
            index = (index + count) % size
            start += count
        self.index = index
        return output

    def reset(self) -> None:
        self.buffer.fill(0.0)


class Reverb:
    """Stereo reverb applied in place to a (frames, 2) buffer."""

    def __init__(
        self, sample_rate: int = REFERENCE_RATE, config: ReverbConfig | None = None
    ) -> None:
        config = config or ReverbConfig()
        self.config = config
        self._mix = _clamp(config.mix)

        scale = sample_rate / REFERENCE_RATE
        feedback = config.room_size * ROOM_SCALE + ROOM_OFFSET

        self._combs: list[list[_Comb]] = []
        self._allpasses: list[list[_Allpass]] = []
        for channel in range(CHANNELS):
            offset = STEREO_SPREAD * channel
            self._combs.append(
                [
                    _Comb(_scaled(delay + offset, scale), feedback, config.damping)
                    for delay in COMB_DELAYS
                ]
            )
            self._allpasses.append(
                [_Allpass(_scaled(delay + offset, scale)) for delay in ALLPASS_DELAYS]
            )

    @property
    def mix(self) -> float:
        """How much reverb to add, 0 to `MAX_MIX`. Safe to set from another thread."""
        return self._mix

    @mix.setter
    def mix(self, value: float) -> None:
        self._mix = _clamp(value)

    def process(self, buffer: np.ndarray) -> np.ndarray:
        """Add reverb to a (frames, 2) buffer, in place."""
        mix = self._mix  # read once: the UI thread may change it mid-block
        if mix <= 0.0 or len(buffer) == 0:
            return buffer

        # Both channels are fed the same mono sum, exactly as Freeverb does;
        # the stereo image comes from their differing delay lengths.
        source = buffer.mean(axis=1) * INPUT_GAIN

        for channel in range(CHANNELS):
            wet = np.zeros(len(buffer), dtype=np.float32)
            for comb in self._combs[channel]:
                wet += comb.process(source)
            for allpass in self._allpasses[channel]:
                wet = allpass.process(wet)
            # Added to the dry signal rather than crossfaded with it: turning
            # the slider up should not make the piano itself quieter.
            buffer[:, channel] += wet * WET_GAIN * mix
        return buffer

    def tail_peak(self) -> float:
        """Return the loudest sample still going round, 0 once it has died.

        A bypassed reverb is not fed and so never decays; whatever it holds
        cannot be heard, and it counts as silent.
        """
        if self._mix <= 0.0:
            return 0.0
        return max(
            _peak(unit.buffer)
            for group in (*self._combs, *self._allpasses)
            for unit in group
        )

    def reset(self) -> None:
        """Clear the tail, so a stopped engine does not resume mid-decay."""
        for group in (*self._combs, *self._allpasses):
            for unit in group:
                unit.reset()


def _peak(line: np.ndarray) -> float:
    """Return the largest magnitude in a delay line, without copying it."""
    return float(max(line.max(), -line.min()))


def _scaled(delay: int, scale: float) -> int:
    return max(1, round(delay * scale))


def _clamp(value: float) -> float:
    return float(min(MAX_MIX, max(0.0, value)))
