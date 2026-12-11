"""A parser for SFZ instrument definitions.

The parser is deliberately lossless: every opcode it meets is kept as text on
the region that owns it, and the typed properties on `Region` are only a
convenience layer over that dictionary. Adding support for a new opcode is
therefore a matter of reading it, not of changing how anything is parsed.

It understands the parts of SFZ v2 / ARIA this project's libraries need:
`#define` macros, `#include` files, line and block comments, the
`<control>`/`<global>`/`<master>`/`<group>`/`<region>` hierarchy, and
`<curve>` blocks (kept, not interpreted).

It is forgiving about the things instruments get wrong in practice, since
most were written on Windows for one particular player: a sample or include
whose capitals do not match the file's, a sample named with the extension it
had before it was converted, opcode names in capitals, a byte-order mark,
and an include that is not there (the rest of the instrument still loads).
"""

import codecs
import math
import re
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

__all__ = [
    "Curve",
    "Instrument",
    "Region",
    "SfzError",
    "find_instruments",
    "parse",
    "parse_key",
]

#: Headers that accumulate opcodes for the regions that follow them.
HIERARCHY_HEADERS = ("global", "master", "group")

#: How deep `#include` may nest before we assume a cycle.
MAX_INCLUDE_DEPTH = 16

#: How many times to re-expand macros that expand to further macros.
MAX_MACRO_PASSES = 8

MIN_NOTE = 0
MAX_NOTE = 127
MIN_VELOCITY = 0
MAX_VELOCITY = 127

#: The controller that holds notes when no `sustain_cc` opcode says otherwise.
DEFAULT_SUSTAIN_CC = 64

#: What `trigger` is when a region does not say: it sounds when a key goes down.
DEFAULT_TRIGGER = "attack"
#: Triggers a key going down does not set off. `release` and `release_key`
#: are for the key coming up -- damper thumps, string resonance -- and
#: `legato` is for a note slurred from another; none of them is played yet,
#: and sounding them on the press instead would be worse than leaving them
#: out. (`first`, legato's other half, is played like any attack.)
UNPLAYED_TRIGGERS = frozenset({"release", "release_key", "legato"})
#: Opcodes that have a region started by a controller moving rather than by
#: a key: the pedal's own thump, say. Not played yet either.
CC_TRIGGER_PREFIXES = ("on_locc", "on_hicc")

#: `loop_mode` values. With none given, a region loops if it has loop points
#: and plays straight through if it has not.
NO_LOOP = "no_loop"
ONE_SHOT = "one_shot"
LOOP_CONTINUOUS = "loop_continuous"
LOOP_SUSTAIN = "loop_sustain"
LOOP_MODES = frozenset({NO_LOOP, ONE_SHOT, LOOP_CONTINUOUS, LOOP_SUSTAIN})

#: Controllers that are not controllers: ARIA's names for the velocity and
#: the key of the note being started, so an opcode can follow either. The
#: bundled piano shortens its decay up the keyboard with `_oncc133`.
NOTE_VELOCITY_CC = 131
NOTE_KEY_CC = 133

#: Opcodes holding a key, which `note_offset`/`octave_offset` move.
KEY_OPCODES = (
    "key",
    "lokey",
    "hikey",
    "pitch_keycenter",
    "amp_keycenter",
    "sw_lokey",
    "sw_hikey",
    "sw_last",
    "sw_default",
    "xfin_lokey",
    "xfin_hikey",
    "xfout_lokey",
    "xfout_hikey",
)

#: Spellings from SFZ v1 and from other players, and the name each is kept
#: under. The parser is lossless about values, not about these.
OPCODE_ALIASES = {
    "loopmode": "loop_mode",
    "loopstart": "loop_start",
    "loopend": "loop_end",
    "offby": "off_by",
    "polyphony_group": "group",
    "pitch": "tune",
}

#: What a sample may turn out to be when the extension the SFZ gives is not
#: the one on disk: libraries are often re-encoded and their SFZ left alone.
AUDIO_EXTENSIONS = (".wav", ".flac", ".ogg", ".aif", ".aiff", ".mp3", ".opus")

_NOTE_STEPS = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}

_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT = re.compile(r"//.*$", re.MULTILINE)
_MACRO = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*")
_INCLUDED = re.compile(rb'^[ \t]*#include[ \t]+"([^"\r\n]+)"', re.MULTILINE)
_DEFINE = re.compile(r"^#define\s+(\$[A-Za-z_][A-Za-z0-9_]*)\s+(.*)$")
_INCLUDE = re.compile(r'^#include\s+"([^"]+)"')

#: One token: either a `<header>`, or `key=value` whose value runs until the
#: next `key=`, the next header, or the end of the line. Values containing
#: spaces ("sample=FF B-1.flac") are the reason this cannot be a plain split.
_TOKEN = re.compile(
    r"<(?P<header>[a-zA-Z_]+)>"
    r"|(?P<key>[a-zA-Z0-9_]+)="
    r"(?P<value>.*?)(?=\s+[a-zA-Z0-9_]+=|\s*<[a-zA-Z_]+>|\s*$)"
)

