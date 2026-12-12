# Using PianoPlayer

Everything the app does, a section for each part of it. How it is built is
in [internals.md](internals.md); the short version of both is the
[README](../README.md).

* [Instruments](#instruments) -- the bundled piano, and adding any other SFZ
* [The typing keyboard](#the-typing-keyboard)
* [The wheels](#the-wheels) -- pitch bend, the mod wheel, other controllers
* [Knobs](#knobs) -- and presets, exact values and ranges
* [Buttons](#buttons) -- and changing their shortcuts
* [Recording](#recording)
* [Tempo and the metronome](#tempo-and-the-metronome)
* [Playing a MIDI file](#playing-a-midi-file)

## Instruments

PianoPlayer is a front for SFZ instruments, not a piano of its own: it
plays whatever SFZ it is pointed at. One ships with it, so that it sounds
the moment it is opened -- Splendid Grand Piano, which is in the public
domain -- and it is the only one that does. Any other is added by folder
or opened by hand, as below, and is treated no differently.

The one that will play is, in order: the path on the command line
(`pianoplayer path/to.sfz`), the one chosen last time if it still exists,
and finally the first `.sfz` shipped under `Assets/Samples/`.

**Nothing is loaded at startup.** The device browser opens at once, with an
**Instrument** selector above the device list offering every instrument the
catalog knows. Until a keyboard is opened the selector only notes the
choice; opening the first keyboard is what loads it, behind the usual
progress bar, and from then on picking another swaps it in straight away.
An instrument that will not load is said once and the keyboard opens
silent, rather than not opening.

The **Instrument** tab of the settings window is where you
switch. Its selector lists every instrument the catalog knows, in three
sections:

* **Bundled** -- every `.sfz` under `Assets/Samples/`, headed by library
  folder and labelled by the path beneath it, so a library with several
  variants reads apart without repeating its name, with the startup
  fallback marked *(default)*. As shipped that is Splendid Grand Piano
  alone; run from source, a library dropped into that folder joins it.
* **Search folders** -- every `.sfz`, however deep, under the folders added
  with **Add folder…** (a folder can be removed again with **Remove**; a
  folder that has gone missing is greyed, not dropped). The bundled folder
  heads that list too, marked *Bundled*, and cannot be removed. **Open
  folder** shows the selected folder in the file manager, to put
  instruments in it. A file that another
  `.sfz` there pulls in with `#include` is a piece of an instrument, not
  one, and is left out: a big drum library keeps hundreds of those.
* **Opened recently** -- the last ten files opened by hand through
  **Browse…**, **File → Open Instrument…** or the command line, so an
  instrument found once can be found again. Files under a searched folder
  are not recorded here; the scan finds those already.

**Refresh** rescans the folders for instruments added since. A loaded file
the scan cannot find is still shown, under *Loaded from elsewhere*. The
status line under the selector says how many were found and the full path
of the one playing. **File → Use Bundled Instrument** goes back to the
default. **File → Settings…** opens the same window from the device
browser, so the instrument can be changed with no MIDI device attached.

Picking an instrument swaps it under every open piano window: each window is
moved to the new engine before the old one is stopped, so nothing is left
pointing at a dead engine. The new engine starts from the saved sound
settings (`SoundSettings.engine_config`), so the velocity floor survives
the swap. A failure changes nothing and says why, and the selector snaps
back to what is actually playing -- the dialog never loads anything itself.
It emits `instrument_chosen`, the engine's owner (`MainWindow`) loads, and
`set_instrument` tells every open dialog what is now true.

Nothing outside `loader.py` knows where instruments live -- `catalog()`,
`search_folders()` and `recent_instruments()` are the whole of it -- and
nothing at all assumes the bundled piano. The one knob that has to know
about the instrument -- Release -- fits itself to whatever is loaded (see
[Sound](internals.md#sound)).

## The typing keyboard

The **Keyboard** button (Ctrl+K) turns the computer's own keyboard
into a piano; nothing extra is drawn, and the notes it plays light up on the
piano roll. The four rows read like text: from the `1` key along
to `=`, then `q` to `]`, `a` to `'`, and `z` to `/`, each key one semitone
higher than the last. `1` is the lowest note (C2) and `/` the highest
(G#5); the two upper rows are each exactly an octave, so `1` and `q` are
both a C, and the `a` row starts on middle C.

Held keys that the window loses -- because focus
moved, or the button was turned off -- are let go of at once, so nothing
is left ringing. Ctrl, Alt and Meta combinations are left to be shortcuts,
and the key's own repeat is ignored, so a held key sounds once. Whether the
typing keyboard is on is remembered between runs.

### Other layouts

The key map follows the layout chosen under **Typing keyboard**
in Settings: QWERTY, AZERTY, QWERTZ, Dvorak, Colemak or Workman. Keys are
matched by the character the system reports, so on any of them the key
under a finger plays the right note, and every position plays the
same note it does on QWERTY -- the first key of the home row is middle C
whichever letter is printed on it. A dead key (the `^` on a French
keyboard, the acute accent on a German one) keeps its
place in the run, so that one note is out of reach and everything else
stays where it was.

A layout is a `KeyboardLayout` in `typing_keyboard.py`, and only three
things have to be given: a key it is saved under, a name, and the rows of
unshifted characters as the keyboard prints them, with a space for a dead
key. Everything else has a default and is there to be overridden:

```python
register_layout(KeyboardLayout(
    "ortho", "Ortholinear",
    rows=("1234567890", "qwertyuiop", "asdfghjkl;", "zxcvbnm,./"),
    base_note=48,                   # first key plays C3; C2 otherwise
    mapper=chromatic_run,           # how notes are dealt to keys
    key_codes={"§": Qt.Key.Key_section},  # a key Qt reports unusually
))
```

`base_note` moves the whole run. `mapper` is any
function from the rows and the base note to a character-to-note map, so a
layout that wants white notes on one row and black on the row above is a
different mapper, nothing more. `key_codes` covers a character
whose Qt key code is not its own code point, which is the rule for
everything else.

Layouts live in a registry: `register_layout` adds one from any module,
`layouts()` lists them in the order added, and `layout_named` looks one up
by its saved key, falling back to QWERTY for a key that no longer exists.
The settings dialog, the saved setting and the window all go through the
registry, so a layout registered anywhere before the window opens is on
offer everywhere.

## The wheels

Both wheels on the keyboard are live.

**Pitch bend** reaches two semitones either way, the range keyboards ship
with. It goes through the same path the Tune knob does -- the two are added
up as one distance from concert pitch and applied once -- so notes already
sounding bend under your hand rather than only the next ones.

The wheel shows on the **Pitch** knob, which can also be turned by hand to
set a bend that stays. The wheel reaches as far as that knob's range, so
widening the range widens the wheel. What the wheel does to the knob is
chosen under *Settings > Knobs*: it either bends from wherever the knob is
set and springs back to it -- reaching past the end of the dial if it has
to -- or takes the knob over and springs back to no bend at all. The same
tab sets every knob's range, as the knob values window does.

**The mod wheel** is not wired to anything in particular. Right-click any
knob and check *Follow the mod wheel*, and that knob answers to it; map as
many as you like. Which knobs are mapped is remembered between runs, and a
mapped knob carries a dot beside its label.

A mapped knob then has two positions. Where it is *set* is what dragging
changes and what persists; where the *wheel* has pushed it is what it
drives. The middle of the wheel means exactly what the knob says, and either
side of it reaches for one end of that knob's travel -- up towards the
maximum, down towards the minimum -- so one wheel can open a knob up or shut
it off. Turning a knob while the wheel is off centre moves what it will fall
back to, and a faint tick on the dial shows where the knob itself is set
under whatever the wheel is doing.

The wheel reaches those ends before its own travel runs out
(`MOD_WHEEL_SENSITIVITY`, 2 by default), so a quarter turn either way is
already the full range and a small nudge is audible. A mod wheel stays where
it is put rather than springing back, so its middle is a place to rest it,
not one it returns to on its own.

CC1 is still forwarded to the sampler as a plain controller either way, so
an instrument that wants the mod wheel for itself still gets it.

**Any other controller** can drive any knob. Right-click a knob, choose
*Learn a controller from the keyboard*, and move a slider or knob on the
keyboard: the first controller message that arrives is mapped, and the knob
moves to it at once. Unlike the mod wheel, which pushes a knob around where
it is set, a learned controller *is* the knob -- bottom of the slider is the
minimum, top is the maximum -- so the hardware and the picture always agree.
One knob listens at a time, the mapping is remembered between runs, a mapped
knob carries a ring beside its label (the mod wheel's dot is filled), and its
tooltip names the controller. The menu offers to stop following it.

## Knobs

Knobs are declarative. `knob.py` owns the painting, dragging, wheel and
keyboard handling, the value readout and persistence; a knob is described by
a `KnobSpec` and wired up by one entry saying what it drives. Both tables
live at the top of `player_window.py`:

```python
KNOB_SPECS = [
    KnobSpec("reverb", "Reverb", default=25, zero_text="off",
             settings_key="sound/reverb_percent"),
    KnobSpec("tune", "Tune", minimum=-50, maximum=50, default=0, origin=0,
             formatter=_format_cents, settings_key="sound/tune_cents"),
]

KNOB_APPLIERS = {
    "reverb": lambda engine, value: setattr(
        engine, "reverb_mix", value / MAX_REVERB_PERCENT),
    "tune": lambda engine, value: setattr(engine, "tune_cents", value),
}
```

Adding a knob means adding those two entries and nothing else -- unless it
changes what the keyboard *says*, in which case a third table,
`KNOB_ROLL_APPLIERS`, takes it to the piano roll as well. Only the octave
shift needs that, and it is applied whether or not there is an engine, so a
machine with no audio output still gets a keyboard that tells the truth. `KnobPanel`
builds the row, loads each knob's remembered value, saves it when turned, and
emits a single `value_changed(key, value)` so callers dispatch on the key
rather than connecting each knob by hand.

A `KnobSpec` carries its range, default, decimal places (which also set the
granularity the value snaps to), suffix, an optional `zero_text` for the
minimum, an optional `formatter` for anything unusual, an optional `origin`
saying where the filled arc grows from, and the settings key. A knob that
runs either side of a centre -- Tone and Tune -- sets `origin=0`, so its
fill reads as "this far off centre" rather than "this much of the way up".
`pin_right=True` sends a knob to the right-hand end of the strip instead of
packing it in from the left: the panel's empty space goes before the first
knob that asks, so Volume sits against the window edge, away from the
instrument's own controls.
Values are always in the units shown on the dial; converting to what an
engine wants happens in the applier, in one place.

Every knob gets the same interaction: drag up or down to turn, Shift for
fine control, wheel, arrow keys plus Home/End, double-click to reset to the
default, and a right-click menu carrying that reset and the mod wheel
mapping below.

The **Presets** button on the bar keeps whole sets of them. **Save
preset…** asks for a name and stores where every knob is set -- the knob
itself, not wherever the mod wheel is holding it -- and each saved preset
then appears in the menu under a **Load preset** heading, to be loaded,
and under **Delete preset** to be forgotten. **Reset knobs to defaults** puts every knob back, the Release
knob to whatever the loaded instrument's own default is. Loading and
resetting turn the knobs as if by hand, so the sound follows and the new
positions are remembered; which knobs follow the mod wheel or a learned
controller is wiring rather than a setting, and neither touches it.
**Knob values...**, in the same menu, opens a window with every knob as a
number that can be typed: a box held to the knob's range, what the number
means in the knob's own terms ("350 ms", "+12 ct"), and a Reset beside it.
It edits the knobs themselves, so a number typed there is heard at once and
a knob turned on the piano window moves the number. Hovering a row gives
that knob's guidance: what it does, its range, step and default, and its
fine print -- where the ends of the range stop being useful, whether a
change reaches notes already sounding, what it costs -- plus a note when
the mod wheel or a learned controller is driving it. The fine print is the
`detail` on each `KnobSpec`, and a test fails if a knob is added without
any. The window can be given a key on the Shortcuts tab.

Each row also has the knob's **range**: the lowest and highest it will
turn to. The dial, the mod wheel and a learned controller all travel the
whole range, so narrowing it -- Reverb to 0-60, say -- gives each of them
finer control over what is left. A knob left outside a new range is brought
to its nearest end, and Reset then means the nearest the range comes to the
default. Most knobs can only be narrowed, because their ends are already as
far as what they drive will go; Tune, Octave and Pitch start short of that
(`hard_minimum`/`hard_maximum` on the `KnobSpec`) and can be widened to a
full semitone, three octaves and two octaves of bend. Ranges are remembered, **Reset ranges**
puts them all back, and the tooltip on each end says how far it may go and
why. A preset holds values, not ranges: one loaded under a narrower range
is held inside it.

Each preset is a small JSON file of its own, named after the preset, in
`Documents/PianoPlayer/Presets` (`presets.py`). The menu is read from that
folder every time it opens, so sharing a preset is sending the file and
installing one is dropping it in; **Open presets folder** shows the folder
in the file manager. A file that is not a preset is said to be so and moves
nothing, and one saved before a knob existed simply leaves that knob where
it is.

## Buttons

The bar along the top of the piano window is declarative in the same way
as the knobs. `toolbar.py` owns the action, its icon, tooltip and shortcut,
and a checkable button's remembered state; a button is described by a
`ButtonSpec` and wired up by one entry saying what it does. Both tables
live next to the knob tables in `player_window.py`:

```python
BUTTON_SPECS = [
    ButtonSpec("typing", "Keyboard", checkable=True, shortcut="Ctrl+K",
               icon_names=("input-keyboard",), fallback_icon=draw_keyboard_icon,
               settings_key="keyboard/typing_enabled"),
    ButtonSpec("settings", "Settings", pin_right=True,
               icon_names=("preferences-system",), fallback_icon=draw_gear_icon),
]

BUTTON_HANDLERS = {
    "typing": lambda window, on: window.set_typing_enabled(on),
    "settings": lambda window, _on: window.show_settings(),
}
```

Adding a button means adding those two entries and nothing else. A handler
takes the window and, for a checkable button, whether it is now on. The
icon comes from the desktop theme under any of `icon_names`, and from
`fallback_icon` -- a small painter -- when the theme has none, so every
desktop gets a button that reads. `pin_right=True` sends a button to the
right-hand end of the bar, the way it does for knobs. `ButtonBar` builds the
row, loads each toggle's remembered state, saves it when clicked, and emits
a single `triggered(key, checked)` so callers dispatch on the key. Each
button is a `QAction`, reachable through `bar.action(key)`, so it can carry
a shortcut and go into a menu as well.

### Shortcuts

Every shortcut in the piano window can be changed, or taken away, on the
**Shortcuts** tab of the settings window: click a box and press the keys.
They start as Ctrl+K (typing keyboard), Ctrl+R (Record MIDI), Ctrl+S (Save
previous MIDI), Ctrl+Shift+S (Save previous MIDI as...), Ctrl+O (Play
MIDI) and Ctrl+P (pause); Presets, the knob values window, the tempo
window and Settings start with none.

A shortcut has to include Ctrl or Alt, or be a function key. A plain letter
or number is a note on the typing keyboard, and a shortcut on one would
swallow the note, so those are refused with the reason. A key another
action already has is taken from that action, which is said too. **Restore
Defaults** puts them all back.

`shortcuts.py` holds the one table of them -- key, label, default -- which
the tab is built from and the buttons read their starting keys from, so
adding a shortcut is a line there and a line in `PlayerWindow.apply_shortcuts`
if it is not a toolbar button. Only keys that differ from the default are
stored.

## Recording

The **Record MIDI** button (Ctrl+R) writes what you play to a MIDI file. Press
it again to stop, and the status bar says where the file went. Closing the
window while recording saves too. Every note reaches the recorder through
the keyboard widget, so MIDI, typed and clicked notes are all recorded, as
the note they sounded under the octave knob; the pedal, other controllers
and the pitch wheel come straight from the port. Nothing is written until
you stop, so recording costs one tuple per event, and if nothing was played
no file is written.

Separately, everything you play is always kept in a loop of the last
minute or so, recording or not, so a take you never meant to record
can still be saved as a clip with the **Save previous MIDI** button (Ctrl+S), or
from the settings window. Right-click the button, or press Ctrl+Shift+S,
for **Save previous MIDI as...** to choose where it goes. Notes held and the pedal down from before
the loop began are carried into the clip's first moment, and keys still
down when it is saved are ended at its last.

The **Recording** tab in the settings window has:

* **Save to** -- the folder recordings and clips land in, with
  **Browse...** to pick it. Empty, it is a `PianoPlayer`
  folder in your music folder (or under home, on a desktop with no music
  folder). It is created the first time it is needed.
* **File name** -- the name without `.mid`, with `{date}`, `{time}`,
  `{device}` and `{instrument}` filled in when it is saved. A name already
  taken gets ` (2)`, ` (3)` and so on, so nothing is overwritten.
* **Tempo** -- 20 to 300 bpm, written into the file. Notes sound exactly
  when you played them regardless; this only sets where the bar lines fall
  when the file is opened in a sequencer.
* **Start the clock at the first note** -- trims the silence between
  pressing Record and starting to play.
* **Record the pedal and other controllers** and **Record the pitch
  wheel** -- keep those, so the file plays back as it sounded.
* **Show the folder when a recording is saved** -- opens it in the file
  manager, after a clip too.
* **Loop length** -- 5 to 600 seconds of playing kept for a clip.
* **Save last N s as a clip** -- writes the loop into the folder above,
  named like a recording with ` clip` after it; **Save previous MIDI as...** asks
  where instead, starting in that folder.

The file is a format 0 Standard MIDI File at 480 ticks per quarter note,
written by a few dozen lines in `recorder.py` rather than a dependency:
a header, one track of delta-timed events, and an end marker.

## Tempo and the metronome

One tempo runs through the app, and the **BPM** button on the bar shows
it. It is the tempo a recording is written at, and pressing the button
opens a window where it is set -- typed into the box, or turned on the
knob beside it; they are the same number, and so is the tempo under
*Settings > Recording*. **Reset to default** puts it back to 120.

Under it is a metronome. **Start** begins a click at that tempo and swings
a pendulum with it. The click is made inside the sampler and counted in
samples, so it lands on the exact frame each beat falls on rather than
wherever a timer in the window got round to it; the pendulum reads the
same count, so what swings is what is heard. The click is mixed in after
the knobs and the reverb, has a volume of its own, and is never recorded.

Two options tie it to recording. *Start metronome when recording* has
Record start the metronome and stop it again afterwards. *Set MIDI BPM
with selected metronome BPM*, on by default, starts a take made while the
metronome is running on a click rather than on its first note -- the click before
that note, or the one a note played a touch early was reaching for -- so
the file's bars fall where the clicks were. Clips saved from the loop are
not lined up.

## Playing a MIDI file

The **Play MIDI** button (Ctrl+O) opens a `.mid` file and plays it on the
keyboard. Its notes are treated exactly like keys pressed on this window:
the keys light, the note lane scrolls, the piano sounds through the knobs
as they are set (the octave knob included), and if a recording is running
they are recorded, so you can play along with a file and keep both. Press
the button again to stop; a file that ends stops by itself, and either way
every note still sounding is released, a pedal the file left down is
lifted, and a bent pitch wheel is brought back to rest -- so nothing the
file was doing carries over into what you play next. The dialog remembers
the folder the last file came from.

While a file is under way a strip appears above the knobs with a
**Pause** button (Ctrl+P), the file's name, a position bar and the time.
Pausing lets go of every note and pedal; resuming brings back the ones
that were down, so a chord held across the pause comes back rather than
dropping out. Click or drag the position bar to jump anywhere in the
file, paused or not; a pedal that went down before the place jumped to
stays up until the file presses it again. The player reports its position ten times a second
while running, which is all the strip costs.

`playback.py` reads format 0 and 1 files with any number of tracks,
merging them and honouring tempo changes wherever they fall. Percussion
(channel 10) is left out, as is anything a piano has no use for. The
player keeps an index into the event list and one single-shot timer aimed
at the next event, so between events nothing runs; when it fires, every
event that is due goes out and the timer is aimed again. SMPTE-timed and
format 2 files are refused with a message rather than played wrong.

`midi.py` uses **python-rtmidi directly rather than mido**. rtmidi runs a
callback on a thread of its own, and closing a port joins that thread while
the thread closing it holds the GIL -- which a callback just arriving is
waiting for, so neither can move. A mido input port always has a callback,
and its setter re-registers the wrapper even when you clear it on close, so
it cannot be closed safely. Here the callback only queues the raw message
and emits a Qt signal, which the window hears on its own thread; and closing
takes the callback off first, then lets go of the GIL for 20 ms so one
already on its way can finish, and only then closes the port. A port opened
with no callback at all is still there for anything that would rather poll.
