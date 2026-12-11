"""The sampler: turns note presses into audio.

Layered deliberately so each piece can be tested on its own:

* `SampleLibrary` decodes and caches audio files.
* `Voice` renders one sounding note, and knows nothing about MIDI or devices.
* `Sampler` picks regions, owns the voices, and mixes them into a buffer,
  through saturation, volume, tone, chorus, delay and reverb.
* `SoundEngine` is the only part that touches an audio device.

Threading rule: everything expensive -- choosing regions, decoding samples,
building voices -- happens on the thread that calls `note_on`. The audio
callback only mixes voices that are already prepared, handed over through a
deque. It never allocates a sample, takes a lock, or touches the filesystem.

Implemented from the SFZ:

* which regions sound: `key` and the key ranges, velocity layers,
  `locc`/`hicc` gating, round robin (`seq_length`/`seq_position`), random
  takes (`lorand`/`hirand`), keyswitches (`sw_last`, `sw_default`), and
  crossfades between layers (`xfin_*`/`xfout_*`);
* pitch: `pitch_keycenter`, `pitch_keytrack`, `transpose`, `tune`;
* level: `volume` and its group, master and global forms, `amplitude`,
  `amp_veltrack`, `amp_velcurve_N`, `amp_keytrack`, `pan`;
* the sample: `offset`, `end`, and loops -- `loop_mode` with `loop_start`/
  `loop_end`, or the loop a WAV file carries itself -- including `one_shot`
  for drums, which play out whatever the key does;
* the envelope: `ampeg_attack`, `ampeg_hold`, `ampeg_decay`,
  `ampeg_sustain`, and `ampeg_release` with its CC modulation and curves,
  `ampeg_release_shape` and `ampeg_dynamic`;
* `group`/`off_by` with `off_mode`/`off_time`, and `sustain_cc`.

Controllers that shape a note are read once, as it starts. Not yet: filters,
LFOs, pitch and filter envelopes, controllers on volume and pan, generated
samples (`sample=*sine`), and regions set off by anything but a key going
down (`trigger=release`, `on_locc`), which are left silent rather than
sounded on the press.
"""

import math
import random
import struct
import sys
import threading
import traceback
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import soundfile as sf

from pianoplayer import midi, sfz
from pianoplayer.chorus import Chorus, ChorusConfig
from pianoplayer.delay import Delay, DelayConfig
from pianoplayer.metronome import Metronome
from pianoplayer.reverb import Reverb, ReverbConfig
from pianoplayer.saturation import Saturator, SaturatorConfig
from pianoplayer.tone import ToneFilter

__all__ = [
    "EngineConfig",
    "ReleaseSpec",
    "SampleLibrary",
    "Sampler",
    "SoundEngine",
    "SoundUnavailableError",
    "Voice",
    "soft_limit",
]

CHANNELS = 2

#: A sustain pedal counts as down from here up, the usual MIDI convention.
SUSTAIN_THRESHOLD = 64

#: Level above which the output saturates smoothly instead of clipping.
#: Below it the signal is passed through untouched.
SOFT_LIMIT_THRESHOLD = 0.7

#: Releasing voices are not capped by `max_voices`, so a pedalled passage can
#: pile up 15-second tails. Past this multiple of the cap the oldest are faded
#: out quickly rather than left to ring. Sized to the render budget: a voice
#: costs about 40 us a block, and at three times the cap a full block of
#: tails and effects comes in around three quarters of the time available.
RELEASE_VOICE_MULTIPLIER = 3
FAST_RELEASE_SECONDS = 0.05

#: How quickly a voice cut off by another group dies away, in seconds, where
#: the instrument asks for `off_mode=fast` or does not say.
OFF_FAST_SECONDS = 0.006

#: How steeply `ampeg_decay` falls: the level is e to the minus this, a
#: little under -80 dB, by the time the decay is over. It is the curve
#: sforzando-style players draw, on which the first tenth of the decay time
#: does most of the falling.
DECAY_STEEPNESS = 9.0

#: The shortest stretch of a sample worth looping, in frames. Less than
#: this is not a loop, it is a mistake in the file.
MIN_LOOP_FRAMES = 2

#: The largest block the engine will ever be asked to render at once.
MAX_BLOCK_FRAMES = 8192

#: With no voice sounding, how often to ask whether the effects have rung
#: out, in seconds. Once they have, blocks are silence and nothing is run.
IDLE_CHECK_SECONDS = 0.25
#: A tail counts as rung out below this, measured inside the effects. The
#: reverb works some 36 dB down from the signal it is fed, so this sits well
#: under anything that could be heard with every knob at full: -140 dB.
IDLE_TAIL_LEVEL = 1e-7

#: The ways a sample can be held in memory, by bits per value: 32 is float,
#: exactly as decoded; 16 and 8 are integers, a half and a quarter the size.
#: 24 has no type of its own, so it is three bytes packed end to end --
#: three quarters the size, and unpacked a block at a time as it is played.
#: Nothing else is offered because nothing else is smaller: a 12-bit sample
#: still takes a 16-bit slot.
SAMPLE_DTYPES = {32: np.float32, 24: np.uint8, 16: np.int16, 8: np.int8}

#: What one step of a held sample is worth as a float, for each of them.
#: A 24-bit sample is unpacked into the top three bytes of a 32-bit integer,
#: so it comes out 256 times its value and is scaled as one of those.
SAMPLE_SCALES = {32: 1.0, 24: 2.0**-31, 16: 2.0**-15, 8: 2.0**-7}

#: Bytes in a packed 24-bit value, and in the integer it is unpacked into.
PACKED_BYTES = 3
UNPACKED_BYTES = 4

#: Called with (files done, files total) while preloading.
ProgressCallback = Callable[[int, int], None]

MIDI_MAX = 127.0
CENTS_PER_OCTAVE = 1200.0
SEMITONES_PER_OCTAVE = 12.0

#: How far the tuning knob may pull the instrument, in cents either way.
MAX_TUNE_CENTS = 100.0

#: What a pitch wheel pushed all the way means, in semitones. Two is what
#: keyboards ship with and what players expect under their hand.
PITCH_BEND_SEMITONES = 2.0

#: How far the Pitch knob may carry the instrument, in semitones either
#: way: the knob's widest range and a wheel pushed to the end of it.
MAX_PITCH_SEMITONES = 24.0

#: Ceiling on the master volume, as a linear gain. The config's
#: `master_gain_db` leaves 12 dB of headroom, which is what this spends.
MAX_VOLUME = 4.0

#: Longest release floor the knob may ask for, in seconds, on an instrument
#: that exposes no Release control of its own.
MAX_RELEASE_SECONDS = 4.0

#: Longest attack the knob may ask for, in seconds. Past a couple of seconds
#: a note has faded before it has finished arriving.
MAX_ATTACK_SECONDS = 2.0

#: How far notes may be transposed, in octaves either way. The keyboard is
#: seven and a bit octaves wide, so more than this leaves most of it silent.
MAX_OCTAVE_SHIFT = 3


class SoundUnavailableError(RuntimeError):
    """Raised when audio output cannot be started."""


