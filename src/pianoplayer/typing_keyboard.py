"""Playing the piano from a typing keyboard.

The rows of a typing keyboard, read the way text is -- along the number
row, then the row under it, and so on down to the bottom right -- are one
run of semitones: on QWERTY, from the `1` key along to `=`, then `q` to
`]`, `a` to `'`, and `z` to `/`, forty-five keys, nearly four octaves,
with `1` the lowest and `/` the highest. Each of the top two rows is
exactly an octave, so `1` and `q` are both a C, and the `a` row starts on
middle C.

A layout is a `KeyboardLayout`: the characters printed on the keys, row by
row, plus -- each with a sensible default -- which note the first key
plays, how notes are dealt out to keys, and any key whose code Qt reports
unusually. Other layouts -- AZERTY, QWERTZ, Dvorak, Colemak, Workman --
are the same idea with their own characters in the same positions, so the
key under a finger plays the same note whichever character is printed on
it. Adding one is a call to `register_layout`, from this module or any
other; the settings dialog lists whatever has been registered. A space in
a row marks a key that plays nothing (a dead key, on the layouts that have
one); it keeps its place in the run of semitones, so every other key plays
the note it would on QWERTY and only that one note is out of reach.

`TypedNotes` keeps track of which notes typed keys are holding. It does
not listen for keys itself: the window feeds it the Qt key codes it
receives, and it answers with the note to play.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

__all__ = [
    "BASE_NOTE",
    "DEFAULT_LAYOUT",
    "KEY_ROWS",
    "SILENT",
    "KeyboardLayout",
    "NoteMapper",
    "TypedNotes",
    "chromatic_run",
    "layout_named",
    "layouts",
    "note_for_key",
    "notes_by_key",
    "register_layout",
]

#: In a row, a key that plays nothing: a dead key on the real keyboard.
SILENT = " "

#: Where the run of semitones starts unless a layout says otherwise: C2.
#: Then on a standard four-row layout the first key of the third row,
#: twenty-four keys on, is middle C, and the two rows above it are the two
#: octaves below.
BASE_NOTE = 36

#: How hard a typed key strikes. A key has no velocity of its own, so this
#: is a firm, even touch rather than the roll's gentler mouse click.
VELOCITY = 96

#: How a layout deals notes to its keys: given the rows and the note the
#: first key plays, which character sounds which note. Silent keys are
#: left out of the answer, but a mapper decides whether they take a note
#: with them.
NoteMapper = Callable[[tuple[str, ...], int], dict[str, int]]


def chromatic_run(rows: tuple[str, ...], base_note: int) -> dict[str, int]:
    """Deal one semitone per key in reading order, silent keys keeping a slot.

    A silent key keeps its place, so the keys either side of it are a whole
    tone apart rather than closing up: the semitone between them is the one
    that cannot be played.
    """
    return {
        char: base_note + index
        for index, char in enumerate("".join(rows))
        if char != SILENT
    }


def qt_key_code(char: str) -> int:
    """Return the Qt key code a character is normally reported as.

    Qt names a key by its character, upper-cased where there is an upper
    case: `Key_A` is the code point of "A", `Key_1` of "1", `Key_Eacute`
    of "É". The one snag is a character whose upper case is more than one
    character ("ß" becomes "SS"), whose key is its own code point. A layout
    with a key that Qt reports some other way lists it in `key_codes`.
    """
    upper = char.upper()
    return ord(upper) if len(upper) == 1 else ord(char)


@dataclass(frozen=True)
class KeyboardLayout:
    """One arrangement of characters on the keys, top row first.

    Only `key`, `name` and `rows` have to be given; the rest describe a
    keyboard playing a chromatic run from C2, and are there to be
    overridden by a layout that is not one.
    """

    #: What it is saved as.
    key: str
    #: What it is called.
    name: str
    #: The playable rows, top to bottom, each left to right, unshifted.
    #: A `SILENT` marks a key that plays nothing.
    rows: tuple[str, ...]
    #: The note the first key plays.
    base_note: int = BASE_NOTE
    #: How notes are dealt to keys.
    mapper: NoteMapper = field(default=chromatic_run, compare=False)
    #: Qt key codes for any character Qt does not report by its code point.
    key_codes: Mapping[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.rows:
            raise ValueError(f"layout {self.key!r} has no rows")

    @property
    def order(self) -> str:
        """Every character in reading order, silent ones kept."""
        return "".join(self.rows)

    def notes_by_key(self) -> dict[str, int]:
        """Map every playing character to the note it sounds."""
        return self.mapper(self.rows, self.base_note)

    def note_for_key(self, key: int | str) -> int | None:
        """Return the note a key plays, given its character or its Qt key code."""
        if isinstance(key, str):
            return self.notes_by_key().get(key.lower())
        return self.notes_by_code().get(int(key))

    def notes_by_code(self) -> dict[int, int]:
        """Map Qt key codes to notes.

        Shift makes a different key of a character (`!` rather than `1`),
        which is not in this map and so does not play -- as it should not,
        since the hand is doing something else.
        """
        return {
            self.key_codes.get(char, qt_key_code(char)): note
            for char, note in self.notes_by_key().items()
        }


# -- the registry ------------------------------------------------------------

_REGISTRY: dict[str, KeyboardLayout] = {}


def register_layout(layout: KeyboardLayout) -> KeyboardLayout:
    """Add a layout to the ones on offer, replacing any saved under its key.

    Returns the layout, so a module can keep a name for its own.
    """
    _REGISTRY[layout.key] = layout
    return layout


def layouts() -> tuple[KeyboardLayout, ...]:
    """Every layout on offer, in the order they were registered."""
    return tuple(_REGISTRY.values())


def layout_named(key: str | None) -> KeyboardLayout:
    """Return the layout saved under a key, or the default for one unknown."""
    if key is not None and key in _REGISTRY:
        return _REGISTRY[key]
    return DEFAULT_LAYOUT


#: The layouts that ship. Each is the unshifted characters of the four
#: rows, as the keyboard prints them; everything else is the default.
DEFAULT_LAYOUT = register_layout(
    KeyboardLayout(
        "qwerty",
        "QWERTY",
        ("1234567890-=", "qwertyuiop[]", "asdfghjkl;'", "zxcvbnm,./"),
    )
)
register_layout(
    KeyboardLayout(
        "azerty",
        "AZERTY",
        # The `^` after `p` is a dead key on a French keyboard.
        ("&é\"'(-è_çà)=", "azertyuiop $", "qsdfghjklmù*", "wxcvbn,;:!"),
    )
)
register_layout(
    KeyboardLayout(
        "qwertz",
        "QWERTZ",
        # The acute-accent key after `ß` is a dead key on a German keyboard.
        ("1234567890ß ", "qwertzuiopü+", "asdfghjklöä#", "yxcvbnm,.-"),
    )
)
register_layout(
    KeyboardLayout(
        "dvorak",
        "Dvorak",
        ("1234567890[]", "',.pyfgcrl/=", "aoeuidhtns-", ";qjkxbmwvz"),
    )
)
register_layout(
    KeyboardLayout(
        "colemak",
        "Colemak",
        ("1234567890-=", "qwfpgjluy;[]", "arstdhneio'", "zxcvbkm,./"),
    )
)
register_layout(
    KeyboardLayout(
        "workman",
        "Workman",
        ("1234567890-=", "qdrwbjfup;[]", "ashtgyneoi'", "zxmcvkl,./"),
    )
)

#: The rows of the default layout, for the places that only ever meant QWERTY.
KEY_ROWS = DEFAULT_LAYOUT.rows


def notes_by_key() -> dict[str, int]:
    """Map every playing character of the default layout to its note."""
    return DEFAULT_LAYOUT.notes_by_key()


def note_for_key(key: int | str) -> int | None:
    """Return the note a key plays on the default layout."""
    return DEFAULT_LAYOUT.note_for_key(key)


# -- held notes ---------------------------------------------------------------


class TypedNotes:
    """Which notes typed keys are holding, under one layout.

    `press` and `release` take Qt key codes (or characters) and answer with
    notes, so the window knows what to sound and what to silence.
    """

    def __init__(self, layout: KeyboardLayout | None = None) -> None:
        self._layout = layout or DEFAULT_LAYOUT
        self._held: set[int] = set()

    @property
    def layout(self) -> KeyboardLayout:
        """Which characters are on which keys."""
        return self._layout

    @layout.setter
    def layout(self, layout: KeyboardLayout) -> None:
        if layout == self._layout:
            return
        # A note held under the old layout has no key to release it under
        # the new one; whoever changes the layout lets go of them first.
        self._held.clear()
        self._layout = layout

    @property
    def held_notes(self) -> list[int]:
        """The notes typed keys are holding down, lowest first."""
        return sorted(self._held)

    def press(self, key: int | str) -> int | None:
        """Hold the key's note, returning it, or None for a key that plays nothing.

        A note already held (a key-down that arrives twice, say) is not
        re-struck.
        """
        note = self._layout.note_for_key(key)
        if note is None or note in self._held:
            return None
        self._held.add(note)
        return note

    def release(self, key: int | str) -> int | None:
        """Let go of the key's note, returning it, or None if it was not held."""
        note = self._layout.note_for_key(key)
        if note is None or note not in self._held:
            return None
        self._held.discard(note)
        return note

    def release_all(self) -> list[int]:
        """Let go of every held note, returning them lowest first.

        For when the window loses the keyboard: the key-up events for
        whatever is still down will go elsewhere.
        """
        notes = self.held_notes
        self._held.clear()
        return notes
