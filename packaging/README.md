# Packaging PianoPlayer

Turning the project into something a person can double-click, without
Python installed. This uses [Nuitka](https://nuitka.net), which compiles
the Python to C and so needs a C compiler: gcc on Linux, Xcode's command
line tools on macOS, Visual Studio's Build Tools on Windows.

## Building

```sh
pip install -e ".[package]"            # once: installs Nuitka
python -m nuitka \
  --mode=app-dist \
  --python-flag=-m \
  --enable-plugin=pyside6 \
  --include-data-files=Assets/Images/icon.png=Assets/Images/icon.png \
  --include-data-dir=Assets/Samples/SplendidGrandPiano=Assets/Samples/SplendidGrandPiano \
  --output-dir=build \
  --output-folder-name=PianoPlayer \
  --output-filename=PianoPlayer \
  src/pianoplayer
```

Run it from the top of the project. It takes a few minutes; installing
`ccache` makes the next one quicker. What each line is for:

* `--mode=app-dist` builds a folder rather than a single file -- on macOS,
  an `.app` bundle, which is what gets the icon in the Dock and Finder. A
  single file unpacks itself to a temporary folder on every start, which
  for an app carrying tens of megabytes of samples is a slow start every
  time. The older `--macos-create-app-bundle` cannot be given beside
  `--mode`; Nuitka refuses the pair.
* `--python-flag=-m` runs the package the way `python -m pianoplayer` does.
* `--enable-plugin=pyside6` brings the parts of Qt the app uses, and only
  those.
* The two `--include-data-...` lines are what ships: see "What goes
  inside". The half after the `=` has to mirror the layout under `Assets/`,
  because `resources.py` looks for `Assets/...` in the build the same way
  it does in the project.

Windows and macOS each want a few more, before `src/pianoplayer`:

```sh
# Windows: no console window behind the app, and the icon on the .exe
--windows-console-mode=disable
--windows-icon-from-ico=packaging/icon.ico

# macOS: what the .app bundle shows and calls itself
--macos-app-icon=packaging/icon.icns
--macos-app-name=PianoPlayer
--macos-signed-app-name=io.github.pianoplayer.PianoPlayer
--macos-app-protected-resource="NSMicrophoneUsageDescription:PianoPlayer does not record; macOS asks this of any app that opens an audio device."
```

The result is the folder `build/PianoPlayer.dist/`. The program is
`PianoPlayer` inside it (`PianoPlayer.exe` on Windows; on macOS the result
is `build/PianoPlayer.app` instead). The whole folder is the app: zip it
to send it, and keep the program beside the files it was built with.
`build/PianoPlayer.build/` is what the compiler left behind and can be
deleted.

Check a build before sending it anywhere:

```sh
build/PianoPlayer.dist/PianoPlayer --check
```

It opens no window. It lists what it found -- the bundled files, an
instrument, a sample it could decode, the audio and MIDI backends -- and
exits with 0 only if the piano could sound. On Windows the build has no
console, so nothing is printed; look at the exit code (`echo
%ERRORLEVEL%`) or run the same check from source with `python -m
pianoplayer --check`.

**Each platform has to be built on that platform.** Nuitka compiles with,
and bundles, the Python and libraries of the machine it runs on; it cannot
make a Windows executable from Linux. `.github/workflows/build.yml` is
the CI job that does: it runs the two commands above on a Linux, a Windows
and a macOS runner, checks each build with `--check`, and keeps what it
made. Pushing a tag like `v1.0.0` starts it and puts the results on a
GitHub release; it can also be started by hand from the Actions tab. It
builds with Python 3.12, the newest every dependency has a wheel for.

What the job adds to the command above, and what comes out:

* **Details about the program** -- `--company-name`, `--product-name`,
  `--file-description` and the two `--...-version` flags, the version read
  from `pyproject.toml`. Windows shows them under a file's Properties.
* **Linux** -- `--linux-create-installer` makes an AppImage beside the
  folder. The tool that makes it is an AppImage itself and needs FUSE,
  which a CI runner lacks: the job installs `libfuse2t64` and sets
  `APPIMAGE_EXTRACT_AND_RUN=1`. A `.deb` is then laid out by hand, since Nuitka has none: the
  folder under `/opt/pianoplayer`, a `pianoplayer` launcher, and the
  desktop file and icon from this folder. Installing it brings PortAudio.
* **Linux, by hand** -- the `.tar.gz` carries `install.sh` and the desktop
  file from this folder. Run from the unpacked folder, the script copies
  it to `~/.local/share/simple-piano-player`, links `~/.local/bin/pianoplayer`
  to it, and installs the menu entry and icon, all without root;
  `--uninstall` removes exactly those.
* **Arch** -- `arch/PKGBUILD` packages that same `.tar.gz` from a release:
  the folder under `/opt/simple-piano-player`, the launcher, menu entry and
  icon, depending on `portaudio`. `makepkg -si` there installs it. For a
  new release set `pkgver` and run `updpkgsums`; the checksum is `SKIP`
  until a release with this archive exists to take one from.
* **Windows** -- `--windows-create-installer` makes a setup `.exe` that
  offers desktop and Start menu shortcuts. It is built with
  `--windows-installer-mode=user`: for one person, under
  `AppData\Local\Programs`, with no admin prompt. Nuitka 4.4's default,
  `multiuser`, is broken -- it never sets an install folder, so the program
  is written to the root of the drive and every subfolder fails with
  "error opening file for writing". The job installs the setup `.exe` it
  made and compares what landed with what was built, so this cannot come
  back unnoticed.
* **Every platform** -- the folder itself, archived: `.tar.gz` on Linux,
  `.zip` on Windows and, holding the `.app`, on macOS.

## The icon

There are two icons, and both are needed:

* **On the running app** -- title bar, taskbar, Dock, Alt-Tab. Set in code,
  in `app.py`, from `Assets/Images/icon.png`. The same on every platform.
* **On the executable file** -- what a file manager or a shortcut shows
  before the app is running. Set at build time, by the icon flags above,
  from `packaging/icon.ico` on Windows and `packaging/icon.icns` on macOS.

All three files are made from `Assets/Images/logo.png`:

```sh
python packaging/make_icons.py
```

Run it again whenever the logo changes, and commit what it writes. It
trims the drawing, fills what its outline encloses with white (the logo's
white keys are transparent, which on a dark taskbar is black on black),
and centres it on a transparent square.

Linux is different: an executable carries no icon there. The desktop
finds one through a `.desktop` file, and on Wayland that is also where the
running app's taskbar icon comes from. Installing means copying two files:

```sh
cp packaging/io.github.pianoplayer.PianoPlayer.desktop ~/.local/share/applications/
cp Assets/Images/icon.png ~/.local/share/pixmaps/io.github.pianoplayer.PianoPlayer.png
```

and making `Exec=` in the desktop file point at the program. The icon does
not go in the icon theme's folders (`icons/hicolor/<size>/apps`): it is
1024 pixels, the theme lists no folder of that size, and an icon put in
one is never found. `install.sh` writes the icon's full path into the
desktop file instead, and the packages use `/usr/share/pixmaps`. The file's
name has to stay as it is: it matches `resources.APP_ID`, which is how the
desktop ties a window to its icon.

## What goes inside

Each `--include-data-dir` line in the build command names a folder under
`Assets/Samples/` that is built in; add a line to build in another. Only
Splendid Grand Piano is, at about 75 MB. The Salamander library is 1.9 GB
and is left out; anyone
can still use it, or any other SFZ, by putting it in a folder and adding
that folder under Settings > Instrument > Add folder.

## Where files are found

Run from source, bundled files are the project's `Assets/` folder. In a
packaged app there is no project: the compiled package sits inside the
build's folder, with `Assets/` beside it. `src/pianoplayer/resources.py` is
the one place that knows the
difference, and the only file allowed to build a path from `__file__` --
a test fails if another does.

What the user makes never goes beside the program, which on most systems
is somewhere they cannot write:

| What | Where |
|---|---|
| Settings, knob positions, shortcuts | the system's settings store (`QSettings`) |
| Recordings and clips | `Music/PianoPlayer` |
| Knob presets | `Documents/PianoPlayer/Presets` |

## Not done yet

* **A macOS installer.** `--macos-create-installer` would make a `.dmg`;
  the job only zips the `.app`.
* **Windows and macOS builds.** Only the Linux build has been made and
  checked. The flags for the other two are the right ones by Nuitka's
  documentation, but neither has been run, and nor has the workflow.
* **Signing.** Unsigned builds are warned about by Windows SmartScreen and
  blocked by macOS Gatekeeper until the user allows them. Signing needs a
  paid certificate from each vendor.
* **PortAudio on Linux.** The Linux build carries its own libsndfile and
  MIDI library but not PortAudio: it uses the system's, and is silent on a
  machine without it (`libportaudio2` on Debian and Ubuntu, `portaudio` on
  Arch and Fedora). Windows and macOS builds carry their own.
* **Old Linux systems.** The Linux build uses the system's ALSA and C
  library, and will not start on a distribution older than the one it was
  built on. Build on the oldest you mean to support.
