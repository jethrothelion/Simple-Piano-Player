"""Playing from the typing keyboard, and the buttons that switch things on.

The key map is checked as a map -- `1` lowest, `/` highest, every key one
semitone on, and the same again for every other layout -- and the held
notes on what it holds and lets go of. The button bar is checked on what it
remembers and what it tells the window.
"""

import pytest
from PySide6.QtCore import QSettings, Qt

from pianoplayer import midi
from pianoplayer.settings import PianoRollSettings, SettingsDialog, SoundSettings
from pianoplayer.toolbar import ButtonBar, ButtonSpec
from pianoplayer.typing_keyboard import (
    BASE_NOTE,
    DEFAULT_LAYOUT,
    KEY_ROWS,
    KeyboardLayout,
    TypedNotes,
    layout_named,
    layouts,
    note_for_key,
    notes_by_key,
    register_layout,
)

# -- the map -----------------------------------------------------------------


def test_the_rows_run_from_1_to_slash():
    assert KEY_ROWS[0][0] == "1"
    assert KEY_ROWS[-1][-1] == "/"


def test_every_key_is_one_semitone_on_from_the_last():
    mapping = notes_by_key()
    order = "".join(KEY_ROWS)
    assert list(mapping) == list(order)
    notes = [mapping[char] for char in order]
    assert notes == list(range(BASE_NOTE, BASE_NOTE + len(order)))


def test_1_is_the_lowest_and_slash_the_highest():
    mapping = notes_by_key()
    assert mapping["1"] == min(mapping.values())
    assert mapping["/"] == max(mapping.values())


def test_the_a_key_is_middle_c_and_each_upper_row_is_an_octave():
    assert note_for_key("a") == 60
    assert midi.note_name(note_for_key("1")) == "C2"
    assert midi.note_name(note_for_key("q")) == "C3"
    assert midi.note_name(note_for_key("=")) == "B2"
    assert midi.note_name(note_for_key("]")) == "B3"


def test_qt_key_codes_map_the_same_as_characters():
    assert note_for_key(Qt.Key.Key_A) == note_for_key("a")
    assert note_for_key(Qt.Key.Key_1) == note_for_key("1")
    assert note_for_key(Qt.Key.Key_Slash) == note_for_key("/")
    assert note_for_key(Qt.Key.Key_BracketRight) == note_for_key("]")
    assert note_for_key(Qt.Key.Key_Apostrophe) == note_for_key("'")


def test_keys_that_play_nothing_say_so():
    assert note_for_key("`") is None
    assert note_for_key(Qt.Key.Key_Space) is None
    assert note_for_key(Qt.Key.Key_Exclam) is None  # Shift+1


# -- held notes ---------------------------------------------------------------


@pytest.fixture
def keyboard():
    return TypedNotes()


def test_press_and_release_answer_with_the_note(keyboard):
    assert keyboard.press(Qt.Key.Key_A) == 60
    assert keyboard.held_notes == [60]
    assert keyboard.release(Qt.Key.Key_A) == 60
    assert keyboard.held_notes == []


def test_a_key_already_down_is_not_struck_twice(keyboard):
    assert keyboard.press(Qt.Key.Key_Q) == 48
    assert keyboard.press(Qt.Key.Key_Q) is None
    assert keyboard.held_notes == [48]


def test_releasing_what_was_never_held_plays_nothing(keyboard):
    assert keyboard.release(Qt.Key.Key_Z) is None
    assert keyboard.release(Qt.Key.Key_Space) is None


def test_release_all_hands_back_everything_lowest_first(keyboard):
    keyboard.press(Qt.Key.Key_Slash)
    keyboard.press(Qt.Key.Key_1)
    keyboard.press(Qt.Key.Key_A)
    assert keyboard.release_all() == [36, 60, 80]
    assert keyboard.held_notes == []
    assert keyboard.release_all() == []


# -- the buttons -------------------------------------------------------------


def specs():
    return [
        ButtonSpec(
            key="toggle",
            label="Toggle",
            checkable=True,
            settings_key="tests/toggle",
        ),
        ButtonSpec(key="fire", label="Fire", pin_right=True),
    ]


@pytest.fixture
def clean_settings(qt_app):
    QSettings().remove("tests/toggle")
    yield
    QSettings().remove("tests/toggle")


