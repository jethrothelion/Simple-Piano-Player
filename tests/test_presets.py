"""Knob presets: keeping how the knobs are set, and getting it back.

Checked on the files they are kept in, on the knob panel a preset is taken
from and put back into, and on the menu a piano window offers them through.
"""

import json

import pytest
from PySide6.QtCore import QSettings

from pianoplayer import midi, presets
from pianoplayer.knob import KnobPanel, KnobSpec
from pianoplayer.player_window import (
    DELETE_PRESET_TEXT,
    KNOB_SPECS,
    KNOB_VALUES_TEXT,
    LOAD_PRESET_TEXT,
    OPEN_PRESETS_FOLDER_TEXT,
    RESET_KNOBS_TEXT,
    SAVE_PRESET_TEXT,
    PlayerWindow,
)

SPECS = [
    KnobSpec("warm", "Warm", default=25, settings_key="test_presets/warm"),
    KnobSpec("wide", "Wide", default=0, settings_key="test_presets/wide"),
    KnobSpec(
        "tilt",
        "Tilt",
        minimum=-50,
        maximum=50,
        default=0,
        settings_key="test_presets/tilt",
    ),
]


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    """Keep presets in a scratch folder, and start every knob at its default."""
    folder = tmp_path / "Presets"
    monkeypatch.setattr(presets, "presets_folder", lambda: folder)
    knob_keys = [spec.storage_key for spec in (*SPECS, *KNOB_SPECS)]
    knob_keys += [spec.range_key for spec in (*SPECS, *KNOB_SPECS)]

    def clean():
        stored = QSettings()
        for key in knob_keys:
            stored.remove(key)

    clean()
    yield folder
    clean()


@pytest.fixture
def window(monkeypatch):
    # A fake device cannot be opened, and the warning would block the test.
    monkeypatch.setattr(PlayerWindow, "_open_port", lambda self: None)
    window = PlayerWindow(midi.MidiDevice("Keys", midi.INPUT))
    yield window
    window.close()


def texts(menu):
    return [action.text() for action in menu.actions() if not action.isSeparator()]


# -- files -------------------------------------------------------------------


def test_presets_live_in_a_folder_of_their_own_under_documents(monkeypatch):
    monkeypatch.undo()  # the real folder, not this file's scratch one
    folder = presets.presets_folder()
    assert folder.parts[-2:] == ("PianoPlayer", "Presets")
    assert folder.is_absolute()


def test_a_preset_comes_back_as_it_was_saved(folder):
    saved = presets.save_preset("Bright", {"warm": 80, "tilt": -12.5})
    assert saved == folder / "Bright.json"
    assert presets.load_preset("Bright") == {"warm": 80.0, "tilt": -12.5}


def test_a_preset_file_is_plain_enough_to_read_and_share(folder):
    presets.save_preset("Bright", {"warm": 80, "tilt": -12.5})
    document = json.loads((folder / "Bright.json").read_text())
    assert document == {
        "format": 1,
        "name": "Bright",
        "knobs": {"tilt": -12.5, "warm": 80},
    }


def test_a_file_dropped_into_the_folder_is_a_preset(folder):
    folder.mkdir()
    (folder / "From a friend.json").write_text('{"knobs": {"warm": 33}}')
    (folder / "notes.txt").write_text("not a preset")
    assert presets.preset_names() == ["From a friend"]
    assert presets.load_preset("From a friend") == {"warm": 33.0}


def test_no_folder_yet_means_no_presets_not_an_error(folder):
    assert not folder.exists()
    assert presets.preset_names() == []
    assert presets.load_preset("Anything") == {}


def test_presets_are_listed_a_to_z_whatever_the_capitals():
    for name in ("mellow", "Bright", "ambient"):
        presets.save_preset(name, {"warm": 1})
    assert presets.preset_names() == ["ambient", "Bright", "mellow"]


def test_saving_under_a_name_already_taken_replaces_it():
    presets.save_preset("Bright", {"warm": 80})
    presets.save_preset("Bright", {"warm": 10})
    assert presets.preset_names() == ["Bright"]
    assert presets.load_preset("Bright") == {"warm": 10.0}


def test_a_name_is_tidied_into_one_any_system_will_take_as_a_file(folder):
    assert presets.clean_name("  Bright /  Wide ") == "Bright - Wide"
    assert presets.clean_name('..hidden: "loud"?\n') == "hidden- -loud--"
    assert (
        presets.save_preset("Bright/Wide", {"warm": 1}) == folder / "Bright-Wide.json"
    )
    assert presets.preset_names() == ["Bright-Wide"]
    assert list(folder.iterdir()) == [folder / "Bright-Wide.json"], "nothing escaped"


