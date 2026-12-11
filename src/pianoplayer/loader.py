"""Finding, remembering and loading the instrument.

Any SFZ will do. The one to load is, in order: the path given (on the
command line or from the settings window), the path remembered from last
time if it still exists, and finally the first `.sfz` shipped under
`Assets/`.

The settings window offers a selector, and `catalog` is what fills it: every
`.sfz` under the bundled folder, every one under the folders the user has
added, and the files opened by hand recently -- so an instrument picked once
through the file dialog can be picked again from the list.
"""

import sys
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication, QProgressDialog

from pianoplayer import resources, sfz
from pianoplayer.sound import EngineConfig, SoundEngine, SoundUnavailableError

__all__ = [
    "InstrumentEntry",
    "InstrumentError",
    "add_search_folder",
    "catalog",
    "find_default_instrument",
    "forget_instrument",
    "load_sound_engine",
    "remember_instrument",
    "remember_recent",
    "remove_search_folder",
    "resolve_instrument",
    "search_folders",
]

#: Instruments shipped with the app: in the project when run from source, in
#: the bundle when run as a packaged executable. `resources` knows which.
ASSETS_DIR = resources.samples_dir()

#: Where the last instrument the user chose is remembered.
INSTRUMENT_SETTINGS_KEY = "instrument/path"
#: Folders the user has asked to be searched for instruments.
FOLDERS_SETTINGS_KEY = "instrument/folders"
#: Instruments opened by hand, most recent first.
RECENT_SETTINGS_KEY = "instrument/recent"

#: How many hand-opened instruments the selector keeps offering.
MAX_RECENT = 10

#: Where an entry in the catalog came from, in the order the list shows them.
SOURCE_BUNDLED = "bundled"
SOURCE_FOLDER = "folder"
SOURCE_RECENT = "recent"


class InstrumentError(RuntimeError):
    """Raised when an instrument cannot be loaded or will not make a sound."""


@dataclass(frozen=True)
class InstrumentEntry:
    """One instrument the selector can offer."""

    path: Path
    #: What the selector shows: the path relative to the folder it was found
    #: under, without the suffix, so two variants in one library read apart.
    label: str
    #: One of SOURCE_BUNDLED, SOURCE_FOLDER or SOURCE_RECENT.
    source: str
    #: The folder it was found under, for grouping; None for a recent file.
    root: Path | None = None

    @property
    def library(self) -> str | None:
        """The library folder this came from, when the label has one.

        "Salamander/sfz_daw/flat" is in the Salamander library; "Upright",
        found loose at the top of a search folder, is in none. The selector
        shows the library once, as a heading, and the rest under it.
        """
        head, separator, _rest = self.label.rpartition("/")
        if not separator:
            return None
        return head.split("/", 1)[0]

    @property
    def short_label(self) -> str:
        """The label with the library folder taken off the front."""
        library = self.library
        return self.label[len(library) + 1 :] if library else self.label


# -- what is available ---------------------------------------------------------


def find_default_instrument() -> Path | None:
    """Return the bundled instrument, or None if nothing is shipped."""
    instruments = sfz.find_instruments(ASSETS_DIR)
    return instruments[0] if instruments else None


def search_folders() -> list[Path]:
    """Return the folders the user has added, in the order they were added."""
    return [Path(text).expanduser() for text in _read_list(FOLDERS_SETTINGS_KEY)]


def add_search_folder(folder: Path) -> bool:
    """Search a folder for instruments from now on. False if already listed."""
    folder = Path(folder).expanduser()
    folders = search_folders()
    if folder in folders or folder == ASSETS_DIR:
        return False
    _write_list(FOLDERS_SETTINGS_KEY, [*folders, folder])
    return True


def remove_search_folder(folder: Path) -> None:
    """Stop searching a folder. Instruments already loaded are unaffected."""
    folder = Path(folder).expanduser()
    _write_list(FOLDERS_SETTINGS_KEY, [f for f in search_folders() if f != folder])


def recent_instruments() -> list[Path]:
    """Return hand-opened instruments, newest first, that still exist."""
    paths = [Path(text).expanduser() for text in _read_list(RECENT_SETTINGS_KEY)]
    return [path for path in paths if path.is_file()]


def remember_recent(path: Path) -> None:
    """Put an instrument at the top of the recent list.

    Files under the bundled folder or a search folder are left out: the scan
    finds those already, and a recent slot is better spent on one it cannot.
    """
    path = Path(path).expanduser()
    if any(_is_under(path, root) for root in (ASSETS_DIR, *search_folders())):
        return
    recent = [p for p in recent_instruments() if p != path]
    _write_list(RECENT_SETTINGS_KEY, [path, *recent][:MAX_RECENT])


def catalog() -> list[InstrumentEntry]:
    """Every instrument the selector should offer, bundled first.

    A file reachable two ways -- under a search folder and in the recent
    list, say -- appears once, where it was met first.
    """
    entries: list[InstrumentEntry] = []
    seen: set[Path] = set()

    def offer(entry: InstrumentEntry) -> None:
        key = _same_file_key(entry.path)
        if key in seen:
            return
        seen.add(key)
        entries.append(entry)

    for entry in _scan(ASSETS_DIR, SOURCE_BUNDLED):
        offer(entry)
    for folder in search_folders():
        for entry in _scan(folder, SOURCE_FOLDER):
            offer(entry)
    for path in recent_instruments():
        offer(InstrumentEntry(path=path, label=path.stem, source=SOURCE_RECENT))
    return entries