@dataclass(frozen=True)
class EngineConfig:
    """Everything tunable about playback.

    Exposed as one object so a settings screen can build a new config and
    hand it to a fresh engine, rather than reaching into the sampler.
    """

    sample_rate: int = 44100
    block_size: int = 512
    #: Cap on simultaneously sounding voices; the oldest is released past it.
    max_voices: int = 64
    master_gain_db: float = -12.0
    #: Soft presses are raised to this velocity. 1 leaves them untouched.
    min_velocity: int = 1
    #: Starting reverb amount, 0 to 1.
    reverb_mix: float = 0.25
    #: Starting master volume, as a linear gain. 1 is unity.
    volume: float = 1.0
    #: Starting tone tilt: -1 is as mellow as it goes, 0 flat, 1 as bright.
    tone_tilt: float = 0.0
    #: Starting fine tuning, in cents. 100 cents is a semitone.
    tune_cents: float = 0.0
    #: How far the pitch wheel reaches, in semitones either way.
    bend_semitones: float = PITCH_BEND_SEMITONES
    #: Starting chorus amount, 0 to 1.
    chorus_mix: float = 0.0
    #: Starting echo amount, 0 to 1.
    delay_mix: float = 0.0
    #: Starting saturation, 0 to 1.
    saturation: float = 0.0
    #: Floor on how long notes take to arrive, in seconds. 0 leaves the
    #: instrument's own attack alone.
    attack_seconds: float = 0.0
    #: Floor on how long notes ring after release, in seconds. 0 leaves the
    #: instrument's own release alone.
    release_seconds: float = 0.0
    #: Starting transposition, in octaves.
    octave_shift: int = 0
    #: Decode every sample up front. False decodes each on first use instead.
    preload: bool = True
    #: Bits per value the samples are held at, one of `SAMPLE_DTYPES`. Only
    #: what sits in memory: the mix is float whatever this is.
    sample_bits: int = 32
    #: Floors that keep envelopes from clicking, in seconds. Short on
    #: purpose: the real attack and release times come from the instrument.
    min_attack: float = 0.002
    min_release: float = 0.012


def db_to_gain(db: float) -> float:
    """Convert decibels to a linear gain."""
    return float(10.0 ** (db / 20.0))


class SampleLibrary:
    """Decodes audio files to stereo and keeps them in memory.

    Held as float32 unless told to hold them smaller. A library of 24-, 16-
    or 8-bit integers takes three quarters, a half or a quarter of the
    memory; `scale` is what brings a value from it back to the -1 to 1 a
    float sample runs over.

    Float, 16- and 8-bit samples are (frames, 2) arrays. A 24-bit one is
    (frames, 2, 3) bytes, low byte first, for `Voice` to unpack as it plays.
    """

    def __init__(self, bits: int = 32) -> None:
        if bits not in SAMPLE_DTYPES:
            raise ValueError(f"samples can be held at 8, 16, 24 or 32 bits, not {bits}")
        self.bits = bits
        #: What one step of a held sample is worth, as a float.
        self.scale = SAMPLE_SCALES[bits]
        self._cache: dict[Path, np.ndarray] = {}
        self._rates: dict[Path, int] = {}
        self._loops: dict[Path, tuple[int, int]] = {}
        self._lock = threading.Lock()

    def load(self, path: Path) -> tuple[np.ndarray, int]:
        """Return (frames, sample_rate) for a file, decoding it if needed."""
        with self._lock:
            cached = self._cache.get(path)
            if cached is not None:
                return cached, self._rates[path]

        # Read as near the size it will be held at as libsndfile goes, so a
        # big library never has to exist as floats first. It has no 8- or
        # 24-bit read: 8 comes down from 16, rounded rather than cut off,
        # and 24 is the top three bytes of 32.
        read_as = {32: "float32", 24: "int32", 16: "int16", 8: "int16"}[self.bits]
        data, rate = sf.read(path, dtype=read_as, always_2d=True)
        if data.shape[1] == 1:
            data = np.repeat(data, CHANNELS, axis=1)
        elif data.shape[1] > CHANNELS:
            data = data[:, :CHANNELS]
        if self.bits == 8:
            data = ((data.astype(np.int32) + 128) >> 8).clip(-128, 127)
        elif self.bits == 24:
            data = _pack24(data)
        data = np.ascontiguousarray(data, dtype=SAMPLE_DTYPES[self.bits])
        loop = _wav_loop(path)

        with self._lock:
            self._cache[path] = data
            self._rates[path] = rate
            if loop is not None:
                self._loops[path] = loop
        return data, rate

    def loop_points(self, path: Path) -> tuple[int, int] | None:
        """Return the loop a loaded file carries in itself, if it has one.

        `(first frame, last frame)`, both played. Sustaining instruments
        are often shipped with the loop marked in the WAV and nothing about
        it in the SFZ.
        """
        with self._lock:
            return self._loops.get(path)

    def preload(
        self, paths: list[Path], on_progress: ProgressCallback | None = None
    ) -> int:
        """Decode every path up front. Returns how many loaded successfully."""
        loaded = 0
        for index, path in enumerate(paths, start=1):
            try:
                self.load(path)
                loaded += 1
            except (OSError, RuntimeError):
                pass  # a missing sample silences one region, not the instrument
            if on_progress is not None:
                on_progress(index, len(paths))
        return loaded

    @property
    def frames_held(self) -> int:
        """Total frames currently cached, for reporting memory use."""
        with self._lock:
            return sum(len(data) for data in self._cache.values())

    @property
    def bytes_held(self) -> int:
        """How much memory the cached samples take."""
        with self._lock:
            return sum(data.nbytes for data in self._cache.values())

    def __len__(self) -> int:
        with self._lock:
            return len(self._cache)


@dataclass(frozen=True)
class ReleaseSpec:
    """How long a voice's release lasts, for any controller positions.

    Resolved once on the control thread so the audio thread can recompute a
    release time -- when the pedal moves -- with a few multiplies and no
    allocation.
    """

    base: float
    terms: tuple[tuple[int, float, sfz.Curve], ...]
    floor: float
    sample_rate: int

    def listens_to(self, controller: int) -> bool:
        """Return whether a controller has any say in this release time."""
        return any(cc == controller for cc, _depth, _curve in self.terms)

    def seconds(self, cc_values: dict[int, int]) -> float:
        """Return the release time for the given controller positions."""
        total = self.base
        for cc, depth, curve in self.terms:
            total += depth * curve.value(cc_values.get(cc, 0))
        return max(total, self.floor)

    def frames(self, cc_values: dict[int, int]) -> int:
        """Return the release length in frames."""
        return max(1, int(self.seconds(cc_values) * self.sample_rate))


#: A block's worth of "fully on", shared by every voice past its attack so
#: the common case allocates nothing.
_FULL = np.ones(MAX_BLOCK_FRAMES, dtype=np.float32)

#: 0, 1, 2, ... as frame offsets into a block, counted out once.
_RAMP = np.arange(MAX_BLOCK_FRAMES, dtype=np.float64)


