"""Where the files that ship with the app are, however it is being run.

Run from a checkout, they are the `Assets` folder at the top of the project.
Run as a packaged executable there is no project: Nuitka keeps the compiled
package inside the folder it builds and the bundled files beside it. Asking
here is what lets the rest of the code not care which it is -- nothing else
should build a path from `__file__`.

Only what ships is found here. What the user makes -- recordings, presets,
settings -- goes under their own folders, never beside the program, which
on most systems is somewhere they cannot write.
"""

from pathlib import Path

__all__ = ["APP_ID", "assets_dir", "icon_path", "is_packaged", "samples_dir"]

#: The app's reverse-DNS name. The Linux desktop file is named after it and
#: Windows groups the app's windows under it, which is how each of them
#: knows which icon belongs on the taskbar.
APP_ID = "io.github.pianoplayer.PianoPlayer"

ASSETS_FOLDER = "Assets"
SAMPLES_FOLDER = "Samples"
IMAGES_FOLDER = "Images"
#: The square icon `packaging/make_icons.py` makes from the logo.
ICON_FILE = "icon.png"


def is_packaged() -> bool:
    """Whether this is a built executable rather than Python run from source."""
    # Nuitka does not set sys.frozen; it marks each module it compiled.
    return "__compiled__" in globals()


def assets_dir() -> Path:
    """Return the folder the bundled files are under. It may not exist."""
    if is_packaged():
        # <bundle>/pianoplayer/resources.py -> the bundle, one level up from
        # the package. True of one-folder and one-file builds alike.
        root = Path(__file__).resolve().parents[1]
    else:
        # src/pianoplayer/resources.py -> the project root, two levels up
        # from the package.
        root = Path(__file__).resolve().parents[2]
    return root / ASSETS_FOLDER


def samples_dir() -> Path:
    """Return the folder bundled instruments are under."""
    return assets_dir() / SAMPLES_FOLDER


def icon_path() -> Path:
    """Return the app's icon, as a PNG any platform's Qt can load."""
    return assets_dir() / IMAGES_FOLDER / ICON_FILE
