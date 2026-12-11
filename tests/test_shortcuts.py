"""Keyboard shortcuts: the table of them, the settings tab, and the window.

Checked on what is remembered, on what the Shortcuts tab will and will not
take, and on a piano window's actions actually answering to the new keys.
"""

import pytest
from PySide6.QtCore import QSettings

from pianoplayer import midi, shortcuts
from pianoplayer.player_window import BUTTON_SPECS, PlayerWindow
from pianoplayer.settings import PianoRollSettings, SettingsDialog, SoundSettings


@pytest.fixture(autouse=True)
def clean_settings():
    QSettings().remove(shortcuts.SETTINGS_GROUP)
    yield
    QSettings().remove(shortcuts.SETTINGS_GROUP)


@pytest.fixture
def dialog():
    return SettingsDialog(PianoRollSettings(), SoundSettings())


@pytest.fixture
def window(monkeypatch):
    # A fake device cannot be opened, and the warning would block the test.
    monkeypatch.setattr(PlayerWindow, "_open_port", lambda self: None)
    window = PlayerWindow(midi.MidiDevice("Keys", midi.INPUT))
    yield window
    window.close()


def key_of(action):
    return action.shortcut().toString()


# -- the table ---------------------------------------------------------------


def test_every_shortcut_starts_as_the_table_says():
    assert shortcuts.load() == shortcuts.defaults()
    assert shortcuts.default_for("record") == "Ctrl+R"
    assert shortcuts.default_for("settings") == "", "some start with none"


def test_every_toolbar_button_can_be_given_a_shortcut():
    offered = {spec.key for spec in shortcuts.SHORTCUT_SPECS}
    assert {spec.key for spec in BUTTON_SPECS} <= offered
    for spec in BUTTON_SPECS:
        assert (spec.shortcut or "") == shortcuts.default_for(spec.key)


def test_changed_shortcuts_are_remembered_and_defaults_are_not_written():
    changed = {**shortcuts.defaults(), "record": "F9", "play": ""}
    shortcuts.save(changed)
    assert shortcuts.load() == changed
    stored = QSettings()
    stored.beginGroup(shortcuts.SETTINGS_GROUP)
    assert sorted(stored.childKeys()) == ["play", "record"]
    stored.endGroup()


def test_a_bare_letter_plays_a_note_and_a_function_key_does_not():
    for taken in ("A", "Shift+A", "5", "/"):
        assert shortcuts.plays_a_note(taken), taken
    for free in ("Ctrl+A", "Alt+5", "Meta+/", "F5", "Shift+F5", ""):
        assert not shortcuts.plays_a_note(free), free


def test_a_stored_key_that_would_play_a_note_falls_back_to_the_default():
    QSettings().setValue(f"{shortcuts.SETTINGS_GROUP}/record", "R")
    assert shortcuts.load()["record"] == "Ctrl+R"


# -- the settings tab --------------------------------------------------------


def test_the_tab_has_a_box_for_every_shortcut_showing_what_is_set(dialog):
    titles = [dialog.tabs.tabText(index) for index in range(dialog.tabs.count())]
    assert "Shortcuts" in titles
    assert list(dialog.shortcut_edits) == [
        spec.key for spec in shortcuts.SHORTCUT_SPECS
    ]
    assert dialog.shortcut_edits["clip"].keySequence().toString() == "Ctrl+S"
    assert dialog.shortcut_edits["settings"].keySequence().isEmpty()


def test_setting_a_shortcut_remembers_it_and_says_so(dialog):
    heard = []
    dialog.shortcuts_changed.connect(heard.append)
    dialog.set_shortcut("record", "f9")
    assert dialog.shortcuts["record"] == "F9"
    assert heard[-1]["record"] == "F9"
    assert shortcuts.load()["record"] == "F9"
    assert dialog.shortcut_edits["record"].keySequence().toString() == "F9"


def test_typing_into_a_box_is_setting_the_shortcut(dialog):
    from PySide6.QtGui import QKeySequence

    edit = dialog.shortcut_edits["presets"]
    edit.setKeySequence(QKeySequence("Ctrl+E"))
    edit.editingFinished.emit()
    assert dialog.shortcuts["presets"] == "Ctrl+E"


def test_clearing_a_box_leaves_the_action_with_no_shortcut(dialog):
    dialog.set_shortcut("typing", "")
    assert dialog.shortcuts["typing"] == ""
    assert shortcuts.load()["typing"] == ""


def test_a_key_that_plays_a_note_is_refused_and_said_why(dialog):
    heard = []
    dialog.shortcuts_changed.connect(heard.append)
    dialog.set_shortcut("record", "R")
    assert dialog.shortcuts["record"] == "Ctrl+R", "left as it was"
    assert dialog.shortcut_edits["record"].keySequence().toString() == "Ctrl+R"
    assert heard == []
    assert "plays a note" in dialog.shortcuts_hint.text()


def test_a_key_already_in_use_is_taken_from_what_had_it(dialog):
    dialog.set_shortcut("presets", "Ctrl+S")
    assert dialog.shortcuts["presets"] == "Ctrl+S"
    assert dialog.shortcuts["clip"] == "", "one key cannot do both"
    assert dialog.shortcut_edits["clip"].keySequence().isEmpty()
    assert "Save previous MIDI" in dialog.shortcuts_hint.text()


def test_restoring_defaults_puts_the_shortcuts_back(dialog):
    from PySide6.QtWidgets import QDialogButtonBox

    dialog.set_shortcut("record", "F9")
    dialog.set_shortcut("typing", "")
    buttons = dialog.findChild(QDialogButtonBox)
    buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).click()
    assert dialog.shortcuts == shortcuts.defaults()
    assert shortcuts.load() == shortcuts.defaults()


# -- the window --------------------------------------------------------------


def test_a_window_opens_with_the_shortcuts_that_were_saved(monkeypatch):
    shortcuts.save({**shortcuts.defaults(), "record": "F9", "pause": "F10"})
    monkeypatch.setattr(PlayerWindow, "_open_port", lambda self: None)
    window = PlayerWindow(midi.MidiDevice("Keys", midi.INPUT))
    assert key_of(window.buttons.action("record")) == "F9"
    assert window.playback_bar.pause_button.shortcut().toString() == "F10"
    assert "F10" in window.playback_bar.pause_button.toolTip()
    window.close()


def test_changing_shortcuts_in_settings_rebinds_the_open_window(window):
    window.show_settings()
    dialog = window._settings_dialog
    dialog.set_shortcut("record", "F9")
    dialog.set_shortcut("clip_as", "Ctrl+Alt+S")
    dialog.set_shortcut("presets", "Ctrl+E")
    dialog.set_shortcut("typing", "")
    assert key_of(window.buttons.action("record")) == "F9"
    assert key_of(window.save_clip_as_action) == "Ctrl+Alt+S"
    assert key_of(window.buttons.action("presets")) == "Ctrl+E"
    assert key_of(window.buttons.action("typing")) == ""
    assert key_of(window.buttons.action("play")) == "Ctrl+O", "untouched"
    dialog.close()


def test_a_rebound_key_does_what_the_button_does(window):
    window.apply_shortcuts({**shortcuts.defaults(), "record": "F9"})
    assert not window.recording
    window.buttons.action("record").trigger()
    assert window.recording
    window.buttons.action("record").trigger()
    assert not window.recording