class Voice:
    """One sounding note: a sample read at a pitch, under an envelope."""

    def __init__(
        self,
        data: np.ndarray,
        step: float,
        gain: float,
        note: int,
        attack_frames: int,
        release_frames: int,
        start_frame: int = 0,
        release_shape: float = 0.0,
        release_spec: ReleaseSpec | None = None,
        *,
        hold_frames: int = 0,
        decay_frames: int = 0,
        sustain: float = 1.0,
        loop: tuple[int, int] | None = None,
        loop_while_releasing: bool = True,
        one_shot: bool = False,
        pan: float = 0.0,
        group: int = 0,
        off_by: int = 0,
        off_frames: int | None = None,
    ) -> None:
        self.data = data
        #: Whether the sample is packed 24-bit, to be unpacked as it is read.
        self._packed = data.ndim == 3
        #: The step this voice would read at in tune; `step` is it, retuned.
        self.base_step = step
        self.step = step
        self.gain = gain
        self.note = note
        self.attack_frames = max(1, attack_frames)
        self.release_frames = max(1, release_frames)
        self.position = float(start_frame)
        self.envelope = 0.0
        self.releasing = False
        self.finished = False
        self.release_spec = release_spec

        # After the attack: held at full for `hold_frames`, then falling to
        # `sustain` over `decay_frames`. A sustain of 1 is the plain case,
        # with nothing to fall to, and costs nothing.
        self.hold_frames = max(0, hold_frames)
        self.decay_frames = max(0, decay_frames)
        self.sustain = float(min(1.0, max(0.0, sustain)))
        self._fades = self.sustain < 1.0
        self._arrived = False
        self._held = 0  # frames since the attack finished

        #: The frames a loop runs over, the second one past its end, or None.
        #: `loop_sustain` stops looping when the key comes up and plays on
        #: through the rest of the sample; `loop_continuous` never stops.
        if loop is not None:
            # Kept inside the sample whoever worked it out: this is read on
            # the audio thread, the worst place to find out it was not.
            start, end = max(0, loop[0]), min(loop[1], len(data))
            loop = (start, end) if end - start >= MIN_LOOP_FRAMES else None
        self.loop = loop
        self.loop_while_releasing = loop_while_releasing
        #: A drum hit: it plays out, whatever the key that started it does.
        self.one_shot = one_shot
        #: What each channel is scaled by, or None with the voice central.
        self._pan = _pan_gains(pan)
        #: `off_by`: a note in that group cuts this voice off, over
        #: `off_frames` -- or over its own release when that is None.
        self.group = group
        self.off_by = off_by
        self.off_frames = off_frames
        #: Which key press started this voice, as the sampler counts them:
        #: the voices of one press never cut each other off.
        self.born = 0

        # The release runs on a 0-to-1 phase rather than by decrementing the
        # level, so that retiming it part-way through -- when the pedal moves
        # -- changes only how fast the phase advances, never the level.
        self.release_phase = 0.0
        self.release_level = 0.0
        self._shape = float(release_shape)
        self._shape_end = math.exp(self._shape) if self._shape else 0.0
        self._shape_scale = 1.0 / (1.0 - self._shape_end) if self._shape else 1.0

    def retune(self, ratio: float) -> None:
        """Read the sample at `ratio` times its in-tune rate.

        Changing this part-way through a note only changes how fast the
        position advances from here, so the waveform stays continuous and a
        sounding note bends rather than clicks.
        """
        self.step = self.base_step * ratio

    def release(self) -> None:
        """Begin the release phase. Repeat calls are ignored.

        `note_polyphony=1` releases a note when it is retriggered, and the
        key coming up releases it again; without this guard the second call
        would restart a full-length release and the note would never die.
        """
        if self.releasing:
            return
        self.releasing = True
        self.release_level = self.envelope
        self.release_phase = 0.0

    def choke(self) -> None:
        """Cut the voice off because a note in its `off_by` group started."""
        if not self.releasing and self.off_frames is not None:
            # From here its release is the cut, not the pedal's to stretch.
            self.release_spec = None
            self.retime_release(self.off_frames)
        self.release()

    def retime_release(self, frames: int) -> None:
        """Change how long the rest of the release takes, keeping the level."""
        self.release_frames = max(1, frames)

    def update_release(self, cc_values: dict[int, int], controller: int) -> None:
        """Recompute the release time after a controller moved (ampeg_dynamic).

        Only when that controller actually figures in this voice's release:
        this runs on the audio thread for every voice on every controller
        message, and a mod wheel sweep with the pedal down was costing most
        of a block's budget re-timing voices that were never going to change.
        """
        if self.release_spec is not None and self.release_spec.listens_to(controller):
            self.retime_release(self.release_spec.frames(cc_values))

    def render_into(self, buffer: np.ndarray) -> None:
        """Mix this voice into a (frames, 2) buffer, advancing its position."""
        if self.finished:
            return

        frames = len(buffer)
        if self.loop is not None and (self.loop_while_releasing or not self.releasing):
            # Going round a loop there is always a whole block to be had.
            block = self._read_looped(frames)
            count = frames
            ran_out = False
        else:
            last = len(self.data) - 2  # linear interpolation reads position + 1
            if last < 0 or self.position > last:
                self.finished = True
                return

            # How many frames remain before the sample runs out.
            available = int((last - self.position) / self.step) + 1
            count = min(frames, max(0, available))
            if count == 0:
                self.finished = True
                return

            if self.step == 1.0 and self.position == int(self.position):
                # At the sample's own rate and on a whole frame -- the common
                # case, every key that has its own sample -- the block is a
                # plain slice. Bit-identical to the interpolation below, and
                # about half its cost.
                start = int(self.position)
                block = self.data[start : start + count]
                if self._packed:
                    block = _unpack24(block)
            else:
                index = self.position + _offsets(count) * self.step
                floor = index.astype(np.intp)
                index -= floor
                block = self._blend(floor, floor + 1, index)
            self.position += count * self.step
            ran_out = count < frames or self.position > last

        at_full = self.envelope >= 1.0 and not self.releasing
        if at_full and self._fades:
            # Full only until the hold runs out. While it lasts the frames
            # are counted here, since the envelope is not being asked.
            at_full = self._held + count <= self.hold_frames
            if at_full:
                self._held += count
        if at_full:
            # Held at full, the usual state of a sounding note: the envelope
            # is all ones, so the gain alone is the whole of it.
            gain = np.float32(self.gain)
            buffer[:count] += block * (gain if self._pan is None else self._pan * gain)
            ended = False
        else:
            envelope, ended = self._envelope(count)
            if self._pan is None:
                buffer[:count] += block * (envelope * self.gain)[:, None]
            else:
                level = (envelope * self.gain).astype(np.float32, copy=False)
                buffer[:count] += block * (level[:, None] * self._pan)

        if ended or ran_out:
            self.finished = True

    def _read_looped(self, count: int) -> np.ndarray:
        """Return the next block of a looping sample, advancing through it.

        Past the end of the loop the position comes back round to its
        start, and so does the frame each one is interpolated towards: the
        last frame of a loop leads into its first, not into whatever the
        file happens to hold after it.
        """
        start, end = self.loop
        length = end - start
        index = self.position + _offsets(count) * self.step
        if index[-1] >= end:
            past = index >= end
            index[past] = start + (index[past] - start) % length
        floor = index.astype(np.intp)
        index -= floor
        above = floor + 1
        above[above >= end] = start
        block = self._blend(floor, above, index)

        position = self.position + count * self.step
        if position >= end:
            position = start + (position - start) % length
        self.position = position
        return block

    def _blend(
        self, floor: np.ndarray, above: np.ndarray, between: np.ndarray
    ) -> np.ndarray:
        """Return the sample read between frames, by linear interpolation.

        `floor` and `above` are the frames either side of each point and
        `between` how far from the first to the second it lies, 0 to 1.
        """
        # The fraction is laid out once per channel: multiplying two
        # arrays of one shape is several times quicker than stretching
        # a column across both channels on every multiply.
        fraction = np.empty((len(floor), CHANNELS), dtype=np.float32)
        fraction[:, 0] = between
        fraction[:, 1] = between
        # Multiplied into new arrays, not in place: the sample may be
        # held as integers, and the product is float either way.
        upper = self.data.take(above, axis=0)
        block = self.data.take(floor, axis=0)
        if self._packed:
            upper = _unpack24(upper)
            block = _unpack24(block)
        upper = upper * fraction
        np.subtract(1.0, fraction, out=fraction)
        block = block * fraction
        block += upper
        return block

    def _envelope(self, count: int) -> tuple[np.ndarray, bool]:
        """Return this block's envelope, and whether the voice has ended."""
        if not self.releasing:
            # The attack stays linear; ampeg_attack is half a millisecond on
            # a piano, so its shape is inaudible. It is ramped frame by frame
            # and then held at 1, rather than stretched across the block: a
            # half-millisecond attack that ends inside a twelve-millisecond
            # block must not become a twelve-millisecond one.
            if self.envelope >= 1.0:
                self._arrived = True
            if self._arrived:
                if self._fades:
                    return self._fade(count)
                if count <= len(_FULL):
                    return _FULL[:count], False
                return np.ones(count, dtype=np.float32), False
            ramp = self.envelope + np.arange(1, count + 1, dtype=np.float32) * (
                1.0 / self.attack_frames
            )
            np.minimum(ramp, 1.0, out=ramp)
            self.envelope = float(ramp[-1])
            return ramp, False

        step = 1.0 / self.release_frames
        phase = self.release_phase + np.arange(count, dtype=np.float32) * step
        np.minimum(phase, 1.0, out=phase)
        if self._shape:
            # ampeg_release_shape: exp(s*x) normalised to run from exactly 1
            # to exactly 0, so the level is continuous at the start and truly
            # silent at the end. A linear fade sounds like a cut; a real
            # damper bites hard and then trails off.
            curve = (np.exp(self._shape * phase) - self._shape_end) * self._shape_scale
        else:
            curve = 1.0 - phase
        ramp = (self.release_level * curve).astype(np.float32, copy=False)
        # float32 lands a hair either side of zero at the end of the curve;
        # a negative envelope would flip the waveform's sign.
        np.maximum(ramp, 0.0, out=ramp)

        self.release_phase += count * step
        self.envelope = float(ramp[-1])
        return ramp, self.release_phase >= 1.0

    def _fade(self, count: int) -> tuple[np.ndarray, bool]:
        """Return a block of the hold and decay, and whether the voice ended.

        Full for `hold_frames`, then down to `sustain` along the same kind
        of curve the release uses: an exponential stretched to start at
        exactly 1 and arrive at exactly the sustain level, so there is no
        step at either end. A voice that decays to nothing is over when it
        gets there, key held or not.
        """
        over = self.hold_frames + self.decay_frames
        age = self._held + _offsets(count)
        self._held += count
        if self._held - count >= over:
            self.envelope = self.sustain
            return np.full(count, self.sustain, dtype=np.float32), self.sustain <= 0.0

        phase = (age - self.hold_frames) / max(1, self.decay_frames)
        np.clip(phase, 0.0, 1.0, out=phase)
        floor = math.exp(-DECAY_STEEPNESS)
        curve = (np.exp(-DECAY_STEEPNESS * phase) - floor) / (1.0 - floor)
        level = (self.sustain + (1.0 - self.sustain) * curve).astype(np.float32)
        # As in the release: float32 may land a hair under zero at the end.
        np.maximum(level, 0.0, out=level)
        self.envelope = float(level[-1])
        return level, self.sustain <= 0.0 and self._held >= over


