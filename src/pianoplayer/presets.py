"""Named knob presets: a set of knob positions, kept to come back to.

A preset is only where each knob was set -- its key and its value, in the
units the knob shows. It holds nothing about the instrument or the mod
wheel, so one saved on a grand piano can be loaded on anything, and a knob
added since the preset was saved is simply left where it is.

Each preset is a file of its own, named after the preset, in one folder
under the user's documents. That is the whole of the storage: the list of
presets is the list of files there, so a preset is shared by sending the
file and installed by dropping it in. The file is JSON, small enough to
read and to edit by hand:

    {
      "format": 1,
      "name": "Shimmer",
      "knobs": {"chorus": 60, "reverb": 40, "tone": -20}
    }
"""

import json
from collections.abc import Mapping
from pathlib import Path

from PySide6.QtCore import QStandardPaths

__all__ = [
    "clean_name",
    "clear_of_devices",
    "delete_preset",
    "load_preset",
    "preset_names",
    "preset_path",
    "presets_folder",
    "save_preset",
]

#: Where presets live, under the documents folder: beside nothing else of
#: the app's, so the folder can be opened, copied or synced as it stands.
APP_FOLDER_NAME = "PianoPlayer"
PRESETS_FOLDER_NAME = "Presets"

PRESET_SUFFIX = ".json"

#: Written into every file, so a later version that keeps more in a preset
#: can tell an old file from a new one.
FORMAT_VERSION = 1

#: Characters some filesystem or other will not have in a file name. Taken
#: out everywhere, so a preset saved on one system can be shared to any.
UNSAFE_CHARACTERS = '<>:"/\\|?*'

#: Names Windows keeps for devices, whatever their case and whatever comes
#: after the first dot: "aux.json" there is the AUX port, not a file.
RESERVED_NAMES = frozenset(
    ["con", "prn", "aux", "nul"]
    + [f"{port}{number}" for port in ("com", "lpt") for number in range(1, 10)]
)

MAX_NAME_LENGTH = 40


def presets_folder() -> Path:
    """Return the folder presets are kept in. It may not exist yet."""
    documents = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.DocumentsLocation
    ) or str(Path.home())
    return Path(documents) / APP_FOLDER_NAME / PRESETS_FOLDER_NAME


def clean_name(name: str) -> str:
    """Return a name as it will be stored: trimmed, and safe as a file name."""
    kept = "".join(
        "-" if character in UNSAFE_CHARACTERS else character
        for character in name
        if character.isprintable()
    )
    # A leading dot would hide the file, and a trailing one or a trailing
    # space is dropped by some systems behind the user's back.
    return clear_of_devices(" ".join(kept.split())[:MAX_NAME_LENGTH].strip(" ."))


def clear_of_devices(name: str) -> str:
    """Return a file name Windows will not take for one of its devices.

    Done on every system, like the rest of the cleaning, so a file made on
    one can be copied to any.
    """
    stem, dot, rest = name.partition(".")
    if stem.strip().lower() in RESERVED_NAMES:
        return f"{stem.strip()}_{dot}{rest}"
    return name


def preset_path(name: str) -> Path:
    """Return the file a preset of this name is, or would be, kept in."""
    return presets_folder() / f"{clean_name(name)}{PRESET_SUFFIX}"


def preset_names() -> list[str]:
    """Every preset in the folder, A to Z whatever the capitals."""
    folder = presets_folder()
    if not folder.is_dir():
        return []
    names = [
        path.stem
        for path in folder.iterdir()
        if path.suffix.lower() == PRESET_SUFFIX and path.is_file()
    ]
    return sorted(names, key=str.lower)


def save_preset(name: str, values: Mapping[str, float]) -> Path:
    """Write a set of knob values to a file, replacing any already there.

    Returns the file written. Raises `ValueError` for a name with nothing
    usable in it, and `OSError` if the folder or the file cannot be made.
    """
    name = clean_name(name)
    if not name:
        raise ValueError("a preset needs a name")
    path = preset_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "format": FORMAT_VERSION,
        "name": name,
        "knobs": {key: values[key] for key in sorted(values)},
    }
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return path


def load_preset(name: str) -> dict[str, float]:
    """Return a preset's knob values, empty if it is missing or unreadable.

    A file from somewhere else is not to be trusted to be well formed. One
    that is not JSON, or not a preset, loads as nothing; a value that is not
    a number is left out, so it does not take the rest of the preset with it.
    """
    try:
        document = json.loads(preset_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    knobs = document.get("knobs") if isinstance(document, dict) else None
    if not isinstance(knobs, dict):
        return {}
    return {
        str(key): float(value)
        for key, value in knobs.items()
        # bool is an int to Python, and is not a knob position to anyone.
        if isinstance(value, int | float) and not isinstance(value, bool)
    }


def delete_preset(name: str) -> None:
    """Remove a preset's file. Removing one that is not there is not an error."""
    preset_path(name).unlink(missing_ok=True)