def test_a_name_windows_keeps_for_a_device_is_not_used_as_it_stands():
    # "Aux.json" is the AUX device on Windows, not a file, whatever the case
    # and whatever follows the first dot.
    assert presets.clean_name("Aux") == "Aux_"
    assert presets.clean_name("com1") == "com1_"
    assert presets.clean_name("NUL.bright") == "NUL_.bright"
    assert presets.clean_name("Aux send") == "Aux send"
    assert presets.clean_name("Console") == "Console"


def test_a_preset_needs_a_name():
    with pytest.raises(ValueError, match="needs a name"):
        presets.save_preset("   ", {"warm": 1})


def test_a_deleted_preset_is_gone_and_a_missing_one_is_empty():
    presets.save_preset("Bright", {"warm": 80})
    presets.delete_preset("Bright")
    presets.delete_preset("Bright")  # twice is fine
    assert presets.preset_names() == []
    assert presets.load_preset("Bright") == {}


def test_a_value_that_is_not_a_number_costs_only_itself(folder):
    folder.mkdir()
    (folder / "Odd.json").write_text(
        '{"knobs": {"warm": 80, "wide": "lots", "tilt": -5, "on": true}}'
    )
    assert presets.load_preset("Odd") == {"warm": 80.0, "tilt": -5.0}


@pytest.mark.parametrize(
    "text", ["", "not json at all", "[1, 2, 3]", '{"knobs": "loud"}', '{"name": "x"}']
)
def test_a_file_that_is_not_a_preset_loads_as_nothing(folder, text):
    folder.mkdir()
    (folder / "Broken.json").write_text(text)
    assert presets.load_preset("Broken") == {}


# -- the panel ---------------------------------------------------------------


def test_resetting_puts_every_knob_back_and_says_so():
    panel = KnobPanel(SPECS)
    panel.set_value("warm", 90)
    panel.set_value("tilt", -30)
    heard = []
    panel.value_changed.connect(lambda key, value: heard.append((key, value)))

    panel.reset_all()
    assert panel.base_values() == {"warm": 25, "wide": 0, "tilt": 0}
    assert heard == [("warm", 25), ("tilt", 0)], "only the ones that moved"
    assert SPECS[0].load() == 25, "and it is the default that is remembered"


def test_resetting_leaves_the_wiring_alone():
    panel = KnobPanel(SPECS)
    panel.set_mod_wheel("warm", True)
    panel.set_controller("wide", 21)
    panel.reset_all()
    assert panel.mod_wheel_keys == {"warm"}
    assert panel.controllers == {"wide": 21}
    panel.set_mod_wheel("warm", False)
    panel.set_controller("wide", None)


def test_applying_values_turns_the_knobs_as_if_by_hand():
    panel = KnobPanel(SPECS)
    heard = []
    panel.value_changed.connect(lambda key, value: heard.append((key, value)))
    panel.apply_values({"warm": 70, "tilt": 999, "gone": 5})
    assert panel.base_values() == {"warm": 70, "wide": 0, "tilt": 50}
    assert heard == [("warm", 70), ("tilt", 50)]
    assert SPECS[0].load() == 70


def test_a_preset_keeps_where_a_knob_is_set_not_where_the_wheel_has_it():
    panel = KnobPanel(SPECS)
    panel.set_value("warm", 40)
    panel.set_mod_wheel("warm", True)
    panel.set_modulation(1.0)
    assert panel.value("warm") == 100
    assert panel.base_values()["warm"] == 40
    panel.set_mod_wheel("warm", False)


# -- the window --------------------------------------------------------------


def test_the_menu_offers_saving_and_resetting_with_no_presets_yet(window):
    assert texts(window.preset_menu()) == [
        SAVE_PRESET_TEXT,
        OPEN_PRESETS_FOLDER_TEXT,
        KNOB_VALUES_TEXT,
        RESET_KNOBS_TEXT,
    ]


def test_saved_presets_sit_in_a_section_of_their_own_headed_load_preset(window):
    window.save_preset("Shimmer")
    window.save_preset("Bright")
    menu = window.preset_menu()
    assert texts(menu) == [
        SAVE_PRESET_TEXT,
        LOAD_PRESET_TEXT,
        "Bright",
        "Shimmer",
        DELETE_PRESET_TEXT,
        OPEN_PRESETS_FOLDER_TEXT,
        KNOB_VALUES_TEXT,
        RESET_KNOBS_TEXT,
    ]
    actions = menu.actions()
    heading = next(a for a in actions if a.text() == LOAD_PRESET_TEXT)
    assert not heading.isEnabled(), "a label, not something to click"
    assert actions[actions.index(heading) - 1].isSeparator()
    assert actions[actions.index(heading) + 3].isSeparator()