@dataclass
class _Event:
    """A message from the control thread to the audio thread."""

    kind: str  # "add", "release", "cc" or "tune"
    note: int
    voice: Voice | None = None
    controller: int = 0
    cc_value: int = 0
    ratio: float = 1.0


class Sampler:
    """Chooses regions, builds voices, and mixes them.

    Has no audio device of its own, so it can be rendered offline in tests.
    """

    def __init__(
        self,
        instrument: sfz.Instrument,
        library: SampleLibrary,
        config: EngineConfig | None = None,
    ) -> None:
        self.instrument = instrument
        self.library = library
        self.config = config or EngineConfig()
        self.cc_values: dict[int, int] = instrument.initial_cc()
        # A second copy owned solely by the audio thread. cc_values is read on
        # the control thread when matching regions; this one drives envelopes.
        self._live_cc: dict[int, int] = dict(self.cc_values)
        self._sustain_cc = instrument.sustain_cc
        self._sustained: set[int] = set()
        # Which keyswitch is on, how many presses each round-robin region
        # has been offered, and the number drawn for each press to choose
        # between random takes. All of it only ever touched by `note_on`.
        self._switch = instrument.default_switch
        self._turns: dict[int, int] = {}
        self._draw: Callable[[], float] = random.random
        self._presses = 0
        self.min_velocity = self.config.min_velocity
        self.reverb = Reverb(
            self.config.sample_rate, ReverbConfig(mix=self.config.reverb_mix)
        )
        self.tone = ToneFilter(self.config.sample_rate)
        self.tone.tilt = self.config.tone_tilt
        self.chorus = Chorus(
            self.config.sample_rate, ChorusConfig(mix=self.config.chorus_mix)
        )
        self.delay = Delay(
            self.config.sample_rate, DelayConfig(mix=self.config.delay_mix)
        )
        self.saturation = Saturator(SaturatorConfig(amount=self.config.saturation))
        self._events: deque[_Event] = deque()
        self._voices: list[Voice] = []
        self._master_gain = db_to_gain(self.config.master_gain_db)
        self._volume = _clamp_volume(self.config.volume)
        self._tune_cents = 0.0
        self._bend = 0.0
        self._pitch_semitones = 0.0
        self._tune_ratio = 1.0
        self.tune_cents = self.config.tune_cents
        self._attack_seconds = 0.0
        self.attack_seconds = self.config.attack_seconds
        self._release_seconds = 0.0
        self.release_seconds = self.config.release_seconds
        self._octave_shift = 0
        self.octave_shift = self.config.octave_shift
        # Owned by the audio thread: whether everything has rung out, and
        # how long it has been since that was last looked into.
        self._asleep = False
        self._idle_frames = 0
        #: Mixed in after everything else: the click is for the player, and
        #: is not part of the instrument the knobs and the room shape.
        self.metronome = Metronome(self.config.sample_rate)

    # -- control thread ----------------------------------------------------

    def note_on(self, note: int, velocity: int) -> int:
        """Start a note. Returns how many voices it added.

        A velocity of 0 is a release, per MIDI, and is never floored.
        """
        if not 0 < velocity <= MIDI_MAX:
            self.note_off(note)
            return 0

        # The floor applies before layer choice, so a floored press plays the
        # layer it sounds like, not the one it was struck at.
        velocity = max(velocity, self.min_velocity)
        # Transposing picks the samples recorded for the key being sounded,
        # rather than stretching the pressed key's -- an octave of resampling
        # would sound like a tape machine. The voices stay filed under the key
        # that was actually pressed, so lifting it releases them however the
        # knob has moved in between.
        sounding = self._sounding_note(note)
        if sounding in self.instrument.switch_keys:
            self._switch = sounding
        regions = self._whose_turn(
            self.instrument.regions_for(sounding, velocity, self.cc_values)
        )
        self._presses += 1
        # What a controller-driven opcode sees: the controllers, and the two
        # stand-ins for the note itself.
        controllers = {
            **self.cc_values,
            sfz.NOTE_VELOCITY_CC: velocity,
            sfz.NOTE_KEY_CC: sounding,
        }
        voices = []
        for region in regions:
            try:
                voice = self._build_voice(region, note, sounding, velocity, controllers)
            except ArithmeticError:
                # A volume or a tuning with a few hundred digits in it: more
                # than a float holds. One region goes unplayed for it.
                voice = None
            if voice is not None:
                voice.born = self._presses
                voices.append(voice)

        if voices:
            # note_polyphony=1: a retrigger releases the previous voice.
            self._events.append(_Event("release", note))
            for voice in voices:
                self._events.append(_Event("add", note, voice))
            # The key is down again, so it is no longer a lifted key the
            # pedal is holding: without this, lifting the pedal would damp a
            # note whose key the player is still pressing.
            self._sustained.discard(note)
        return len(voices)

    def _whose_turn(self, regions: list[sfz.Region]) -> list[sfz.Region]:
        """Narrow the regions a press matches to the ones whose turn it is.

        An instrument records the same note several times over so that
        repeating it does not sound like a machine, and takes the recordings
        in turn (`seq_position`) or at random (`lorand`/`hirand`); and it
        keeps whole articulations behind keyswitches (`sw_last`). Sounding
        every one of them at once is several times too loud and smeared.
        """
        draw = self._draw()
        chosen = []
        for region in regions:
            switch = region.switch
            if switch is not None and switch != self._switch:
                continue
            position, length = region.turn
            if length > 1:
                # Counted per region, on every press it was a candidate
                # for, so the regions sharing a key stay in step.
                offered = self._turns.get(id(region), 0)
                self._turns[id(region)] = offered + 1
                if offered % length != position - 1:
                    continue
            low, high = region.chance
            if not low <= draw < high:
                continue
            chosen.append(region)
        return chosen

    def note_off(self, note: int) -> None:
        """Release a note, unless a sustain pedal is holding it."""
        if self._pedal_down:
            self._sustained.add(note)
            return
        self._events.append(_Event("release", note))

    def control_change(self, controller: int, value: int) -> None:
        """Apply a controller move: region gating, envelopes, and the pedal."""
        value = max(0, min(int(MIDI_MAX), int(value)))
        was_down = self._pedal_down
        self.cc_values[controller] = value

        if controller == self._sustain_cc and was_down and not self._pedal_down:
            for note in self._sustained:
                self._events.append(_Event("release", note))
            self._sustained.clear()

        # ampeg_dynamic: sounding notes re-read their release time live.
        self._events.append(_Event("cc", -1, controller=controller, cc_value=value))

    @property
    def _pedal_down(self) -> bool:
        return self.cc_values.get(self._sustain_cc, 0) >= SUSTAIN_THRESHOLD

    def all_notes_off(self) -> None:
        """Release everything currently sounding."""
        self._sustained.clear()
        self._events.append(_Event("release", -1))

    @property
    def volume(self) -> float:
        """Master gain applied to the mix. Safe to set from another thread.

        Scales the signal on its way into the reverb rather than after it, so
        turning down quietens the room along with the piano instead of
        leaving a wet ghost behind.
        """
        return self._volume

    @volume.setter
    def volume(self, value: float) -> None:
        self._volume = _clamp_volume(value)

    @property
    def attack_seconds(self) -> float:
        """How long a note takes to arrive, at the least.

        A floor rather than a setting: 0 leaves every region's own
        `ampeg_attack` alone, and anything larger applies to notes started
        from here on. A note already sounding has finished arriving.
        """
        return self._attack_seconds

    @attack_seconds.setter
    def attack_seconds(self, value: float) -> None:
        self._attack_seconds = float(min(MAX_ATTACK_SECONDS, max(0.0, float(value))))

    @property
    def release_seconds(self) -> float:
        """How long a note rings after release, at the least.

        A floor like `attack_seconds`, for instruments that expose no Release
        controller of their own: 0 leaves every region's `ampeg_release` and
        its controllers alone. Applies to notes started from here on.
        """
        return self._release_seconds

    @release_seconds.setter
    def release_seconds(self, value: float) -> None:
        self._release_seconds = float(min(MAX_RELEASE_SECONDS, max(0.0, float(value))))

    @property
    def octave_shift(self) -> int:
        """How many octaves presses are transposed by, for notes from here on."""
        return self._octave_shift

    @octave_shift.setter
    def octave_shift(self, value: int) -> None:
        self._octave_shift = max(-MAX_OCTAVE_SHIFT, min(MAX_OCTAVE_SHIFT, int(value)))

    @property
    def tune_cents(self) -> float:
        """How far the instrument is pulled from concert pitch, in cents."""
        return self._tune_cents

    @tune_cents.setter
    def tune_cents(self, value: float) -> None:
        cents = float(min(MAX_TUNE_CENTS, max(-MAX_TUNE_CENTS, float(value))))
        if cents != self._tune_cents:
            self._tune_cents = cents
            self._retune()

    @property
    def pitch_bend(self) -> float:
        """Where the pitch wheel is, -1 fully down to 1 fully up."""
        return self._bend

    @pitch_bend.setter
    def pitch_bend(self, value: float) -> None:
        bend = float(min(1.0, max(-1.0, float(value))))
        if bend != self._bend:
            self._bend = bend
            self._retune()

    @property
    def pitch_semitones(self) -> float:
        """How far the Pitch knob carries the instrument, in semitones."""
        return self._pitch_semitones

    @pitch_semitones.setter
    def pitch_semitones(self, value: float) -> None:
        semitones = float(
            min(MAX_PITCH_SEMITONES, max(-MAX_PITCH_SEMITONES, float(value)))
        )
        if semitones != self._pitch_semitones:
            self._pitch_semitones = semitones
            self._retune()

    def _retune(self) -> None:
        """Work out the new playback rate and hand it to the audio thread.

        The knobs and the wheel are the same thing to a voice -- a distance
        from concert pitch -- so they are added up here and applied once.
        Notes already sounding are retuned, which is the whole point of a
        pitch wheel, and means turning the Tune knob bends a held chord too.
        """
        cents = (
            self._tune_cents
            + self._bend * self.config.bend_semitones * 100.0
            + self._pitch_semitones * 100.0
        )
        self._tune_ratio = 2.0 ** (cents / CENTS_PER_OCTAVE)
        self._events.append(_Event("tune", -1, ratio=self._tune_ratio))

    def _sounding_note(self, note: int) -> int:
        """Return the key a press should actually play, after transposing."""
        return midi.transpose(note, self._octave_shift)

    def _build_voice(
        self,
        region: sfz.Region,
        note: int,
        sounding: int,
        velocity: int,
        controllers: dict[int, int],
    ) -> Voice | None:
        try:
            data, rate = self.library.load(region.sample_path)
        except (OSError, RuntimeError):
            return None
        end = region.end
        if end is not None:
            data = data[: end + 1]  # a view: nothing is copied
        if len(data) < 2:
            return None

        semitones = (
            (sounding - region.pitch_keycenter) * (region.pitch_keytrack / 100.0)
            + region.transpose
            + region.tune / 100.0
        )
        pitch_ratio = 2.0 ** (semitones / SEMITONES_PER_OCTAVE)
        step = pitch_ratio * (rate / self.config.sample_rate)

        # The library's scale rides along in the gain, so a sample held as
        # integers costs the voice nothing extra to bring back to float.
        gain = (
            db_to_gain(region.volume + region.key_gain_db(sounding))
            * region.amplitude
            * region.crossfade(sounding, velocity, self.cc_values)
            * _velocity_gain(region, velocity)
            * self._master_gain
            * self.library.scale
        )
        if not 0.0 < gain < math.inf or not 0.0 < step < math.inf:
            return None  # faded right out, or tuned past making sense

        def stage(name: str, default: float) -> float:
            value = self.instrument.modulated(region, name, default, controllers)
            return value if math.isfinite(value) else default

        loop_mode, loop = self._loop(region, len(data))
        off_by = region.off_by
        release = self._release_spec(region)
        voice = Voice(
            data=data,
            step=step,
            gain=gain,
            note=note,
            attack_frames=self._seconds_to_frames(
                max(
                    stage("ampeg_attack", 0.0),
                    self.config.min_attack,
                    self._attack_seconds,
                )
            ),
            release_frames=release.frames(self.cc_values),
            start_frame=max(0, min(region.offset, len(data) - 2)),
            release_shape=region.number("ampeg_release_shape", 0.0),
            release_spec=release,
            hold_frames=int(
                max(0.0, stage("ampeg_hold", 0.0)) * self.config.sample_rate
            ),
            decay_frames=int(
                max(0.0, stage("ampeg_decay", 0.0)) * self.config.sample_rate
            ),
            sustain=stage("ampeg_sustain", 100.0) / 100.0,
            loop=loop,
            loop_while_releasing=loop_mode != sfz.LOOP_SUSTAIN,
            one_shot=loop_mode == sfz.ONE_SHOT,
            pan=region.pan,
            group=region.group,
            off_by=off_by,
            off_frames=self._off_frames(region) if off_by else None,
        )
        voice.retune(self._tune_ratio)
        return voice

    def _loop(
        self, region: sfz.Region, frames: int
    ) -> tuple[str, tuple[int, int] | None]:
        """Return how a region loops, and over which frames of its sample.

        The SFZ's own loop points come first, then the ones in the file.
        With no `loop_mode` a region that has points loops and one that has
        not plays straight through; told to loop with no points anywhere,
        it loops the whole sample.
        """
        mode = region.loop_mode
        if mode in (sfz.NO_LOOP, sfz.ONE_SHOT):
            return mode, None
        points = region.loop_points or self.library.loop_points(region.sample_path)
        if points is None:
            if mode is None:
                return sfz.NO_LOOP, None
            points = (0, frames - 1)
        start, end = points[0], min(points[1] + 1, frames)
        if end - start < MIN_LOOP_FRAMES:
            return sfz.NO_LOOP, None
        return mode or sfz.LOOP_CONTINUOUS, (start, end)

    def _off_frames(self, region: sfz.Region) -> int | None:
        """Return how long a region takes to die when its `off_by` cuts it.

        None for `off_mode=normal`, which leaves it to the region's own
        release.
        """
        mode = region.opcodes.get("off_mode", "fast").strip().lower()
        if mode == "normal":
            return None
        seconds = OFF_FAST_SECONDS
        if mode == "time":
            seconds = max(0.0, region.number("off_time", OFF_FAST_SECONDS))
        return self._seconds_to_frames(seconds)

    def _release_spec(self, region: sfz.Region) -> ReleaseSpec:
        """Resolve everything that decides this region's release time."""
        return ReleaseSpec(
            base=region.number("ampeg_release", 0.0),
            terms=tuple(
                (cc, depth, self.instrument.curve(curve_index))
                for cc, (depth, curve_index) in region.cc_modulation(
                    "ampeg_release"
                ).items()
            ),
            floor=max(self.config.min_release, self._release_seconds),
            sample_rate=self.config.sample_rate,
        )

    def _seconds_to_frames(self, seconds: float) -> int:
        return max(1, int(seconds * self.config.sample_rate))

    # -- audio thread ------------------------------------------------------

    def render(self, frames: int) -> np.ndarray:
        """Render the next block. Only ever called from the audio thread."""
        buffer = np.zeros((frames, CHANNELS), dtype=np.float32)
        self._apply_events()
        if not self._voices:
            # Nothing playing is what the piano does most of the time it is
            # open, and the effects cost the same on silence as on a chord.
            # So once their tails have died too, a block is just the zeros.
            if self._asleep or self._rung_out(frames):
                self.metronome.render_into(buffer)
                return buffer
        else:
            self._asleep = False
            self._idle_frames = 0
            for voice in self._voices:
                voice.render_into(buffer)
            self._voices = [voice for voice in self._voices if not voice.finished]

        # Saturation comes first, on the voices' own level: it is the one
        # stage that cares how hard it is hit, and putting it before the
        # volume keeps that knob a clean level control rather than a second
        # drive. Then volume and tone shape the instrument, the chorus
        # thickens it, the delay repeats it, the reverb is the room all of
        # that is heard in, and the limiter comes last so it sees the real
        # peak.
        self.saturation.process(buffer)
        volume = self._volume  # read once: the UI thread may change it
        if volume != 1.0:
            buffer *= volume
        self.tone.process(buffer)
        self.chorus.process(buffer)
        self.delay.process(buffer)
        self.reverb.process(buffer)
        self.metronome.render_into(buffer)
        return soft_limit(buffer)

    def _rung_out(self, frames: int) -> bool:
        """Return whether the effects are done, checking only now and then.

        Going to sleep clears what little is left in them, so waking starts
        from clean lines rather than from a tail frozen wherever it was.
        """
        self._idle_frames += frames
        if self._idle_frames < IDLE_CHECK_SECONDS * self.config.sample_rate:
            return False
        self._idle_frames = 0
        effects = (self.reverb, self.tone, self.chorus, self.delay)
        if any(effect.tail_peak() >= IDLE_TAIL_LEVEL for effect in effects):
            return False
        for effect in effects:
            effect.reset()
        self._asleep = True
        return True

    def _apply_events(self) -> None:
        while True:
            try:
                event = self._events.popleft()
            except IndexError:
                break
            if event.kind == "cc":
                self._live_cc[event.controller] = event.cc_value
                for voice in self._voices:
                    voice.update_release(self._live_cc, event.controller)
            elif event.kind == "tune":
                for voice in self._voices:
                    voice.retune(event.ratio)
            elif event.kind == "release":
                for voice in self._voices:
                    # A one-shot is deaf to its own key, coming up or going
                    # down again; only letting go of everything reaches it.
                    if event.note == -1 or (
                        event.note == voice.note and not voice.one_shot
                    ):
                        voice.release()
            elif event.voice is not None:
                self._cut_off_by(event.voice)
                self._voices.append(event.voice)
                self._steal_if_needed()

    def _cut_off_by(self, starting: Voice) -> None:
        """Cut off the voices a starting one silences: `group`/`off_by`.

        Never the ones started by the same key press, which may well be in
        the group that silences them -- two microphones on one hi-hat.
        """
        if not starting.group:
            return
        for voice in self._voices:
            if voice.off_by == starting.group and voice.born != starting.born:
                voice.choke()

    def _steal_if_needed(self) -> None:
        """Release the oldest held voices once past the polyphony cap."""
        holding = [voice for voice in self._voices if not voice.releasing]
        excess = len(holding) - self.config.max_voices
        if excess > 0:
            for voice in holding[:excess]:
                voice.release()
        self._cap_release_tails()

    def _cap_release_tails(self) -> None:
        """Hurry along the oldest tails when too many are ringing at once.

        Releasing voices escape `max_voices`, and with the pedal down each
        one rings for fifteen seconds, so a busy passage would otherwise pile
        them up without limit.
        """
        allowed = self.config.max_voices * RELEASE_VOICE_MULTIPLIER
        excess = len(self._voices) - allowed
        if excess <= 0:
            return
        fast = max(1, int(FAST_RELEASE_SECONDS * self.config.sample_rate))
        # Only voices already let go of: a key still held is not a tail,
        # however long ago it was pressed.
        tails = [voice for voice in self._voices if voice.releasing]
        for voice in tails[:excess]:
            voice.retime_release(fast)

    @property
    def active_voices(self) -> int:
        """How many voices are sounding right now."""
        return len(self._voices)

    def reset(self) -> None:
        """Drop every voice, pending event and effect tail.

        Only for when no audio thread is running: voices belong to that
        thread while it is. A stopped engine that kept them would resume a
        chord mid-note when restarted.
        """
        self._voices.clear()
        self._events.clear()
        self._sustained.clear()
        for effect in (self.reverb, self.tone, self.chorus, self.delay):
            effect.reset()


