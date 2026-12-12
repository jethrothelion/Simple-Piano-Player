# Simple Piano Player

A simple sound player for MIDI keyboards using SFZ format instruments.

A front for SFZ instruments: the sampler, the knobs and the keyboard
are the app, and the sound is whichever SFZ is loaded.
Splendid Grand Piano (a small 75 MB instrument) ships with it,
so there is a piano the moment it opens.

Other SFZs can be added by putting them in the instruments folder,
which opens from the UI via *Settings > Instrument*.

![Picture of app](Assets/Images/showcase.png)

## What it does

* **Plays** from a MIDI keyboard, the typing keyboard or the mouse, pedal support, the pitch wheel and the mod wheel all work.
* **Shows** what is played: auto detect keyboard size, a lane above the piano roll where notes visualize.
* **Shapes the sound** with a row of knobs -- pitch, octave, reverb,
  chorus, delay, attack, release, tone, saturation, tune and volume --
  which can be saved as presets and driven from the keyboard's own
  controllers.
* **Records** to a MIDI file, and keeps a configurable amount of time recorded to clip, so a lick is never lost.
* **Plays MIDI files** play back MIDI files in the app, with pause and seek.
* **Keeps time** with a metronome feature, can choose to keep sync with the MIDI recording tempo.

## Getting it

Get the most recent release, ready to run installer or standalone:

| System | Download |
|---|---|
| Linux | an `.AppImage`, a `.deb`, or the plain folder as a `.tar.gz` |
| Windows | a `-setup.exe` installer, or the plain folder as a `.zip` |
| macOS (Apple Silicon) | the app in a `.zip` |

The plain folder runs from wherever it is unpacked. On Linux the AppImage
and the folder use the system's PortAudio, and are silent without it
(`libportaudio2` on Debian and Ubuntu, `portaudio` on Arch and Fedora); the
`.deb` brings it along. The builds are not signed, so Windows and macOS
ask before running them the first time.

On Linux the plain folder can also install itself, with a menu entry and
no root: unpack the `.tar.gz` and run `./install.sh` inside it
(`./install.sh --uninstall` takes it away again). On Arch,
`packaging/arch/PKGBUILD` makes a pacman package of the same folder:
`makepkg -si` in that directory.

## Running from source

It needs Python 3.12 or newer.

```console
$ python -m venv .venv
$ .venv/bin/pip install -e ".[dev]"
```

On Windows the programs are under `.venv\Scripts\` rather than `.venv/bin/`.
Then:

```console
$ .venv/bin/pianoplayer
```

or, equivalently:

```console
$ .venv/bin/python -m pianoplayer
```

To list the visible MIDI ports without starting the UI:

```console
$ .venv/bin/python -c "from pianoplayer import midi; print(*midi.list_devices(), sep='\n')"
```

## Documentation

The rest is in [`docs/`](docs/):

* [Using it](docs/instructions.md) -- instruments and adding any other SFZ,
  the typing keyboard, the wheels, knobs and presets, buttons and shortcuts,
  recording, the metronome, and playing MIDI files.
* [How it is made](docs/internals.md) -- the windows and the note lane, the
  SFZ parser and which opcodes the sampler plays, every effect, and what
  each file is.
* [Packaging](packaging/README.md) -- building the standalone executable
  with Nuitka. `.github/workflows/build.yml` runs that build on Linux,
  Windows and macOS when a tag like `v1.0.0` is pushed, and puts the
  downloads listed under "Getting it" on a GitHub release. `pianoplayer
  --check` says whether a build has everything it ships with.

## Development

```console
$ .venv/bin/ruff check src tests
$ .venv/bin/ruff format src tests
```

```console
$ .venv/bin/python -m pytest tests/ -q
```

What the less obvious tests measure is in
[docs/internals.md](docs/internals.md#tests).

## License

PianoPlayer is released into the public domain under the
[Unlicense](LICENSE): do anything with it. Splendid Grand Piano, the
bundled instrument, is public domain too, with no attribution asked.