def test_a_button_reports_its_key(clean_settings):
    bar = ButtonBar(specs())
    heard = []
    bar.triggered.connect(lambda key, checked: heard.append((key, checked)))

    bar.action("fire").trigger()
    bar.action("toggle").trigger()
    assert heard == [("fire", False), ("toggle", True)]


def test_a_checkable_button_remembers_its_state(clean_settings):
    bar = ButtonBar(specs())
    assert bar.is_checked("toggle") is False
    bar.action("toggle").trigger()
    assert bar.is_checked("toggle") is True

    again = ButtonBar(specs())
    assert again.is_checked("toggle") is True
    assert again.states() == {"toggle": True}


def test_set_checked_can_stay_quiet(clean_settings):
    bar = ButtonBar(specs())
    heard = []
    bar.triggered.connect(lambda key, checked: heard.append((key, checked)))

    bar.set_checked("toggle", True, notify=False)
    assert heard == []
    assert bar.is_checked("toggle") is True
    assert ButtonBar(specs()).is_checked("toggle") is True

    bar.set_checked("toggle", False)
    assert heard == [("toggle", False)]


def test_a_plain_button_cannot_be_checked(clean_settings):
    bar = ButtonBar(specs())
    bar.set_checked("fire", True)
    assert bar.is_checked("fire") is False
    assert "fire" not in bar.states()


# -- the layouts -------------------------------------------------------------


def test_every_layout_has_four_rows_of_distinct_playing_keys():
    for layout in layouts():
        assert len(layout.rows) == 4, layout.key
        playing = list(layout.notes_by_key())
        assert len(set(playing)) == len(playing), f"{layout.key} repeats a key"
        assert " " not in playing


def test_every_layout_is_one_run_of_semitones_from_its_first_key():
    """Each position plays the same note on every layout, silent keys included."""
    for layout in layouts():
        mapping = layout.notes_by_key()
        expected = {
            char: BASE_NOTE + index
            for index, char in enumerate(layout.order)
            if char != " "
        }
        assert mapping == expected, layout.key
        first, last = layout.order[0], layout.order[-1]
        assert mapping[first] == min(mapping.values())
        assert mapping[last] == max(mapping.values())


def test_every_key_on_every_layout_answers_to_its_qt_code():
    """Each character resolves to a distinct Qt key code that plays it."""
    for layout in layouts():
        seen = set()
        for char, note in layout.notes_by_key().items():
            code = ord(char.upper()) if len(char.upper()) == 1 else ord(char)
            assert layout.note_for_key(code) == note, (layout.key, char)
            assert code not in seen, (layout.key, char)
            seen.add(code)


def test_accented_and_sharp_s_keys_resolve_the_way_qt_reports_them():
    azerty, qwertz = layout_named("azerty"), layout_named("qwertz")
    assert azerty.note_for_key(Qt.Key.Key_Eacute) == azerty.note_for_key("é")
    assert azerty.note_for_key(Qt.Key.Key_Ampersand) == BASE_NOTE
    assert azerty.note_for_key(Qt.Key.Key_Ugrave) == azerty.note_for_key("ù")
    assert qwertz.note_for_key(Qt.Key.Key_ssharp) == qwertz.note_for_key("ß")
    assert qwertz.note_for_key(Qt.Key.Key_Udiaeresis) == qwertz.note_for_key("ü")


def test_a_dead_key_is_drawn_but_plays_nothing():
    azerty = layout_named("azerty")
    assert " " in azerty.rows[1]
    assert azerty.note_for_key(Qt.Key.Key_Dead_Circumflex) is None
    # It keeps its place in the run: p and $ are a whole tone apart, and the
    # semitone between them is the one that cannot be played.
    assert azerty.note_for_key("$") == azerty.note_for_key("p") + 2
    assert azerty.note_for_key("$") == note_for_key("]")  # same as QWERTY


def test_the_same_position_plays_the_same_note_on_every_layout():
    """The home-row key under the left little finger is middle C everywhere."""
    for layout in layouts():
        assert layout.note_for_key(layout.rows[2][0]) == 60, layout.key


def test_layout_named_falls_back_to_the_default():
    assert layout_named("dvorak").name == "Dvorak"
    assert layout_named("no-such-layout") is DEFAULT_LAYOUT
    assert layout_named(None) is DEFAULT_LAYOUT