class SoundEngine:
    """A `Sampler` connected to the sound card."""

    def __init__(
        self,
        instrument: sfz.Instrument,
        config: EngineConfig | None = None,
        library: SampleLibrary | None = None,
    ) -> None:
        self.config = config or EngineConfig()
        self.library = library or SampleLibrary(self.config.sample_bits)
        self.sampler = Sampler(instrument, self.library, self.config)
        self._stream = None
        self._reported_callback_error = False

    @property
    def instrument(self) -> sfz.Instrument:
        """The instrument being played."""
        return self.sampler.instrument

    def preload(self, on_progress: ProgressCallback | None = None) -> int:
        """Decode the instrument's samples up front, per the config."""
        if not self.config.preload:
            return 0
        return self.library.preload(self.instrument.sample_paths(), on_progress)

    def start(self) -> None:
        """Open the audio device and begin streaming.

        Asks for the device's low-latency preset: PortAudio's default is the
        high one, which on a typical desktop is thirty-odd milliseconds of
        buffering against under ten. For an instrument played live that
        difference is the difference between feeling connected and not.

        If the device refuses the configured sample rate -- some ALSA and
        WASAPI setups only run at 48 kHz -- the sampler is rebuilt at the
        rate the device prefers. Samples are resampled on the way out, so the
        pitch is unchanged; it is only ever the device that dictates this.
        """
        if self._stream is not None:
            return
        try:
            import sounddevice
        except (ImportError, OSError) as error:  # pragma: no cover - env specific
            raise SoundUnavailableError(f"no audio backend: {error}") from error

        def callback(
            outdata: np.ndarray, frames: int, _time: object, _status: object
        ) -> None:
            try:
                outdata[:] = self.sampler.render(frames)
            except Exception:  # anything at all beats a dead stream
                # A bug in one block must not stop the piano: PortAudio kills
                # the stream if the callback raises. Play silence and carry
                # on, and say so once rather than once per block.
                outdata.fill(0.0)
                if not self._reported_callback_error:
                    self._reported_callback_error = True
                    traceback.print_exc()

        error: Exception | None = None
        for device in _output_devices(sounddevice):
            rates = [self.config.sample_rate]
            try:
                preferred = int(
                    sounddevice.query_devices(device, "output")["default_samplerate"]
                )
                if preferred not in rates:
                    rates.append(preferred)
            except Exception:  # no such device: reported when opening fails
                pass

            for rate in rates:
                try:
                    stream = sounddevice.OutputStream(
                        samplerate=rate,
                        blocksize=self.config.block_size,
                        device=device,
                        channels=CHANNELS,
                        dtype="float32",
                        latency="low",
                        callback=callback,
                    )
                    stream.start()
                except Exception as failure:  # sounddevice raises several types
                    error = failure
                    continue
                if rate != self.config.sample_rate:
                    self._adopt_sample_rate(rate)
                self._stream = stream
                return
        raise SoundUnavailableError(f"cannot open audio output: {error}") from error

    def _adopt_sample_rate(self, rate: int) -> None:
        """Rebuild the sampler for a device that runs at another rate."""
        self.config = replace(self.config, sample_rate=rate)
        self.sampler = Sampler(self.instrument, self.library, self.config)

    @property
    def metronome(self) -> Metronome:
        """The click, mixed in on the audio thread."""
        return self.sampler.metronome

    def stop(self) -> None:
        """Stop streaming and release the device. Safe to call twice."""
        stream, self._stream = self._stream, None
        if stream is None:
            return
        stream.stop()
        stream.close()
        self.sampler.reset()

    @property
    def running(self) -> bool:
        """Whether the audio stream is open."""
        return self._stream is not None

    @property
    def reverb_mix(self) -> float:
        """How much reverb is added, 0 to 1."""
        return self.sampler.reverb.mix

    @reverb_mix.setter
    def reverb_mix(self, value: float) -> None:
        self.sampler.reverb.mix = value

    @property
    def volume(self) -> float:
        """Master output gain, 0 to `MAX_VOLUME`. 1 is unity."""
        return self.sampler.volume

    @volume.setter
    def volume(self, value: float) -> None:
        self.sampler.volume = value

    @property
    def tone_tilt(self) -> float:
        """Tone tilt: -1 as mellow as it goes, 0 flat, 1 as bright."""
        return self.sampler.tone.tilt

    @tone_tilt.setter
    def tone_tilt(self, value: float) -> None:
        self.sampler.tone.tilt = value

    @property
    def tune_cents(self) -> float:
        """Fine tuning, in cents away from concert pitch."""
        return self.sampler.tune_cents

    @tune_cents.setter
    def tune_cents(self, value: float) -> None:
        self.sampler.tune_cents = value

    @property
    def pitch_bend(self) -> float:
        """Where the pitch wheel is, -1 fully down to 1 fully up."""
        return self.sampler.pitch_bend

    @pitch_bend.setter
    def pitch_bend(self, value: float) -> None:
        self.sampler.pitch_bend = value

    @property
    def pitch_semitones(self) -> float:
        """How far the Pitch knob carries the instrument, in semitones."""
        return self.sampler.pitch_semitones

    @pitch_semitones.setter
    def pitch_semitones(self, value: float) -> None:
        self.sampler.pitch_semitones = value

    @property
    def chorus_mix(self) -> float:
        """How much chorus is added, 0 to 1."""
        return self.sampler.chorus.mix

    @chorus_mix.setter
    def chorus_mix(self, value: float) -> None:
        self.sampler.chorus.mix = value

    @property
    def delay_mix(self) -> float:
        """How much echo is added, 0 to 1."""
        return self.sampler.delay.mix

    @delay_mix.setter
    def delay_mix(self, value: float) -> None:
        self.sampler.delay.mix = value

    @property
    def saturation(self) -> float:
        """How hard the signal is driven into the saturation curve, 0 to 1."""
        return self.sampler.saturation.amount

    @saturation.setter
    def saturation(self, value: float) -> None:
        self.sampler.saturation.amount = value

    @property
    def release_control(self) -> tuple[int, float] | None:
        """The instrument's own Release controller and its span in seconds."""
        return self.instrument.release_control()

    @property
    def release_seconds(self) -> float:
        """The floor on how long a note rings after release, in seconds."""
        return self.sampler.release_seconds

    @release_seconds.setter
    def release_seconds(self, value: float) -> None:
        self.sampler.release_seconds = value

    @property
    def attack_seconds(self) -> float:
        """The floor on how long a note takes to arrive, in seconds."""
        return self.sampler.attack_seconds

    @attack_seconds.setter
    def attack_seconds(self, value: float) -> None:
        self.sampler.attack_seconds = value

    @property
    def octave_shift(self) -> int:
        """How many octaves presses are transposed by."""
        return self.sampler.octave_shift

    @octave_shift.setter
    def octave_shift(self, value: int) -> None:
        self.sampler.octave_shift = value

    @property
    def min_velocity(self) -> int:
        """The velocity floor applied to incoming notes."""
        return self.sampler.min_velocity

    @min_velocity.setter
    def min_velocity(self, value: int) -> None:
        self.sampler.min_velocity = max(1, min(int(MIDI_MAX), int(value)))

    def control_change(self, controller: int, value: int) -> None:
        """Apply a MIDI control change, such as the sustain pedal."""
        self.sampler.control_change(controller, value)

    def note_on(self, note: int, velocity: int) -> None:
        """Play a note."""
        self.sampler.note_on(note, velocity)

    def note_off(self, note: int) -> None:
        """Release a note."""
        self.sampler.note_off(note)