_NOTE_NAME = re.compile(r"^([a-gA-G])([#b]?)(-?\d+)$")

#: A curve point, "v064=0.3". SFZ indexes these 0-127, like a controller.
_CURVE_POINT = re.compile(r"^v(\d{1,3})$")
#: `ampeg_release_oncc72=2` and its older spelling `ampeg_releasecc72=2`.
_RELEASE_CC = re.compile(r"^ampeg_release(?:_on)?cc(\d+)$")

CC_RANGE = 128


class SfzError(Exception):
    """Raised when an SFZ file cannot be read or makes no sense."""


def parse_key(text: str) -> int:
    """Parse a key as a MIDI note number or a note name such as "c4"/"F#3"."""
    text = text.strip()
    if not text:
        raise SfzError("empty key value")
    try:
        return int(text)
    except (ValueError, OverflowError):
        pass
    try:
        number = float(text)  # "60.0", as some converters write it
    except (ValueError, OverflowError):
        pass
    else:
        if math.isfinite(number):
            return int(number)

    match = _NOTE_NAME.match(text)
    if match is None:
        raise SfzError(f"cannot read key {text!r}")
    letter, accidental, octave = match.groups()
    semitone = _NOTE_STEPS[letter.lower()]
    if accidental == "#":
        semitone += 1
    elif accidental == "b":
        semitone -= 1
    # Middle C (MIDI 60) is C4, matching how the rest of the app names notes.
    return semitone + (int(octave) + 1) * 12


@dataclass(frozen=True)
class Curve:
    """A 128-point lookup shaping how a controller drives an opcode.

    SFZ defines a curve by a few `v###` points; the values in between are
    interpolated linearly, and the ends extend outward.
    """

    index: int
    table: tuple[float, ...]

    def value(self, cc: int) -> float:
        """Return this curve's output for a controller value."""
        return self.table[max(0, min(CC_RANGE - 1, int(cc)))]

    @classmethod
    def from_opcodes(cls, opcodes: dict[str, str]) -> "Curve":
        """Build a curve from a parsed <curve> block."""
        points: dict[int, float] = {}
        for name, raw in opcodes.items():
            match = _CURVE_POINT.match(name)
            if match is None:
                continue
            try:
                points[int(match.group(1))] = _number(raw)
            except (ValueError, OverflowError):
                continue
        try:
            index = int(float(opcodes.get("curve_index", 0)))
        except (ValueError, OverflowError):
            index = 0
        return cls(index=index, table=_interpolate(points))

    @classmethod
    def linear(cls, index: int = 0) -> "Curve":
        """Return the default curve: a controller maps straight through."""
        step = CC_RANGE - 1
        return cls(index=index, table=tuple(i / step for i in range(CC_RANGE)))