def _scan(root: Path, source: str) -> list[InstrumentEntry]:
    """Every instrument under a folder, loose files first, then by library.

    Grouped by library so the selector can head each one once; within a
    library the shallowest and A-Z first, as `sfz.find_instruments` has it.
    """
    entries = [_entry_under(path, root, source) for path in sfz.find_instruments(root)]
    return sorted(entries, key=lambda e: (e.library or "").lower())


def _entry_under(path: Path, root: Path, source: str) -> InstrumentEntry:
    label = path.relative_to(root).with_suffix("").as_posix()
    return InstrumentEntry(path=path, label=label, source=source, root=root)


def _is_under(path: Path, root: Path) -> bool:
    return _same_file_key(path).is_relative_to(_same_file_key(root))


def _same_file_key(path: Path) -> Path:
    """Normalise a path so the same file spelled two ways is one file."""
    try:
        return path.resolve()
    except OSError:
        return path


# -- what is chosen ------------------------------------------------------------


def remember_instrument(path: Path | None) -> None:
    """Make a path the one loaded next time. None means the bundled one."""
    settings = QSettings()
    if path is None:
        settings.remove(INSTRUMENT_SETTINGS_KEY)
    else:
        settings.setValue(INSTRUMENT_SETTINGS_KEY, str(path))


def forget_instrument() -> None:
    """Go back to loading the bundled instrument next time."""
    remember_instrument(None)


def remembered_instrument() -> Path | None:
    """Return the instrument chosen last time, if it is still there."""
    stored = QSettings().value(INSTRUMENT_SETTINGS_KEY)
    if not stored:
        return None
    path = Path(str(stored)).expanduser()
    return path if path.is_file() else None


def resolve_instrument(explicit: Path | None = None) -> Path | None:
    """Pick the instrument to load: asked for, remembered, or bundled."""
    if explicit is not None:
        return explicit
    return remembered_instrument() or find_default_instrument()


# -- loading -------------------------------------------------------------------


def load_sound_engine(
    path: Path | None = None,
    config: EngineConfig | None = None,
    *,
    show_progress: bool = True,
) -> SoundEngine:
    """Parse an instrument, decode its samples and start audio.

    Raises `InstrumentError` -- with a message fit for a dialog -- if there
    is nothing to load, it cannot be parsed, or no audio device will open.
    """
    if path is None:
        raise InstrumentError("No instrument to load: nothing under Assets/Samples.")

    try:
        instrument = sfz.parse(path)
    except sfz.SfzError as error:
        raise InstrumentError(f"Could not read {path.name}:\n{error}") from error
    if not instrument.regions:
        raise InstrumentError(f"{path.name} defines no regions, so it cannot sound.")
    samples = instrument.sample_paths()
    if not any(sample.is_file() for sample in samples):
        # One missing sample is one quiet key. All of them missing is an SFZ
        # moved away from its samples, and loading it would be an instrument
        # that opens and makes no sound with nothing to say why.
        raise InstrumentError(
            f"{path.name} cannot sound: none of its {len(samples)} samples "
            f"is where it says.\nThe first is {samples[0]}"
        )

    engine = SoundEngine(instrument, config or EngineConfig())
    _preload(engine, show_progress)

    try:
        engine.start()
    except SoundUnavailableError as error:
        raise InstrumentError(f"No audio output:\n{error}") from error
    return engine


def _preload(engine: SoundEngine, show_progress: bool) -> None:
    """Decode every sample up front, with a progress bar if there is a GUI.

    Nothing at all for an engine set to decode on first use: a progress bar
    with nothing to count would only flash.
    """
    if not engine.config.preload:
        return
    if not show_progress or QApplication.instance() is None:
        engine.preload()
        return

    total = len(engine.instrument.sample_paths())
    dialog = QProgressDialog(f"Loading {engine.instrument.name}...", "", 0, total)
    dialog.setWindowTitle("PianoPlayer")
    dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
    dialog.setCancelButton(None)
    dialog.setMinimumDuration(0)
    dialog.setValue(0)

    def on_progress(done: int, count: int) -> None:
        dialog.setMaximum(count)
        dialog.setValue(done)
        QApplication.processEvents()

    try:
        engine.preload(on_progress)
    finally:
        dialog.close()


def report(error: Exception) -> None:
    """Say why there is no sound, on the console."""
    print(f"pianoplayer: {error}", file=sys.stderr)


# -- QSettings lists -----------------------------------------------------------


def _read_list(key: str) -> list[str]:
    """Read a list of strings, whichever shape the backend hands it back in.

    QSettings returns a one-item list as a bare string on some backends and
    an empty one as None, so this normalises all three.
    """
    stored = QSettings().value(key)
    if not stored:
        return []
    if isinstance(stored, str):
        return [stored]
    return [str(item) for item in stored if str(item)]


def _write_list(key: str, items: list[Path]) -> None:
    settings = QSettings()
    if items:
        settings.setValue(key, [str(item) for item in items])
    else:
        settings.remove(key)