def test_a_saved_preset_brings_the_knobs_back(window):
    window.knobs.set_value("chorus", 60)
    window.knobs.set_value("tone", -20)
    window.save_preset("Shimmer")

    window.reset_knobs()
    assert window.knobs.base_values()["chorus"] == 0

    menu = window.preset_menu()
    assert texts(menu) == [
        SAVE_PRESET_TEXT,
        LOAD_PRESET_TEXT,
        "Shimmer",
        DELETE_PRESET_TEXT,
        OPEN_PRESETS_FOLDER_TEXT,
        KNOB_VALUES_TEXT,
        RESET_KNOBS_TEXT,
    ]
    (load,) = [action for action in menu.actions() if action.text() == "Shimmer"]
    load.trigger()
    assert window.knobs.base_values()["chorus"] == 60
    assert window.knobs.base_values()["tone"] == -20
    assert "Shimmer" in window.statusBar().currentMessage()


def test_saving_asks_for_a_name_and_cancelling_saves_nothing(window, monkeypatch):
    answer = ("Evening", True)
    monkeypatch.setattr(
        "pianoplayer.player_window.QInputDialog.getText", lambda *args: answer
    )
    window.save_preset()
    assert presets.preset_names() == ["Evening"]

    answer = ("Morning", False)
    window.save_preset()
    assert presets.preset_names() == ["Evening"]


def test_a_name_already_taken_is_asked_about_before_it_is_replaced(window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    window.knobs.set_value("delay", 10)
    window.save_preset("Echo")
    window.knobs.set_value("delay", 90)

    replies = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(
        "pianoplayer.player_window.QMessageBox.question",
        lambda *args: replies.pop(0),
    )
    window.save_preset("Echo")
    assert presets.load_preset("Echo")["delay"] == 10, "kept: the answer was no"
    window.save_preset("Echo")
    assert presets.load_preset("Echo")["delay"] == 90


def test_deleting_from_the_menu_forgets_the_preset_and_leaves_the_knobs(window):
    window.knobs.set_value("reverb", 77)
    window.save_preset("Hall")
    menu = window.preset_menu()
    (forget,) = [a for a in menu.actions() if a.text() == DELETE_PRESET_TEXT]
    (entry,) = forget.menu().actions()
    entry.trigger()
    assert presets.preset_names() == []
    assert window.knobs.base_values()["reverb"] == 77


def test_resetting_from_the_menu_puts_every_knob_at_its_default(window):
    window.knobs.set_value("volume", 150)
    window.knobs.set_value("octave", 2)
    (reset,) = [
        a for a in window.preset_menu().actions() if a.text() == RESET_KNOBS_TEXT
    ]
    reset.trigger()
    defaults = {knob_spec.key: knob_spec.default for knob_spec in KNOB_SPECS}
    assert window.knobs.base_values() == defaults
    assert window.piano_roll.octave_shift == 0, "what the knob drives followed"


def test_a_preset_shared_by_someone_else_loads_from_the_menu(window, folder):
    folder.mkdir()
    (folder / "Theirs.json").write_text('{"knobs": {"delay": 45, "no such knob": 9}}')
    (load,) = [a for a in window.preset_menu().actions() if a.text() == "Theirs"]
    load.trigger()
    assert window.knobs.base_values()["delay"] == 45


def test_a_file_that_is_not_a_preset_is_said_and_moves_nothing(window, folder):
    folder.mkdir()
    (folder / "Junk.json").write_text("not json")
    before = window.knobs.base_values()
    window.load_preset("Junk")
    assert window.knobs.base_values() == before
    assert "Junk.json" in window.statusBar().currentMessage()


def test_a_preset_that_cannot_be_written_is_said_not_lost_quietly(
    window, folder, monkeypatch
):
    folder.parent.joinpath("Presets").write_text("a file where the folder goes")
    warned = []
    monkeypatch.setattr(
        "pianoplayer.player_window.QMessageBox.warning",
        lambda _parent, title, _text: warned.append(title),
    )
    window.save_preset("Lost")
    assert warned == ["Preset not saved"]


def test_opening_the_folder_makes_it_and_shows_it(window, folder, monkeypatch):
    shown = []
    monkeypatch.setattr(
        "pianoplayer.player_window.QDesktopServices.openUrl",
        lambda url: shown.append(url.toLocalFile()),
    )
    window.open_presets_folder()
    assert folder.is_dir()
    assert shown == [str(folder)]