@dataclass(frozen=True)
class Region:
    """One playable region: every opcode that applies to it, already merged.

    Opcodes are stored exactly as written. The properties below are the
    handful the sound engine reads; anything else is available via
    `opcodes` or the `number`/`text` helpers.
    """

    opcodes: dict[str, str]
    sample_path: Path

    # -- lookup helpers ----------------------------------------------------

    def text(self, name: str, default: str | None = None) -> str | None:
        """Return an opcode's raw text."""
        return self.opcodes.get(name, default)

    def number(self, name: str, default: float) -> float:
        """Return an opcode as a number, falling back if absent or malformed."""
        raw = self.opcodes.get(name)
        if raw is None:
            return default
        try:
            return _number(raw)
        except ValueError:
            return default

    def cc_modulation(self, name: str) -> dict[int, tuple[float, int]]:
        """Return {cc: (depth, curve index)} for the opcodes modulating `name`.

        SFZ spells the same idea several ways, and this library uses three of
        them on `ampeg_release` alone::

            ampeg_release_oncc72=2       depth 2 s from CC72   (ARIA form)
            ampeg_releasecc64=15         depth 15 s from CC64  (SFZ v1 form)
            ampeg_release_curvecc64=11   shape CC64 through curve 11
        """
        depths: dict[int, float] = {}
        curves: dict[int, int] = {}
        for opcode, raw in self.opcodes.items():
            if not opcode.startswith(name):
                continue
            suffix = opcode[len(name) :]
            if suffix.startswith("_curvecc") and suffix[8:].isdigit():
                target, store, cast = int(suffix[8:]), curves, int
            elif suffix.startswith("_oncc") and suffix[5:].isdigit():
                target, store, cast = int(suffix[5:]), depths, float
            elif suffix.startswith("cc") and suffix[2:].isdigit():
                target, store, cast = int(suffix[2:]), depths, float
            else:
                continue
            try:
                store[target] = cast(_number(raw))
            except (ValueError, OverflowError):
                continue
        return {cc: (depth, curves.get(cc, 0)) for cc, depth in depths.items()}

    def cc_conditions(self) -> dict[int, tuple[int, int]]:
        """Return {cc number: (low, high)} for this region's locc/hicc gates."""
        bounds: dict[int, list[int]] = {}
        for name, raw in self.opcodes.items():
            for prefix, index in (("locc", 0), ("hicc", 1)):
                if not name.startswith(prefix):
                    continue
                suffix = name[len(prefix) :]
                if not suffix.isdigit():
                    continue
                try:
                    value = int(float(raw))
                except (ValueError, OverflowError):
                    continue
                bounds.setdefault(int(suffix), [MIN_VELOCITY, MAX_VELOCITY])[index] = (
                    value
                )
        return {cc: (low, high) for cc, (low, high) in bounds.items()}

    # -- the opcodes the engine reads --------------------------------------

    @property
    def lokey(self) -> int:
        """Lowest note this region answers to.

        `key=60` is shorthand for a region that is one key: it stands for
        `lokey`, `hikey` and `pitch_keycenter` at once, wherever one of
        those is not given outright.
        """
        return self._key("lokey", self._key("key", MIN_NOTE))

    @property
    def hikey(self) -> int:
        """Highest note this region answers to."""
        return self._key("hikey", self._key("key", MAX_NOTE))

    @property
    def pitch_keycenter(self) -> int:
        """The note the sample was recorded at."""
        return self._key("pitch_keycenter", self._key("key", 60))

    @property
    def sounds_on_key_down(self) -> bool:
        """Whether a key going down is what sets this region off.

        False for the regions an instrument keeps for other moments: see
        `UNPLAYED_TRIGGERS` and `CC_TRIGGER_PREFIXES`.
        """
        if self.opcodes.get("trigger", DEFAULT_TRIGGER) in UNPLAYED_TRIGGERS:
            return False
        return not any(name.startswith(CC_TRIGGER_PREFIXES) for name in self.opcodes)

    @property
    def lovel(self) -> int:
        """Lowest velocity this region answers to."""
        return int(self.number("lovel", MIN_VELOCITY))

    @property
    def hivel(self) -> int:
        """Highest velocity this region answers to."""
        return int(self.number("hivel", MAX_VELOCITY))

    @property
    def volume(self) -> float:
        """Region gain in dB, including ARIA's volumes for each level above."""
        return sum(
            self.number(name, 0.0)
            for name in ("volume", "group_volume", "master_volume", "global_volume")
        )

    @property
    def amplitude(self) -> float:
        """Region gain as a plain factor, from `amplitude` in percent."""
        return max(0.0, self.number("amplitude", 100.0)) / 100.0

    @property
    def pan(self) -> float:
        """Where the region sits, -1 hard left to 1 hard right."""
        return max(-1.0, min(1.0, self.number("pan", 0.0) / 100.0))

    @property
    def tune(self) -> float:
        """Fine tuning in cents."""
        return self.number("tune", 0.0)

    @property
    def transpose(self) -> float:
        """Coarse tuning in semitones."""
        return self.number("transpose", 0.0)

    @property
    def pitch_keytrack(self) -> float:
        """Cents of pitch per key away from `pitch_keycenter`.

        100 is a keyboard. 0 is a drum, or an effect: the same pitch on
        every key it is spread across.
        """
        return self.number("pitch_keytrack", 100.0)

    def key_gain_db(self, note: int) -> float:
        """Return the gain `amp_keytrack` gives a key, in dB."""
        track = self.number("amp_keytrack", 0.0)
        if not track:
            return 0.0
        return track * (note - self._key("amp_keycenter", 60))

    @property
    def end(self) -> int | None:
        """The last frame of the sample to play, or None for all of it.

        Below zero is how an instrument switches a region off altogether.
        """
        raw = self.opcodes.get("end")
        return None if raw is None else int(self.number("end", 0))

    @property
    def loop_points(self) -> tuple[int, int] | None:
        """The frames a loop runs between, both played, if the SFZ gives them.

        An end with no start loops from the top. None leaves it to whatever
        the sample file itself carries.
        """
        end = self.number("loop_end", -1.0)
        if end < 0:
            return None
        return max(0, int(self.number("loop_start", 0.0))), int(end)

    @property
    def loop_mode(self) -> str | None:
        """How the region loops, or None where the SFZ does not say."""
        mode = self.opcodes.get("loop_mode", "").strip().lower()
        return mode if mode in LOOP_MODES else None

    @property
    def group(self) -> int:
        """The group this region's voices belong to, for `off_by`."""
        return int(self.number("group", 0))

    @property
    def off_by(self) -> int:
        """The group whose notes cut this region's off, or 0 for none.

        A closed hi-hat silencing the open one is the usual case.
        """
        return int(self.number("off_by", 0))

    @property
    def chance(self) -> tuple[float, float]:
        """The share of presses this region takes, from `lorand`/`hirand`.

        Each press draws one number from 0 up to 1, and the region sounds
        if the number is in its range: the way an instrument picks between
        takes of the same note at random.
        """
        return self.number("lorand", 0.0), self.number("hirand", 1.0)

    @property
    def turn(self) -> tuple[int, int]:
        """`(seq_position, seq_length)`: which press in every so many is its.

        The other way of taking turns: in order, round robin.
        """
        length = max(1, int(self.number("seq_length", 1)))
        return max(1, int(self.number("seq_position", 1))), length

    @property
    def switch(self) -> int | None:
        """The keyswitch that must have been pressed last, from `sw_last`."""
        return self._key("sw_last", None) if "sw_last" in self.opcodes else None

    def velocity_curve(self) -> dict[int, float] | None:
        """Return the `amp_velcurve_N` points, or None if there are none.

        They replace the usual curve from velocity to loudness; the sampler
        draws straight lines between them, from silence at 0 and full at
        127 unless the points say otherwise.
        """
        points: dict[int, float] = {}
        for name, raw in self.opcodes.items():
            if not name.startswith("amp_velcurve_"):
                continue
            suffix = name[len("amp_velcurve_") :]
            if not suffix.isdigit() or not 0 <= int(suffix) <= MAX_VELOCITY:
                continue
            try:
                points[int(suffix)] = _number(raw)
            except (ValueError, OverflowError):
                continue
        return points or None

    def crossfade(self, note: int, velocity: int, cc_values: dict[int, int]) -> float:
        """Return the gain this region's crossfades leave it, 0 to 1.

        `xfin_*` fades a region in across a span of keys, velocities or a
        controller, `xfout_*` fades it out, and between them an instrument
        blends one layer into the next instead of stepping. Without this
        every layer would sound at full on top of the others.
        """
        gain = 1.0
        key_power = self.opcodes.get("xf_keycurve", "power") != "gain"
        vel_power = self.opcodes.get("xf_velcurve", "power") != "gain"
        cc_power = self.opcodes.get("xf_cccurve", "power") != "gain"
        for kind, value, power in (
            ("key", note, key_power),
            ("vel", velocity, vel_power),
        ):
            gain *= _fade(
                value,
                self._span(f"xfin_lo{kind}", f"xfin_hi{kind}", kind == "key"),
                self._span(f"xfout_lo{kind}", f"xfout_hi{kind}", kind == "key"),
                power,
            )
        fades_in = self._cc_spans("xfin_locc", "xfin_hicc")
        fades_out = self._cc_spans("xfout_locc", "xfout_hicc")
        for cc in fades_in.keys() | fades_out.keys():
            gain *= _fade(
                cc_values.get(cc, 0), fades_in.get(cc), fades_out.get(cc), cc_power
            )
        return gain

    def _span(self, low: str, high: str, keys: bool) -> tuple[float, float] | None:
        """Return one crossfade's two ends, or None if it has neither."""
        if low not in self.opcodes and high not in self.opcodes:
            return None
        if keys:
            return self._key(low, MIN_NOTE), self._key(high, MAX_NOTE)
        return self.number(low, MIN_VELOCITY), self.number(high, MAX_VELOCITY)

    def _cc_spans(self, low: str, high: str) -> dict[int, tuple[float, float]]:
        """Return {cc: (low, high)} for a crossfade written per controller."""
        spans: dict[int, list[float]] = {}
        for name, raw in self.opcodes.items():
            for prefix, index in ((low, 0), (high, 1)):
                suffix = name[len(prefix) :]
                if not name.startswith(prefix) or not suffix.isdigit():
                    continue
                try:
                    value = _number(raw)
                except (ValueError, OverflowError):
                    continue
                span = spans.setdefault(int(suffix), [MIN_VELOCITY, MAX_VELOCITY])
                span[index] = value
        return {cc: (span[0], span[1]) for cc, span in spans.items()}

    @property
    def offset(self) -> int:
        """How many frames into the sample playback starts."""
        return int(self.number("offset", 0))

    @property
    def ampeg_attack(self) -> float:
        """Attack time in seconds."""
        return self.number("ampeg_attack", 0.0)

    @property
    def ampeg_release(self) -> float:
        """Release time in seconds."""
        return self.number("ampeg_release", 0.0)

    @property
    def amp_veltrack(self) -> float:
        """How strongly velocity drives volume, as a percentage."""
        return self.number("amp_veltrack", 100.0)

    def matches(self, note: int, velocity: int, cc_values: dict[int, int]) -> bool:
        """Return whether this region should sound for a given key press."""
        if not self.lokey <= note <= self.hikey:
            return False
        if not self.lovel <= velocity <= self.hivel:
            return False
        if not self.sounds_on_key_down:
            return False
        end = self.end
        if end is not None and end < 0:
            return False
        return all(
            low <= cc_values.get(cc, 0) <= high
            for cc, (low, high) in self.cc_conditions().items()
        )

    def _key(self, name: str, default: int | None) -> int | None:
        raw = self.opcodes.get(name)
        if raw is None:
            return default
        try:
            return parse_key(raw)
        except SfzError:
            return default