def soft_limit(buffer: np.ndarray) -> np.ndarray:
    """Saturate a buffer smoothly instead of clipping it, in place.

    A dense fortissimo chord sums well past full scale, while a single note
    sits far below it, so no fixed master gain can serve both. Everything
    under `SOFT_LIMIT_THRESHOLD` passes through untouched; above it the
    signal is bent by tanh, which cannot reach 1.0.
    """
    magnitude = np.abs(buffer)
    over = magnitude > SOFT_LIMIT_THRESHOLD
    if over.any():
        headroom = 1.0 - SOFT_LIMIT_THRESHOLD
        excess = (magnitude[over] - SOFT_LIMIT_THRESHOLD) / headroom
        buffer[over] = np.sign(buffer[over]) * (
            SOFT_LIMIT_THRESHOLD + headroom * np.tanh(excess)
        )
    # np.clip leaves NaN as NaN, which would pop, so scrub it first.
    np.nan_to_num(buffer, copy=False, nan=0.0, posinf=1.0, neginf=-1.0)
    return np.clip(buffer, -1.0, 1.0, out=buffer)


def _output_devices(sounddevice: object) -> list[int | None]:
    """Return the output devices to try, best first. None is PortAudio's own.

    Everywhere but Windows that default is the one to use. On Windows it is
    the device as MME sees it, which buffers a tenth of a second however low
    a latency is asked for; the same speakers through WASAPI answer in a
    hundredth. So WASAPI's default output is tried first there, and the
    plain default is kept behind it for a machine where that will not open.
    """
    devices: list[int | None] = []
    if sys.platform == "win32":
        try:
            for api in sounddevice.query_hostapis():
                if "WASAPI" in api["name"] and api["default_output_device"] >= 0:
                    devices.append(int(api["default_output_device"]))
        except Exception:  # an odd PortAudio build: the default will do
            pass
    return [*devices, None]


