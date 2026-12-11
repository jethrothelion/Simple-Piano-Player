"""Application entry point.

pianoplayer                # the remembered instrument, or the bundled one
pianoplayer path/to.sfz    # a particular instrument, remembered from now on
pianoplayer --check        # say whether everything it ships with is there
"""

import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from pianoplayer import __version__, resources
from pianoplayer.ui import MainWindow

__all__ = ["main"]

#: Asks for the self-check instead of the app: see `_self_check`.
CHECK_FLAG = "--check"


def _asked_for(argv: list[str]) -> Path | None:
    """Return the instrument named on the command line, if one was.

    Only named here, not loaded: the browser loads it when a keyboard is
    opened, and remembers it then, once it has been seen to load.
    """
    # Resolved, so the selector recognises it as the file it lists rather than
    # as a stray spelled relative to wherever the shell happened to be.
    return Path(argv[1]).expanduser().resolve() if len(argv) > 1 else None


def _self_check() -> int:
    """Say whether the app has everything it ships with, and can use it.

    For whoever has just built an executable: a packaged app that is
    missing its samples, or the library that decodes them, looks exactly
    like one that works until a key is pressed. This opens no window and
    no devices; it finds the bundled files, decodes one sample, and names
    the audio and MIDI backends. Returns 0 only if the piano could sound.
    """
    # Imported here: the check is the one thing that must still be able to
    # report when one of these is the part that is missing.
    from pianoplayer import loader, midi, sfz

    problems = []

    def report(label: str, value: object, ok: bool = True) -> None:
        print(f"{'ok  ' if ok else 'FAIL'} {label}: {value}")
        if not ok:
            problems.append(label)

    report("version", __version__)
    report("packaged", resources.is_packaged())
    assets = resources.assets_dir()
    report("assets folder", assets, assets.is_dir())
    report("icon", resources.icon_path(), resources.icon_path().is_file())

    bundled = sfz.find_instruments(resources.samples_dir())
    report("bundled instruments", len(bundled), bool(bundled))
    default = loader.find_default_instrument()
    if default is not None:
        try:
            samples = sfz.parse(default).sample_paths()
            import soundfile

            frames = soundfile.info(str(samples[0])).frames
            report("decoding", f"{samples[0].name}, {frames} frames")
        except Exception as error:  # whatever it is, it is what to report
            report("decoding", error, ok=False)

    try:
        import sounddevice

        report("audio backend", sounddevice.get_portaudio_version()[1])
    except Exception as error:  # a missing PortAudio raises OSError on import
        report("audio backend", error, ok=False)
    try:
        backend = midi.backend_name()
    except Exception as error:  # no MIDI system to ask, as on a build machine
        backend = f"rtmidi, with nothing to open ({error})"
    report("MIDI backend", backend, midi.backend_available())

    print("everything is in place" if not problems else f"missing: {problems}")
    return 1 if problems else 0


def _claim_taskbar_identity() -> None:
    """Tell Windows this is an app of its own, not "Python".

    Windows groups taskbar buttons by an id it otherwise takes from the
    executable, which run from source is python.exe -- so the taskbar would
    show Python's icon whatever the windows themselves were given.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(resources.APP_ID)
    except (AttributeError, OSError):
        pass  # an old or odd Windows: the icon is a nicety, not a need


def main() -> int:
    """Start the Qt application and run it until the window closes."""
    if sys.argv[1:] == [CHECK_FLAG]:
        return _self_check()
    _claim_taskbar_identity()
    app = QApplication(sys.argv)
    app.setApplicationName("PianoPlayer")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("PianoPlayer")
    # The icon on every window, and on the taskbar or dock while running.
    # The icon on the executable itself is set when it is built. Wayland
    # ignores this and looks the icon up from the desktop file of this name.
    app.setWindowIcon(QIcon(str(resources.icon_path())))
    app.setDesktopFileName(resources.APP_ID)

    window = MainWindow(instrument=_asked_for(sys.argv))
    window.show()

    try:
        return app.exec()
    finally:
        # Whichever engine the browser ended up with, if it ever loaded one.
        if window.engine is not None:
            window.engine.stop()