@dataclass(frozen=True)
class Instrument:
    """A parsed SFZ file."""

    path: Path
    regions: list[Region]
    control: dict[str, str] = field(default_factory=dict)
    curves: dict[int, Curve] = field(default_factory=dict)
    #: The <global> opcodes, for settings that belong to the instrument as a
    #: whole rather than to any one region.
    globals: dict[str, str] = field(default_factory=dict)

    @property
    def name(self) -> str:
        """The instrument's name, taken from its filename."""
        return self.path.stem

    def sample_paths(self) -> list[Path]:
        """Every distinct sample this instrument can play, in first-use order."""
        seen = set()
        ordered = []
        for region in self.regions:
            if region.sample_path not in seen:
                seen.add(region.sample_path)
                ordered.append(region.sample_path)
        return ordered

    def release_control(self) -> tuple[int, float] | None:
        """Return the controller the instrument exposes as its Release, if any.

        Returns `(controller, seconds)`: which CC lengthens `ampeg_release`
        across the whole instrument, and by how much at full. Found from a
        global `ampeg_release_oncc*`; when several qualify, the one whose
        `label_cc*` says "release" wins, and the sustain pedal never does --
        its own release modulation is half-pedalling, not a control.
        """
        candidates: dict[int, float] = {}
        for name, raw in self.globals.items():
            match = _RELEASE_CC.match(name)
            if match is None:
                continue
            cc = int(match.group(1))
            if cc in (self.sustain_cc, DEFAULT_SUSTAIN_CC):
                continue
            try:
                candidates[cc] = _number(raw)
            except (ValueError, OverflowError):
                continue
        if not candidates:
            return None
        labelled = [
            cc
            for cc in candidates
            if "release" in self.control.get(f"label_cc{cc}", "").lower()
        ]
        cc = min(labelled or candidates)
        return cc, candidates[cc]

    def initial_cc(self) -> dict[int, int]:
        """Return starting controller values, from <control> set_cc/set_hdcc."""
        values: dict[int, int] = {}
        for name, raw in self.control.items():
            if name.startswith("set_hdcc"):
                suffix, scale = name[len("set_hdcc") :], MAX_VELOCITY
            elif name.startswith("set_cc"):
                suffix, scale = name[len("set_cc") :], 1
            else:
                continue
            if not suffix.isdigit():
                continue
            try:
                values[int(suffix)] = _clamp_cc(_number(raw) * scale)
            except (ValueError, OverflowError):
                continue
        return values

    @property
    def sustain_cc(self) -> int:
        """Which controller holds notes, per the `sustain_cc` opcode.

        Splendid Grand Piano sets this to 90 -- a controller nothing sends --
        precisely so that CC64 is free to drive release time instead. Reading
        the opcode rather than assuming 64 is what keeps the pedal from being
        applied twice.
        """
        try:
            return int(float(self.globals.get("sustain_cc", DEFAULT_SUSTAIN_CC)))
        except (ValueError, OverflowError):
            return DEFAULT_SUSTAIN_CC

    def curve(self, index: int) -> Curve:
        """Return a curve by index, falling back to a linear one."""
        return self.curves.get(index) or Curve.linear(index)

    def modulated(
        self,
        region: Region,
        name: str,
        default: float,
        cc_values: dict[int, int],
    ) -> float:
        """Return an opcode's value including whatever controllers modulate it.

        Each modulating controller contributes `depth * curve(cc)`, added to
        the plain opcode. This is how a region with no `ampeg_release` of its
        own still gets one from `ampeg_release_oncc72`.
        """
        total = region.number(name, default)
        for cc, (depth, curve_index) in region.cc_modulation(name).items():
            total += depth * self.curve(curve_index).value(cc_values.get(cc, 0))
        return total

    def regions_for(
        self, note: int, velocity: int, cc_values: dict[int, int]
    ) -> list[Region]:
        """Return every region that should sound for a key press.

        By key, velocity and controllers, which is everything a region can
        be asked on its own. Which keyswitch is on and whose turn it is are
        the sampler's to remember, and it narrows this list by them.
        """
        on_this_key = self._regions_by_note.get(note, ())
        return [r for r in on_this_key if r.matches(note, velocity, cc_values)]

    @cached_property
    def switch_keys(self) -> frozenset[int]:
        """The keys that choose an articulation rather than play a note.

        Everything in `sw_lokey`..`sw_hikey`, and every key some region
        waits for with `sw_last` whether or not it falls inside.
        """
        keys: set[int] = set()
        for region in self.regions:
            switch = region.switch
            if switch is not None:
                keys.add(switch)
            if "sw_lokey" in region.opcodes or "sw_hikey" in region.opcodes:
                low = region._key("sw_lokey", MIN_NOTE)
                high = region._key("sw_hikey", MAX_NOTE)
                # With neither end given the range would be every key.
                keys.update(range(max(MIN_NOTE, low), min(MAX_NOTE, high) + 1))
        return frozenset(keys)

    @cached_property
    def default_switch(self) -> int | None:
        """The keyswitch that is on before any has been pressed.

        `sw_default` where the instrument gives one. Where it does not, the
        lowest key any region waits for: strictly nothing should sound until
        a switch is pressed, but the switches are often below the bottom of
        an 88-key keyboard, and an instrument that cannot be made to sound
        is worse than one that opens on its first articulation.
        """
        waited_for = set()
        for region in self.regions:
            default = region._key("sw_default", None)
            if default is not None:
                return default
            if region.switch is not None:
                waited_for.add(region.switch)
        return min(waited_for, default=None)

    @cached_property
    def _regions_by_note(self) -> dict[int, list[Region]]:
        """The regions whose key range takes in each note, in file order.

        Worked out once, the first time a key is pressed. A big instrument
        has a couple of thousand regions and a key belongs to a few dozen
        of them, so asking every region about every press was most of what
        a press cost. Velocity and controllers are still asked each time.
        """
        by_note: dict[int, list[Region]] = {}
        for region in self.regions:
            low, high = max(MIN_NOTE, region.lokey), min(MAX_NOTE, region.hikey)
            for note in range(low, high + 1):
                by_note.setdefault(note, []).append(region)
        return by_note