def _pack24(wide: np.ndarray) -> np.ndarray:
    """Keep the top three bytes of each 32-bit sample: (n, 2) to (n, 2, 3).

    libsndfile fills all 32 bits whatever the file holds, so the top three
    bytes are the 24-bit sample and the bottom one is what is given up.
    """
    little = np.ascontiguousarray(wide, dtype="<i4")
    split = little.view(np.uint8).reshape(len(little), CHANNELS, UNPACKED_BYTES)
    return split[:, :, 1:].copy()


def _unpack24(packed: np.ndarray) -> np.ndarray:
    """Turn (n, 2, 3) packed bytes back into (n, 2) float32 samples.

    The three bytes go back where they came from, above a zero byte, which
    makes each sample a 32-bit integer again in one copy and no arithmetic.
    Every such integer is a whole number of 256s, so float32 holds it
    exactly.
    """
    wide = np.empty((len(packed), CHANNELS, UNPACKED_BYTES), dtype=np.uint8)
    wide[:, :, 0] = 0
    wide[:, :, 1:] = packed
    return wide.view("<i4")[:, :, 0].astype(np.float32)


def _clamp_volume(value: float) -> float:
    """Constrain a master volume to the usable range."""
    return float(min(MAX_VOLUME, max(0.0, float(value))))