def test_switching_layouts_and_lets_go_of_what_it_held(keyboard):
    keyboard.press(Qt.Key.Key_Q)
    keyboard.layout = layout_named("dvorak")
    assert keyboard.held_notes == []
    # On Dvorak the key under the left ring finger of the top letter row is ,
    assert keyboard.press(Qt.Key.Key_Comma) == 48 + 1
    assert keyboard.press(Qt.Key.Key_Q) == 72  # q sits on Dvorak's bottom row


def test_the_layout_is_a_piano_roll_setting_that_round_trips(qt_app):
    QSettings().remove("piano_roll/typing_layout")
    assert PianoRollSettings.load().typing_layout == DEFAULT_LAYOUT.key

    PianoRollSettings(typing_layout="colemak").save()
    assert PianoRollSettings.load().typing_layout == "colemak"

    QSettings().setValue("piano_roll/typing_layout", "gone")
    assert PianoRollSettings.load().typing_layout == DEFAULT_LAYOUT.key
    QSettings().remove("piano_roll/typing_layout")


def test_the_settings_dialog_offers_every_layout(qt_app):
    dialog = SettingsDialog(PianoRollSettings(typing_layout="qwertz"), SoundSettings())
    names = [
        dialog.layout_combo.itemText(i) for i in range(dialog.layout_combo.count())
    ]
    assert names == [layout.name for layout in layouts()]
    assert dialog.layout_combo.currentData() == "qwertz"

    heard = []
    dialog.settings_changed.connect(lambda s: heard.append(s.typing_layout))
    dialog.layout_combo.setCurrentIndex(dialog.layout_combo.findData("dvorak"))
    assert heard == ["dvorak"]
    assert dialog.settings.typing_layout == "dvorak"
    QSettings().remove("piano_roll/typing_layout")


def test_a_layout_needs_only_its_rows():
    custom = KeyboardLayout("test", "Test", ("12", "qw", "as", "zx"))
    assert custom.notes_by_key() == {
        "1": 36,
        "2": 37,
        "q": 38,
        "w": 39,
        "a": 40,
        "s": 41,
        "z": 42,
        "x": 43,
    }


def test_a_layout_can_have_its_own_start_and_key_codes():
    """A three-row board starting on middle C, with one odd key."""
    ortho = KeyboardLayout(
        "ortho",
        "Ortho",
        ("qwe", "asd", "zx§"),
        base_note=60,
        key_codes={"§": 12345},
    )
    assert ortho.note_for_key("q") == 60
    assert ortho.note_for_key("§") == 68
    assert ortho.note_for_key(12345) == 68
    assert TypedNotes(ortho).press(12345) == 68


def test_a_layout_can_deal_notes_its_own_way():
    """A mapper that puts white notes on the bottom row and black above it."""

    def piano_style(rows, base_note):
        whites = [
            n for n in range(base_note, base_note + 24) if not midi.is_black_key(n)
        ]
        blacks = [n for n in range(base_note, base_note + 24) if midi.is_black_key(n)]
        upper, lower = rows
        mapping = dict(zip(lower, whites, strict=False))
        mapping.update(zip(upper, blacks, strict=False))
        return mapping

    two_rows = KeyboardLayout(
        "piano", "Piano", ("wetyu", "asdfghj"), base_note=60, mapper=piano_style
    )
    assert two_rows.note_for_key("a") == 60
    assert two_rows.note_for_key("s") == 62
    assert two_rows.note_for_key("w") == 61


def test_a_layout_is_checked_when_it_is_made():
    with pytest.raises(ValueError, match="no rows"):
        KeyboardLayout("empty", "Empty", ())


def test_registering_a_layout_makes_it_available_everywhere(qt_app):
    before = [layout.key for layout in layouts()]
    try:
        added = register_layout(KeyboardLayout("extra", "Extra", ("12", "qw")))
        assert layout_named("extra") is added
        assert layouts()[-1] is added
        dialog = SettingsDialog(PianoRollSettings(), SoundSettings())
        names = [
            dialog.layout_combo.itemText(i) for i in range(dialog.layout_combo.count())
        ]
        assert names[-1] == "Extra"
        PianoRollSettings(typing_layout="extra").save()
        assert PianoRollSettings.load().typing_layout == "extra"
    finally:
        from pianoplayer import typing_keyboard

        typing_keyboard._REGISTRY.pop("extra", None)
        QSettings().remove("piano_roll/typing_layout")
    assert [layout.key for layout in layouts()] == before