def find_instruments(root: str | Path) -> list[Path]:
    """Return every instrument under a folder, shallowest and A-Z first.

    Every .sfz file, capitals or not, except the ones another .sfz file
    there pulls in with `#include`: a big library keeps its mappings in
    files named .sfz too, hundreds of them, and none is an instrument.
    """
    root = Path(root).expanduser()
    if not root.is_dir():
        return []
    found = [path for path in root.rglob("*.[sS][fF][zZ]") if path.is_file()]
    parts = _included_files(found, root)
    return sorted(
        (path for path in found if path not in parts),
        key=lambda p: (len(p.parts), str(p).lower()),
    )


def _included_files(candidates: list[Path], root: Path) -> set[Path]:
    """Return which of some .sfz files are only pieces of the others.

    Read as bytes and matched by name alone, with macros left unexpanded:
    this runs over every file in a library each time the list is drawn up.
    A path with a macro in it simply goes unrecognised and stays listed.
    """
    # Compared without resolving links, in lower case: an include is as
    # careless about capitals as a sample name.
    by_spelling = {_spelling(path): path for path in candidates}
    parts: set[Path] = set()
    for path in candidates:
        try:
            names = _INCLUDED.findall(path.read_bytes())
        except OSError:
            continue
        for raw in names:
            name = raw.decode("utf-8", errors="replace").replace("\\", "/")
            # Against the file's own folder, and against every folder above
            # it up to the root: an include is relative to the instrument
            # that started the chain, which may be any of those.
            folder = path.parent
            while True:
                target = by_spelling.get(_spelling(folder / name))
                if target is not None and target != path:
                    parts.add(target)
                if folder == root or folder == folder.parent:
                    break
                folder = folder.parent
    return parts


