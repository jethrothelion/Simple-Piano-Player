"""A saturator: the warmth of pushing something slightly too hard.

Every real amplifier stops responding linearly before it runs out of room,
and the curve it bends along turns a plain tone into a tone with harmonics
above it. `tanh` is that curve. Driving the signal into it harder and then
scaling back down is the whole effect: quiet passages come up, loud ones
round over, and both pick up the harmonics that make the difference audible
as thickness rather than as level.

The scaling back down is measured at `PIVOT_LEVEL` rather than at full
scale, so a signal already sitting around the level this instrument actually
plays at comes out at the level it went in. The knob then changes the
character without changing how loud the piano is, which is the point of
having a separate volume knob.
"""

from dataclasses import dataclass

import numpy as np

__all__ = ["Saturator", "SaturatorConfig"]

#: The level the curve is normalised around: roughly where a loud chord out
#: of this instrument spends its time, so that is what stays put.
PIVOT_LEVEL = 0.2

#: How hard the signal is driven into the curve at full. 1 is a straight
#: line; past about ten the effect stops being warmth and starts being fuzz.
MAX_DRIVE = 8.0


@dataclass(frozen=True)
class SaturatorConfig:
    """How hard the curve is driven. `amount` is what the UI exposes."""

    #: 0 leaves the signal alone, 1 drives it as hard as MAX_DRIVE allows.
    amount: float = 0.0


class Saturator:
    """Bends a (frames, 2) buffer along a tanh curve, in place."""

    def __init__(self, config: SaturatorConfig | None = None) -> None:
        config = config or SaturatorConfig()
        self.config = config
        self._amount = _clamp(config.amount)

    @property
    def amount(self) -> float:
        """How hard to drive, 0 to 1. Safe to set from another thread."""
        return self._amount

    @amount.setter
    def amount(self, value: float) -> None:
        self._amount = _clamp(value)

    def process(self, buffer: np.ndarray) -> np.ndarray:
        """Saturate a (frames, 2) buffer, in place. 0 is an exact bypass."""
        amount = self._amount  # read once: the UI thread may change it
        if amount <= 0.0:
            return buffer

        drive = 1.0 + amount * (MAX_DRIVE - 1.0)
        # Normalised so that a sample at the pivot comes out at the pivot.
        makeup = PIVOT_LEVEL / np.tanh(drive * PIVOT_LEVEL)
        np.tanh(buffer * drive, out=buffer)
        buffer *= makeup
        return buffer


def _clamp(value: float) -> float:
    return float(min(1.0, max(0.0, value)))