def _offsets(count: int) -> np.ndarray:
    """Return 0, 1, 2, ... for a block, without counting them out again."""
    if count <= len(_RAMP):
        return _RAMP[:count]
    return np.arange(count, dtype=np.float64)


def _pan_gains(pan: float) -> np.ndarray | None:
    """Return what `pan` scales each channel by, or None for the centre.

    Equal power, and scaled so that the centre is left exactly as it was:
    a voice with no pan costs nothing and sounds as it always did.
    """
    if not pan:
        return None
    angle = (min(1.0, max(-1.0, pan)) + 1.0) * (math.pi / 4.0)
    centre = math.sqrt(2.0)
    return np.array([math.cos(angle) * centre, math.sin(angle) * centre], np.float32)


def _wav_loop(path: Path) -> tuple[int, int] | None:
    """Return the first loop a WAV file's `smpl` chunk marks, if any.

    `(first frame, last frame)`. libsndfile does not hand these over, so the
    file's chunks are walked by hand: an eight-byte heading each, skipped
    over without being read until the one wanted turns up. Anything that
    is not a WAV, or is one cut short, simply has no loop.
    """
    header = struct.Struct("<4sI")
    try:
        with path.open("rb") as file:
            riff, _size = header.unpack(file.read(header.size))
            if riff != b"RIFF" or file.read(4) != b"WAVE":
                return None
            while True:
                name, size = header.unpack(file.read(header.size))
                if name != b"smpl":
                    file.seek(size + (size & 1), 1)  # chunks are padded to even
                    continue
                # Nine fields of four bytes, the eighth of them how many
                # loops follow; each loop is six more, start and end the
                # third and fourth.
                body = file.read(min(size, 60))
                (loops,) = struct.unpack_from("<I", body, 28)
                if not loops:
                    return None
                start, end = struct.unpack_from("<II", body, 44)
                return (start, end) if end > start else None
    except (OSError, struct.error):
        return None


def _velocity_gain(region: sfz.Region, velocity: int) -> float:
    """Return the gain for a velocity, per `amp_veltrack` (100 = full tracking).

    The curve from velocity to loudness is the square, unless the region
    draws its own with `amp_velcurve_N` points.

    The CC modulation of `amp_veltrack` is deliberately left out: this reads
    the plain opcode rather than going through `Instrument.modulated` the way
    release time does. Splendid Grand Piano sets `amp_veltrack_oncc99=-100`
    with CC99 initialised to full, which would cancel velocity tracking
    outright -- but its velocity layers are all peak-normalised to roughly
    the same RMS, so they encode timbre, not loudness. Honouring that offset
    gives a piano whose dynamics do nothing.
    """
    veltrack = region.amp_veltrack
    points = region.velocity_curve()
    if points is None:
        normalised = velocity / MIDI_MAX
        curve = normalised * normalised
    else:
        points = {0: 0.0, int(MIDI_MAX): 1.0, **points}
        at = sorted(points)
        curve = float(np.interp(velocity, at, [points[v] for v in at]))
    return float(1.0 - (veltrack / 100.0) * (1.0 - curve))