def _spelling(path: Path) -> str:
    """Return a path with its `..` steps taken and its capitals dropped."""
    parts: list[str] = []
    for part in path.parts:
        if part == ".." and parts and parts[-1] != "..":
            parts.pop()
        elif part != ".":
            parts.append(part)
    return "/".join(parts).lower()


def parse(path: str | Path) -> Instrument:
    """Read an SFZ file, following its includes, and return its regions."""
    path = Path(path).expanduser()
    if not path.is_file():
        raise SfzError(f"no SFZ file at {path}")

    files = _Files()
    missing: list[Path] = []
    lines = _preprocess(path, {}, (path,), files, missing)
    instrument = _build(lines, root=path.parent, path=path, files=files)
    if missing and not instrument.regions:
        # Something to play matters more than an include that is not there,
        # but with nothing to play the include is the reason, so say so.
        raise SfzError(f"{path.name} includes missing file {missing[0]}")
    return instrument


class _Files:
    r"""Finds files whose names an SFZ spells more loosely than the disk does.

    Most instruments were written on Windows, where `Samples\C4.WAV` opens
    `samples/c4.wav`. Anywhere else that is a missing file and a silent
    key, so a name that is not there as written is looked for again without
    regard to capitals, a folder at a time. Folder listings are kept, since
    an instrument asks for thousands of samples from a handful of folders.
    """

    def __init__(self) -> None:
        self._listings: dict[Path, dict[str, str]] = {}

    def find(self, path: Path, *, any_audio: bool = False) -> Path | None:
        """Return the file a path means, or None if there is no such file.

        With `any_audio`, a sample that is missing under the extension given
        is taken under another: `C4.wav` finds `C4.flac`.
        """
        if path.is_file():
            return path
        current = Path(path.anchor) if path.anchor else Path()
        parts = path.parts[1:] if path.anchor else path.parts
        for index, part in enumerate(parts):
            last = index == len(parts) - 1
            if part == ".." or (current / part).exists():
                current = current / part
                continue
            listing = self._listing(current)
            name = listing.get(part.lower())
            if name is None and last and any_audio:
                stem = Path(part).stem.lower()
                options = (listing.get(stem + ext) for ext in AUDIO_EXTENSIONS)
                name = next((option for option in options if option), None)
            if name is None:
                return None
            current = current / name
        return current if current.is_file() else None

    def _listing(self, folder: Path) -> dict[str, str]:
        """Return {name in lower case: name} for what a folder holds."""
        listing = self._listings.get(folder)
        if listing is None:
            try:
                names = sorted(entry.name for entry in folder.iterdir())
            except OSError:
                names = []
            listing = {}
            for name in names:
                listing.setdefault(name.lower(), name)
            self._listings[folder] = listing
        return listing


