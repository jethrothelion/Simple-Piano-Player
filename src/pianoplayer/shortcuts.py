"""Keyboard shortcuts for the piano window: which there are, and what is set.

One table says every action a key can be given to, what it is called and
the key it starts with. The settings window builds its Shortcuts tab from
it, the piano window reads its buttons' starting keys from it, and what the
user has changed is remembered here -- so adding a shortcut is one line in
`SHORTCUT_SPECS` and one in the window that says which action it drives.

A shortcut is kept as text in Qt's portable form ("Ctrl+Shift+S"), and an
empty one means the action has no key at all.
"""

from dataclasses import dataclass

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QKeySequence

__all__ = [
    "SHORTCUT_MODIFIERS",
    "SHORTCUT_SPECS",
    "ShortcutSpec",
    "default_for",
    "defaults",
    "load",
    "normalise",
    "plays_a_note",
    "save",
]

#: The QSettings group each shortcut is an entry in, by its key.
SETTINGS_GROUP = "shortcuts"

#: With one of these held a key is a shortcut; without, the typing keyboard
#: may take it for a note. The piano window puts keys to the same test.
SHORTCUT_MODIFIERS = (
    Qt.KeyboardModifier.ControlModifier
    | Qt.KeyboardModifier.AltModifier
    | Qt.KeyboardModifier.MetaModifier
)


@dataclass(frozen=True)
class ShortcutSpec:
    """One action a key can be given to."""

    key: str
    #: What the settings window calls it.
    label: str
    #: The key it has until the user says otherwise; empty for none.
    default: str = ""


#: Every shortcut the piano window has, in the order the settings show them.
SHORTCUT_SPECS = [
    ShortcutSpec("typing", "Typing keyboard on or off", "Ctrl+K"),
    ShortcutSpec("record", "Record MIDI, and stop", "Ctrl+R"),
    ShortcutSpec("clip", "Save previous MIDI", "Ctrl+S"),
    ShortcutSpec("clip_as", "Save previous MIDI as...", "Ctrl+Shift+S"),
    ShortcutSpec("play", "Play a MIDI file, and stop", "Ctrl+O"),
    ShortcutSpec("pause", "Pause or resume the file playing", "Ctrl+P"),
    ShortcutSpec("presets", "Open the presets menu"),
    ShortcutSpec("knobs", "Open the knob values window"),
    ShortcutSpec("bpm", "Open the tempo and metronome window"),
    ShortcutSpec("settings", "Open settings"),
]


def default_for(key: str) -> str:
    """Return the key an action starts with, empty if it has none."""
    return defaults()[key]


def defaults() -> dict[str, str]:
    """Every action's starting key, by the action's key."""
    return {spec.key: spec.default for spec in SHORTCUT_SPECS}


def normalise(sequence: str) -> str:
    """Return a shortcut spelled the one way Qt spells it, empty if not one."""
    return QKeySequence(sequence).toString(QKeySequence.SequenceFormat.PortableText)


def plays_a_note(sequence: str) -> bool:
    """Whether a shortcut is a key the typing keyboard would rather have.

    A letter or a digit on its own, or with only Shift, is a note when the
    typing keyboard is on; as a shortcut it would swallow that note. The
    function keys are nobody's notes and are fine bare.
    """
    keys = QKeySequence(sequence)
    if keys.isEmpty():
        return False
    combination = keys[0]
    if combination.keyboardModifiers() & SHORTCUT_MODIFIERS:
        return False
    return not Qt.Key.Key_F1 <= combination.key() <= Qt.Key.Key_F35


def load() -> dict[str, str]:
    """Return every action's key as it now stands: the user's, or the default.

    A stored key that would play a note -- left by hand in the settings
    file -- falls back to the default rather than breaking the keyboard.
    """
    stored = QSettings()
    current = {}
    for spec in SHORTCUT_SPECS:
        raw = stored.value(f"{SETTINGS_GROUP}/{spec.key}")
        sequence = spec.default if raw is None else normalise(str(raw))
        current[spec.key] = spec.default if plays_a_note(sequence) else sequence
    return current


def save(mapping: dict[str, str]) -> None:
    """Remember every action's key. One back at its default is forgotten.

    Forgotten rather than written, so that a default changed in a later
    version reaches everyone who never chose otherwise.
    """
    stored = QSettings()
    for spec in SHORTCUT_SPECS:
        sequence = normalise(mapping.get(spec.key, spec.default))
        if sequence == spec.default:
            stored.remove(f"{SETTINGS_GROUP}/{spec.key}")
        else:
            stored.setValue(f"{SETTINGS_GROUP}/{spec.key}", sequence)
