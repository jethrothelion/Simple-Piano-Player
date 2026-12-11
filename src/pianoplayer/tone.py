"""A tilt tone control: one knob from mellow to bright.

The signal is split into a low and a high band around a fixed pivot, and the
two are recombined with opposite gains. Turning the knob down leans on the
low band and trims the highs; turning it up does the reverse. At the centre
both gains are exactly 1, so the bands sum back to the input untouched.

The split is a linear-phase FIR, not the one-pole IIR a tone stack would
normally use, for the same reason the reverb's damping is: a recursive filter
has to be run one sample at a time in Python, while a convolution is a single
numpy call. The cost is a fixed `delay` of half the kernel -- under a
millisecond, and constant whatever the knob is doing, so moving the knob can
never jump the signal in time.
"""

import numpy as np

__all__ = ["ToneFilter"]

CHANNELS = 2

#: Frequencies below this are the "low" band, above it the "high" band.
PIVOT_HZ = 800.0

#: Gain applied to each band at full tilt. The bands move in opposite
#: directions, so the extremes are 24 dB apart.
MAX_TILT_DB = 12.0

#: Kernel length, odd so the delay is a whole number of samples. Short on
#: purpose: 63 taps spread the crossover over several octaves, which gives a
#: tone control that leans the whole spectrum rather than a shelf that steps
#: at the pivot. At full tilt the result runs from about -12 dB below 100 Hz,
#: through flat near 600 Hz, to +12 dB from 1.6 kHz up. It also costs well
#: under 1% of a core, and keeps the delay under a millisecond.
TAPS = 63


class ToneFilter:
    """Tilts a (frames, 2) buffer between its low and high bands, in place.

    `tilt` runs from -1 (as mellow as it goes) through 0 (unchanged) to +1
    (as bright as it goes), and is safe to set from another thread.
    """

    def __init__(
        self,
        sample_rate: int = 44100,
        pivot_hz: float = PIVOT_HZ,
        taps: int = TAPS,
        max_tilt_db: float = MAX_TILT_DB,
    ) -> None:
        self._kernel = _lowpass_kernel(pivot_hz / sample_rate, taps)
        self._max_tilt_db = float(max_tilt_db)
        self._tilt = 0.0
        #: Half the kernel: how far the output lags the input, in frames.
        self.delay = (taps - 1) // 2
        self._history = np.zeros((taps - 1, CHANNELS), dtype=np.float32)

    @property
    def tilt(self) -> float:
        """Where the knob sits, -1 to 1. Safe to set from another thread."""
        return self._tilt

    @tilt.setter
    def tilt(self, value: float) -> None:
        self._tilt = float(min(1.0, max(-1.0, value)))

    def process(self, buffer: np.ndarray) -> np.ndarray:
        """Apply the tilt to a (frames, 2) buffer, in place."""
        tilt = self._tilt  # read once: the UI thread may change it mid-block
        frames = len(buffer)
        if frames == 0:
            return buffer

        # The kernel needs the tail of the previous block to start from, so
        # the output is continuous across block boundaries -- and identical
        # however the blocks are cut up.
        padded = np.concatenate((self._history, buffer))
        self._history = padded[len(padded) - len(self._history) :].copy()

        if tilt == 0.0:
            # Flat: both gains are 1 and the bands sum back to the input,
            # so the split need not be made. Still delayed like any other
            # setting, so the knob crossing the centre cannot jump in time.
            buffer[:] = padded[self.delay : self.delay + frames]
            return buffer

        low_gain = _db_to_gain(-tilt * self._max_tilt_db)
        high_gain = _db_to_gain(tilt * self._max_tilt_db)
        for channel in range(CHANNELS):
            # `valid` drops the partial overlaps, leaving exactly one output
            # per new frame, each centred half a kernel back.
            low = np.convolve(padded[:, channel], self._kernel, mode="valid")
            delayed = padded[self.delay : self.delay + frames, channel]
            buffer[:, channel] = low * low_gain + (delayed - low) * high_gain
        return buffer

    def tail_peak(self) -> float:
        """Return the loudest sample still to come out, 0 once it has emptied."""
        return float(max(self._history.max(), -self._history.min()))

    def reset(self) -> None:
        """Forget the previous block, so a restarted engine starts clean."""
        self._history.fill(0.0)


def _lowpass_kernel(cutoff: float, count: int) -> np.ndarray:
    """Return `count` windowed-sinc lowpass taps for a cutoff in cycles/frame.

    Normalised to unit sum, so a constant input passes through at exactly its
    own level and the two bands add back up to the input.
    """
    offsets = np.arange(count) - (count - 1) / 2
    kernel = np.sinc(2.0 * cutoff * offsets) * np.hanning(count)
    kernel /= kernel.sum()
    return kernel.astype(np.float32)


def _db_to_gain(db: float) -> float:
    """Convert decibels to a linear gain."""
    return float(10.0 ** (db / 20.0))