def _read(path: Path) -> str:
    """Read an SFZ file as text, whatever it was saved as.

    UTF-8 is the rule, but Windows editors leave a byte-order mark at the
    front -- which would otherwise glue itself to the first `#define` and
    lose it -- and now and then save the whole file as UTF-16.
    """
    data = path.read_bytes()
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    return data.decode("utf-8-sig", errors="replace")


def _preprocess(
    path: Path,
    defines: dict[str, str],
    chain: tuple[Path, ...],
    files: _Files,
    missing: list[Path],
) -> list[str]:
    """Expand macros and includes into a flat list of lines, in order.

    Macros are positional: a `#define` affects only the lines after it, which
    is what lets this library redefine `$DYN` before each `#include`.

    `chain` is the files being read, outermost first. An include is looked
    for beside the outermost -- the instrument itself, which is where the
    format says paths start -- and then beside the file that asked for it,
    since plenty are written that way round. One that is not there is noted
    in `missing` and skipped; one already in the chain would never end, and
    is skipped too.
    """
    if len(chain) > MAX_INCLUDE_DEPTH:
        raise SfzError(f"includes nested too deeply at {path}")
    try:
        text = _read(path)
    except OSError as error:
        raise SfzError(f"cannot read {path}: {error}") from error

    text = _BLOCK_COMMENT.sub(" ", text)
    text = _LINE_COMMENT.sub("", text)

    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue

        define = _DEFINE.match(line)
        if define is not None:
            defines[define.group(1)] = define.group(2).strip()
            continue

        line = _expand(line, defines)

        include = _INCLUDE.match(line)
        if include is not None:
            name = include.group(1).replace("\\", "/").strip()
            folders = dict.fromkeys((chain[0].parent, path.parent))
            found = (files.find(folder / name) for folder in folders)
            target = next((file for file in found if file is not None), None)
            if target is None:
                missing.append(chain[0].parent / name)
                continue
            target = target.resolve()
            if target not in chain:
                step = (*chain, target)
                lines.extend(_preprocess(target, defines, step, files, missing))
            continue

        lines.append(line)
    return lines


def _expand(text: str, defines: dict[str, str]) -> str:
    """Substitute `$MACRO` references until nothing changes."""
    if not defines or "$" not in text:
        return text

    def value(match: re.Match[str]) -> str:
        # The whole name if it is defined. If not, the longest defined name
        # it starts with: `$NOTE_01.wav` is `$NOTE` and then `_01.wav`, as
        # far as the players this format comes from are concerned.
        name = match.group(0)
        for length in range(len(name), 1, -1):
            if name[:length] in defines:
                return defines[name[:length]] + name[length:]
        return name

    for _ in range(MAX_MACRO_PASSES):
        expanded = _MACRO.sub(value, text)
        if expanded == text:
            break
        text = expanded
    return text


