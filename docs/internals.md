# How PianoPlayer is made

What is under the windows: the sampler, the effects, and what each file is.
What the app does from the player's side is in [instructions.md](instructions.md).

* [How it works](#how-it-works) -- the windows, the keyboard, the note lane
* [Sound](#sound) -- the SFZ parser, the sampler and every effect
* [Layout](#layout) -- what each file is
* [Tests](#tests) -- what the less obvious ones measure

## How it works

The browser lists MIDI **inputs** only. Selecting one opens a `PlayerWindow`
for that device, with a gear button in the top right that opens the settings
window; **File → Settings…** in the browser opens the same window. With no
device connected the list's one line can be clicked instead: it opens the
same window with no port behind it (`midi.NO_DEVICE`) and the typing
keyboard switched on, to be played from the computer's keys and the mouse.
Settings
apply live and are remembered between runs via `QSettings`. Piano roll
changes made from the browser's copy reach every open piano window, except
that each keeps the key range it detected for its device.

The keyboard sizes itself to the device: a key count in the port name
("Launchkey ... 61") picks that keyboard's real range, and anything
unrecognised falls back to the saved settings. The keys can be played
with the mouse too: a press is a finger on the keyboard, so dragging it
across the keys lets each go as the next is reached, and dragging it off
the keys lets go altogether. Qt sends move events only while a button is
down, and the key under the cursor is found by dividing by the white-key
width and checking at most the two black keys that could overlap, so a drag
costs a few arithmetic steps per event and no key is searched.

Above the keys is the note
lane: press a key and a bar in the held-key colour rises out of it, growing
for as long as the key is down, then lifts off and climbs out of the top.
Black keys' bars are narrow and a shade darker, like the keys.

The **Note lane** tab in the settings window has everything about it,
each applying live and remembered between runs (`NoteLaneSettings`, under
`note_lane/` in `QSettings`):

* **Show the note lane** -- off, the keyboard has the window to itself.
* **Bars move** -- rise from the keys and climb away (the default), or fall
  from the top and land on them.
* **Speed** -- 20 to 600 pixels per second. Slower keeps more of what you
  played in view; faster stretches short notes out.
* **Bar color** -- the held-key colour by default, so the two always agree,
  or a colour of the lane's own. **Background** is the lane's own colour.
* **Gap between bars** -- 0 to 8 px between neighbours, so a chord reads as
  separate notes; 0 lets them touch.
* **Shade bars by how hard the key was hit** -- soft notes fainter, in four
  steps, blended opaquely so each step is still a single plain fill.
* **Fade bars out as they leave** -- one gradient over the far third of the
  lane, rather than cutting bars off at the edge.
* **Rule a line every second** -- faint lines that travel with the bars a
  second apart, so a bar's length can be read as time held.
* **Write note names on bars** -- the name the key sounded when struck,
  where the bar is wide and long enough for it.

The lane is built to cost nothing when nothing is playing and next to
nothing when something is. It listens to the keyboard widget's `note_lit`
and `note_dimmed` rather than to the port, so MIDI, typed and clicked notes
all reach it the same way. Each bar is a note, a column, a velocity step and
two timestamps; its rectangle is worked out from the clock at paint time, so
no pixels are stored or shifted between frames. A frame is one background
fill and one `drawRects` call per colour in use -- two by default, eight
with velocity shading -- plus at most one draw call per extra that is on.
Its 60 Hz timer starts on the first note, stops once the last bar has
scrolled off, and is paused while the lane is hidden or switched off.

## Sound

`sfz.py` parses the instrument, `sound.py` plays it. Neither imports Qt, so
both can be tested by rendering to a buffer with no audio device present.

The parser is lossless: every opcode is kept as text on the region that owns
it, and the typed properties on `Region` are a convenience layer over that
dictionary. Supporting a new opcode means reading one, not changing the
parser. It handles `#define` macros, `#include`, comments, the
`<control>`/`<global>`/`<master>`/`<group>`/`<region>` hierarchy, and values
containing spaces (`sample=FF B-1.flac`).

It is forgiving where instruments are careless, since most were written on
Windows for one particular player. A sample or include is found whatever
its capitals and slashes, and a sample under another audio extension if the
library was re-encoded after the SFZ was written. Includes are looked for
from the instrument's own folder first -- where the format says paths
start, however deep the file asking is -- and then beside the file that
asks. An include that is not there costs only what was in it. Opcode names
are read in any case, the SFZ v1 spellings (`loopmode`, `offby`) are taken
as the current ones, and a byte-order mark or a UTF-16 file is read as
text. An SFZ none of whose samples can be found is refused with a message
naming the first, rather than opened silent.

The sampler implements:

* **which regions sound** -- `key` and the key ranges, velocity layers,
  `locc`/`hicc` gating, round robin (`seq_length`/`seq_position`), random
  takes (`lorand`/`hirand`), keyswitches (`sw_last`, `sw_default`) and
  crossfades between layers (`xfin_*`/`xfout_*` over keys, velocities and
  controllers);
* **pitch** -- `pitch_keycenter`, `pitch_keytrack`, `transpose`, `tune`, and
  `note_offset`/`octave_offset`;
* **level** -- `volume` with its group, master and global forms,
  `amplitude`, `amp_veltrack`, `amp_velcurve_N`, `amp_keytrack`, `pan`;
* **the sample** -- `offset`, `end`, and loops: `loop_mode` with
  `loop_start`/`loop_end`, or the loop a WAV file carries in its own `smpl`
  chunk. `one_shot` is what makes a drum kit playable: the hit plays out
  whatever its key does, and striking it again does not cut it short;
* **the envelope** -- `ampeg_attack`, `ampeg_hold`, `ampeg_decay`,
  `ampeg_sustain`, and `ampeg_release` with its CC modulation and curves,
  `ampeg_release_shape` and `ampeg_dynamic`;
* **cutting off** -- `group`/`off_by` with `off_mode`/`off_time`, the closed
  hi-hat that silences the open one; and `sustain_cc`.

A controller that shapes a note -- its envelope times, a crossfade -- is
read once, as the note starts; only release time follows a controller
through a note. ARIA's stand-ins for the note itself are understood there
too: the bundled piano shortens its decay up the keyboard with
`ampeg_decay_oncc133`, which is the key number.

Not yet: filters, LFOs, pitch and filter envelopes, controllers on volume
and pan, generated samples (`sample=*sine`), and regions set off by anything
but a key going down (`trigger=release`, `on_locc`), which are left silent
rather than sounded on the press. None of these stops an instrument
playing; they are what it will be missing.

With no keyswitch pressed yet, the one on is `sw_default`, or failing that
the lowest any region waits for. Strictly nothing should sound until one is
pressed, but the switches are often below the bottom of an 88-key keyboard.

The **Release** knob is fitted to the instrument by `release_spec_for`. An
SFZ that exposes release on a controller -- a global `ampeg_release_oncc*`,
preferring one whose `label_cc*` says "release" and never the sustain pedal's
own half-pedalling term -- gets that controller driven, so its own curves and
per-region release times stay in charge; the knob's default is where the SFZ
rests the controller (`set_hdcc*`) and its readout is in time, because the
span is exact: the bundled piano's `ampeg_release_oncc72=2` over two seconds
gives the familiar 700 ms at 35%. An SFZ with no such controller gets a floor
on release time instead, the way Attack works, from 0 to four seconds. The
readout is for the damped part of the keyboard with the pedal up -- the
pedal adds its own, and undamped strings obey neither. A test renders the
bundled instrument and pins the readout to what it actually does.

### Release and the sustain pedal

An opcode's value is resolved through `Instrument.modulated`, which adds each
`_oncc` / `cc` contribution shaped by its `<curve>`. That matters most for
release: the middle of this keyboard carries no plain `ampeg_release` at all
and gets its ~0.69 s entirely from `ampeg_release_oncc72=2` with the
instrument's Release control preset to 0.35. Reading only the plain opcode
cut every note off in 60 ms.

The release follows `ampeg_release_shape=-6` — an exponential that starts at
exactly 1 and reaches exactly 0, so it is continuous where the note was and
truly silent at the end. A linear fade sounds like a cut; a damper bites and
then trails off.

`Voice` tracks a release *phase* rather than a level. That is what makes
`ampeg_dynamic=1` work: when the pedal moves mid-release, only the speed the
phase advances changes, so the level never jumps.

This library sets `sustain_cc=90`, deliberately routing note-holding to a
controller nothing sends, and implements the pedal purely as release time —
`ampeg_releasecc64=15` shaped by curve 11, giving 0.69 s with the pedal up,
5.19 s at half pedal and 15.69 s down. Note-holding is still implemented
generically and keyed off `sustain_cc`, so an instrument that does not
reroute it behaves normally; adding a CC64 hold *on top* for this instrument
would sustain twice and the notes would never die.

CC64 also unmutes the string-resonance group (`locc64=65`). Region gates are
evaluated at note-on, as in sforzando, so pressing the pedal after a note
does not retro-add resonance to it.

Releasing voices are not subject to `max_voices`, so a pedalled passage is
capped separately: past `RELEASE_VOICE_MULTIPLIER` times the polyphony limit
the oldest tails are faded out quickly.

Two decisions worth knowing:

* **Velocity drives gain via the plain SFZ default of `amp_veltrack=100`,
  ignoring its CC modulation** — the one opcode that deliberately bypasses
  `Instrument.modulated`. Splendid Grand Piano sets
  `amp_veltrack_oncc99=-100` with CC99 initialised to full, which cancels
  velocity tracking outright -- but its layers are all peak-normalised to
  roughly equal RMS, so they encode timbre, not loudness. Honouring the
  offset gives a piano whose dynamics do nothing.
* **The output is soft-limited rather than clipped.** A single note peaks
  near 0.25 while sixteen fortissimo notes sum past 1.5, so no fixed master
  gain serves both. Everything below 0.7 passes through untouched.

Threading: choosing regions, decoding samples and building voices all happen
on the thread that calls `note_on`. The audio callback only mixes voices that
are already prepared, handed over through a deque -- it never allocates a
sample, takes a lock, or touches the filesystem. If it raises anyway, it
plays a block of silence and reports once, because PortAudio would otherwise
kill the stream and leave the piano mute for the rest of the session.

**Latency.** The stream asks PortAudio for its *low* latency preset: the
default is the high one, which on a typical desktop is thirty-odd
milliseconds of buffering against under ten. The MIDI port is not polled:
it says when a message has arrived, and the window drains it as soon as its
event loop comes round, a fraction of a millisecond later -- where a timer
would add up to a whole interval on top of the audio buffer's latency, and
wake the app hundreds of times a second to find nothing.
The block stays at 512 frames (11.6 ms): a busy pedalled passage with every
effect on costs about 30% of that budget, and halving the block does not
halve the cost -- the per-voice numpy overhead is fixed -- so 256 would run
too close to the edge on a slower machine. A voice at its sample's own rate
is a plain slice rather than an interpolation, which is most keys and about
half the cost. If the device refuses 44.1 kHz the sampler is rebuilt at the
rate the device prefers; samples are resampled on the way out, so the pitch
does not change.

Controller messages re-time only the voices whose release actually depends
on that controller. Every voice re-reading its release on every CC was
costing most of a block when a mod wheel swept with the pedal down.

**Reverb** is a Schroeder reverb in the Freeverb arrangement, in
`reverb.py`: eight parallel comb filters into four series allpasses, with the
two channels on slightly different delay lengths so the result is wide. It is
applied to the mix before the limiter, so the limiter sees the real peak.

Two departures from Freeverb, both so the block can be computed with numpy
instead of a per-sample Python loop: comb damping is a one-zero FIR rather
than a one-pole IIR, and each filter takes a block in runs that stop where
its delay line wraps, so a run is a plain slice and no filter reads a sample
it is writing. Output is identical at every block size, and it costs about
2% of one core.

**Idle.** With no voice sounding, the sampler asks four times a second
whether the effects have rung out -- below -140 dB inside the reverb, the
echo, the chorus and the tone filter. Once they have, their lines are
cleared and every block is plain silence until the next event arrives, so a
piano left open with nothing playing costs next to nothing.

The reverb knob **adds** reverb rather than crossfading to it,
so turning it up does not make the piano quieter. At 100% the added wet
signal is roughly the dry signal's own level. 0 is a bit-exact bypass.

Reverb, chorus and delay all read as a percentage of "as much as this effect
normally gives you", and all three turn to **200%**, where the wet signal is
louder than the piano it came from. That is past sounding good and reachable
on purpose; the limiter is what stops it from clipping.

**Tone** is a tilt control, in `tone.py`. A linear-phase FIR splits the
signal into a low and a high band around an 800 Hz pivot and recombines them
with opposite gains, so the knob leans the spectrum one way or the other
instead of cutting a corner out of it: at full tilt, about -12 dB below
100 Hz through flat near 600 Hz to +12 dB from 1.6 kHz up. At the centre both
gains are exactly 1 and the bands sum back to the input. It is an FIR for the
same reason the reverb's damping is -- a one-pole IIR would have to run a
sample at a time in Python -- and the price is a fixed 0.7 ms of delay, which
does not change as the knob moves, so a turn can never jump the signal in
time.

**Delay** is in `delay.py`: a third-of-a-second echo with each channel's
line fed the other one's output, so a repeat crosses over every lap. What
goes into it is the mono sum, and only into the left line -- feeding both
would leave the two lines identical for anything played up the middle, and
identical lines cannot bounce. The dry signal keeps whatever stereo it
arrived with while the repeats walk left, right, left as they die away.
Feedback is recursive, but a lap is a third of a second against a block of a
hundredth, so like the reverb's combs a whole block comes out of the line,
gets mixed, and goes back in one numpy call. The lines keep running at mix
0, where adding an echo scaled by zero is still an exact bypass, so turning
the knob down lets the repeats already in flight die rather than cutting
them off.

**Saturate** drives the signal into `tanh`, the curve every amplifier bends
along before it runs out of room, and scales it back down. Quiet passages
come up, loud ones round over, and both pick up the harmonics that read as
warmth. The scaling is measured at `PIVOT_LEVEL` -- roughly where a loud
chord out of this instrument spends its time -- rather than at full scale,
so the knob changes the character without changing how loud the piano is: a
fortissimo chord's peak falls from 0.77 to 0.22 across the knob's travel
while its RMS stays put. It sits first in the chain, on the voices' own
level, because it is the one stage that cares how hard it is hit; putting it
before the volume keeps that knob a clean level control rather than a second
drive.

**Volume** scales the mix on its way *into* the reverb, so turning down
quietens the room along with the piano instead of leaving a wet ghost behind.
The knob's percentage is squared to get the gain, because a straight
percentage spends most of the dial in the top few decibels where the ear
hears least; 100% is unity and 200% spends the 12 dB of headroom that
`master_gain_db` holds back, leaving the peaks to the limiter.

**Tune** pulls the whole instrument up to a quarter tone either way, by
scaling the rate every voice reads its sample at. Notes already sounding are
retuned too -- the step only decides how fast the position advances from
here, so a held chord bends rather than clicks.

**Octave** transposes by whole octaves, so a 49-key controller can still
reach the ends of the piano. It picks the samples recorded for the key being
sounded rather than stretching the pressed key's, because an octave of
resampling sounds like a tape machine. Voices stay filed under the key that
was pressed, so lifting it releases them however far the knob has moved in
between.

The keys stay where they are -- moving them would move the one the player's
hand is on -- but the C labels and the status bar follow the shift, so they
name the note that will actually sound. `midi.transpose` works the shift out
for both the roll and the sampler, so the two cannot drift apart, and a key
the shift pushes past the end of MIDI is left unlabelled rather than named
after the note it clamps to: there is nothing left for it to sound.

**Attack** is a floor on how long a note takes to arrive, not a setting: at 0
every region keeps its own `ampeg_attack`, which on this piano is half a
millisecond, and turning it up makes notes swell in instead. It applies to
notes started from then on -- a note already sounding has finished arriving.

**Chorus** is in `chorus.py`: a copy of the signal read back about 18 ms
late, from a distance that wanders by 6 ms at 0.45 Hz. A delay that is
getting longer or shorter plays its copy slower or faster, so the copy is
slightly detuned, and adding it back gives the small pitch and timing
disagreements of two instruments on the same part. The two channels run the
wander a quarter cycle apart, so it is heard as width rather than as one
wobble in the middle. Like the reverb it is a delay line read by indexing --
one numpy call, no per-sample Python loop -- and it keeps being fed while
bypassed, so turning the knob up starts from what was just played rather
than from stale audio. 0 is a bit-exact bypass.

The **minimum velocity** setting is a floor, not a gate: a press softer than
it plays *at* it rather than being dropped, so a light touch still sounds
instead of arriving at -70 dBFS. It applies before the velocity layer is
chosen, so a floored press plays the layer it sounds like. A `note_on` with
velocity 0 is a release per MIDI and is never floored. 1 disables it.

`EngineConfig` holds everything tunable (sample rate, block size, polyphony,
master gain, the velocity floor, the starting volume, tone, tuning, chorus,
delay, saturation, attack and transposition, and
whether to preload), so a settings screen can build a new
config and hand it to a fresh engine. Preloading all 226 samples costs about
1.5 s and 500 MB; setting `preload=False` decodes each sample on first use
instead.

**Memory.** The **Sound** tab of the settings window chooses how the samples
are kept, and changing it loads the instrument again:

- **Fully in RAM** decodes everything at load and holds it as float, exactly
  as recorded. The most memory, and nothing to wait for.
- **Downscale** holds the samples as 24-, 16- or 8-bit integers instead:
  three quarters, a half or a quarter of the memory. 24 bits loses nothing
  from a 24-bit instrument, but has no type of its own: it is three bytes
  packed end to end and unpacked a block at a time as it is played, which
  costs each sounding note about half as much again. 16 bits is exact for a
  16-bit instrument and on a 24-bit one loses only what is far below
  hearing; 8 bits hisses under quiet notes. Only those depths are offered
  because memory comes in whole bytes -- a 12-bit sample would still take a
  16-bit slot. The scale that brings an integer back to a float rides along
  in each voice's gain, so 16 and 8 bits cost the mix nothing.
- **Decode on first use** loads nothing up front, so memory grows only with
  the keys and velocity layers actually played. The first strike of each
  may hesitate while its file is read.

## Layout

```
src/pianoplayer/
├── __main__.py       # python -m pianoplayer
├── app.py            # QApplication setup / entry point
├── loader.py         # finding, remembering and loading instruments; the catalog
├── midi.py           # MIDI backend: discovery, live input, note helpers
├── resources.py      # where bundled files are, from source or packaged
├── sfz.py            # SFZ instrument parser
├── sound.py          # the sampler: samples, voices, mixing, audio output
├── reverb.py         # Schroeder/Freeverb reverb
├── chorus.py         # stereo chorus: a delay whose length wanders
├── delay.py          # ping-pong echo
├── saturation.py     # the tanh curve an amplifier bends along
├── tone.py           # the tilt tone control
├── knob.py           # reusable rotary knob widget and panel
├── knob_window.py    # the knob values window: exact numbers, limits and guidance
├── presets.py        # named knob presets: saving, listing, loading
├── toolbar.py        # reusable button bar: specs, icons, remembered toggles
├── shortcuts.py      # the table of keyboard shortcuts, and what the user has set
├── typing_keyboard.py # playing from the typing keyboard
├── ui.py             # the device browser window
├── player_window.py  # one window per device: live piano roll, buttons, knobs
├── piano_roll.py     # the keyboard widget itself
├── note_lane.py      # the lane above it, where held notes rise as bars
├── recorder.py       # the Record MIDI button's other half, the clip loop, a MIDI file writer
├── metronome.py      # the metronome's click, counted in samples on the audio thread
├── metronome_window.py # the tempo window: BPM, recording options, the pendulum
├── playback.py       # the Play MIDI button's: a MIDI file reader and a clock
├── playback_bar.py   # pause, seek bar and time readout for the file playing
└── settings.py       # settings: value objects, persistence, the settings dialog
```

## Tests

`tests/test_envelope.py` renders a `Voice` whose sample data is all ones, so
the output *is* the envelope — that is how the release shape, its continuity
across a retime, and its independence from block size are checked. It needs
no instrument. `tests/test_release.py` measures real audio from the bundled
piano and skips itself if `Assets/Samples` is absent.
`tests/test_instrument_catalog.py` builds a small library in a temporary
folder and checks the catalog and the selector against it, on Qt's offscreen
platform.
`tests/test_other_instruments.py` writes out small instruments that are not
pianos -- a drum kit, a looped organ, a library laid out the way Windows
allows -- and checks each plays as its SFZ says, with a sine for a sample
where it is the seam of a loop being measured.
`tests/test_typing_keyboard.py` checks the typing keyboard's map on every
layout, which notes it holds and lets go of, and what a `ButtonBar`
remembers and reports.