def _build(lines: list[str], root: Path, path: Path, files: "_Files") -> Instrument:
    """Turn preprocessed lines into regions, applying the header hierarchy."""
    control: dict[str, str] = {}
    curves: dict[int, Curve] = {}
    levels: dict[str, dict[str, str]] = {name: {} for name in HIERARCHY_HEADERS}
    regions: list[Region] = []

    section = "control"
    current: dict[str, str] = control
    samples: dict[tuple[str, str], Path] = {}

    def finish() -> None:
        """Close the open <region> or <curve>, if there is one."""
        if section == "region":
            merged = {}
            for name in HIERARCHY_HEADERS:
                merged.update(levels[name])
            merged.update(current)
            sample = merged.get("sample")
            if sample:
                _shift_keys(merged, control)
                # Looked up once per name: a thousand regions share a few
                # hundred samples, and finding one may mean listing folders.
                where = (control.get("default_path", ""), sample)
                if where not in samples:
                    samples[where] = _resolve_sample(sample, control, root, files)
                regions.append(Region(opcodes=merged, sample_path=samples[where]))
        elif section == "curve":
            curve = Curve.from_opcodes(current)
            curves[curve.index] = curve

    for line in lines:
        for token in _TOKEN.finditer(line):
            header = token.group("header")
            if header is not None:
                finish()
                header = header.lower()
                section = header
                if header == "control":
                    current = control
                elif header in HIERARCHY_HEADERS:
                    # A new level resets the levels beneath it.
                    reset = HIERARCHY_HEADERS[HIERARCHY_HEADERS.index(header) :]
                    for name in reset:
                        levels[name] = {}
                    current = levels[header]
                else:
                    current = {}
                continue

            key = token.group("key")
            if key is not None:
                key = key.lower()
                current[OPCODE_ALIASES.get(key, key)] = token.group("value").strip()

    finish()
    return Instrument(
        path=path,
        regions=regions,
        control=control,
        curves=curves,
        globals=dict(levels["global"]),
    )


def _resolve_sample(
    sample: str, control: dict[str, str], root: Path, files: _Files
) -> Path:
    """Resolve a `sample` opcode against `default_path` and the SFZ's folder.

    `default_path` is strictly a prefix, glued straight on -- it may end
    part-way through a file name -- but it is as often written as a folder
    with its last slash left off, so both readings are tried. A sample that
    cannot be found either way keeps the folder reading, as a path to report.
    """
    default_path = control.get("default_path", "").replace("\\", "/").strip()
    relative = sample.replace("\\", "/").strip()
    as_folder = (root / default_path / relative) if default_path else (root / relative)
    readings = [root / (default_path + relative), as_folder]
    for reading in dict.fromkeys(readings):
        found = files.find(reading, any_audio=True)
        if found is not None:
            return found
    return as_folder


def _shift_keys(opcodes: dict[str, str], control: dict[str, str]) -> None:
    """Move a region's keys by the `<control>` note and octave offsets.

    Written back as numbers, so everything that reads a key afterwards
    reads the shifted one. A value that is not a key -- there is
    `pitch_keycenter=sample` -- is left as it was.
    """
    try:
        shift = int(float(control.get("note_offset", 0)))
        shift += 12 * int(float(control.get("octave_offset", 0)))
    except (ValueError, OverflowError):
        return
    if not shift:
        return
    for name in KEY_OPCODES:
        raw = opcodes.get(name)
        if raw is None:
            continue
        try:
            opcodes[name] = str(parse_key(raw) + shift)
        except SfzError:
            continue


def _fade(
    value: float,
    fade_in: tuple[float, float] | None,
    fade_out: tuple[float, float] | None,
    power: bool,
) -> float:
    """Return one crossfade's gain at a value, 0 to 1.

    Silent below where a fade-in starts and above where a fade-out ends,
    and in between along an equal-power curve, or a straight line where the
    instrument asks for `gain`.
    """
    gain = 1.0
    if fade_in is not None:
        low, high = fade_in
        if value < low:
            return 0.0
        if value < high:
            gain *= (value - low) / (high - low)
    if fade_out is not None:
        low, high = fade_out
        if value > high:
            return 0.0
        if value > low:
            gain *= (high - value) / (high - low)
    return math.sqrt(gain) if power else gain


def _number(raw: str) -> float:
    """Read a number from the file's text, or raise ValueError.

    "inf" and "nan" are numbers to `float` and to nothing that is then done
    with them: a release time, a gain, a count of frames. One such value in
    one opcode would otherwise surface as an error on a key press.
    """
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"not a usable number: {raw!r}")
    return value


def _interpolate(points: dict[int, float]) -> tuple[float, ...]:
    """Expand sparse curve points into a full 128-entry table.

    Values between two defined points are interpolated linearly; beyond the
    outermost points the nearest one extends outward.
    """
    if not points:
        return Curve.linear().table
    defined = sorted(points)
    table = []
    for cc in range(CC_RANGE):
        if cc <= defined[0]:
            table.append(points[defined[0]])
            continue
        if cc >= defined[-1]:
            table.append(points[defined[-1]])
            continue
        after = next(point for point in defined if point >= cc)
        before = max(point for point in defined if point <= cc)
        if after == before:
            table.append(points[after])
            continue
        weight = (cc - before) / (after - before)
        table.append(points[before] * (1.0 - weight) + points[after] * weight)
    return tuple(table)


def _clamp_cc(value: float) -> int:
    return max(MIN_VELOCITY, min(MAX_VELOCITY, round(value)))
