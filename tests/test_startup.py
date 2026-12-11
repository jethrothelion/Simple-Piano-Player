"""Starting up: the device browser first, the instrument when it is needed.

Nothing is loaded until a keyboard is opened. Until then the browser's
selector only says which instrument that will be; after, picking another
swaps it in at once.
"""

import pytest
from PySide6.QtCore import QSettings

from pianoplayer import loader, midi, sfz, sound
from pianoplayer.player_window import PlayerWindow
from pianoplayer.settings import (
    NoteLaneSettings,
    PianoRollSettings,
    RecordingSettings,
    SoundSettings,
)
from pianoplayer.ui import MainWindow

INSTRUMENT_KEYS = (
    loader.INSTRUMENT_SETTINGS_KEY,
    loader.FOLDERS_SETTINGS_KEY,
    loader.RECENT_SETTINGS_KEY,
)


@pytest.fixture
def library(tmp_path):
    """Build two instruments in a folder the catalog searches."""
    root = tmp_path / "library"
    root.mkdir()
    (root / "Grand.sfz").write_text("<region> sample=a.wav\n")
    (root / "Upright.sfz").write_text("<region> sample=b.wav\n")
    settings = QSettings()
    for key in INSTRUMENT_KEYS:
        settings.remove(key)
    loader.add_search_folder(root)
    yield root
    for key in INSTRUMENT_KEYS:
        settings.remove(key)


@pytest.fixture
def loads(monkeypatch):
    """Stand in for the loader and the MIDI ports; return what was loaded.

    An engine comes back built but never started, so no test needs a sound
    card, and a path with "broken" in its name refuses to load.
    """
    loaded = []

    def load(path, config=None, *, show_progress=True):
        if path is None or "broken" in path.name:
            raise loader.InstrumentError(f"cannot load {path}")
        loaded.append(path)
        return sound.SoundEngine(sfz.parse(path), sound.EngineConfig(preload=False))

    monkeypatch.setattr(loader, "load_sound_engine", load)
    monkeypatch.setattr(
        midi, "list_inputs", lambda: [midi.MidiDevice("Keys 49", midi.INPUT)]
    )
    monkeypatch.setattr(PlayerWindow, "_open_port", lambda self: None)
    return loaded


@pytest.fixture
def warned(monkeypatch):
    warnings = []
    monkeypatch.setattr(
        "pianoplayer.ui.QMessageBox.warning",
        lambda _parent, title, _text: warnings.append(title),
    )
    return warnings


def pick(browser, path):
    """Choose an instrument in the browser's selector, as a click would."""
    browser.instrument_combo.setCurrentIndex(browser._index_of(path))


def open_keyboard(browser):
    """Click the one device in the list, and return the window it opened."""
    browser._open_device(browser.device_list.item(0))
    return browser._player_windows[-1]


def test_nothing_is_loaded_until_a_keyboard_is_opened(library, loads):
    browser = MainWindow(instrument=library / "Grand.sfz")
    assert loads == []
    assert browser.engine is None
    assert browser.instrument_combo.currentData() == library / "Grand.sfz"
    assert "loads when you open a keyboard" in browser.instrument_label.text()

    window = open_keyboard(browser)
    assert loads == [library / "Grand.sfz"]
    assert window._engine is browser.engine is not None
    assert "Playing" in browser.instrument_label.text()
    window.close()


def test_the_selector_offers_every_instrument_the_catalog_knows(library, loads):
    browser = MainWindow(instrument=library / "Grand.sfz")
    offered = [
        browser.instrument_combo.itemData(index)
        for index in range(browser.instrument_combo.count())
    ]
    assert offered == [entry.path for entry in loader.catalog()]
    assert library / "Upright.sfz" in offered


def test_picking_a_sound_before_any_keyboard_only_notes_it(library, loads):
    browser = MainWindow(instrument=library / "Grand.sfz")
    pick(browser, library / "Upright.sfz")
    assert loads == [], "noted, not loaded"
    assert loader.remembered_instrument() == library / "Upright.sfz"

    window = open_keyboard(browser)
    assert loads == [library / "Upright.sfz"]
    window.close()


def test_picking_a_sound_with_a_keyboard_open_swaps_it_in(library, loads):
    browser = MainWindow(instrument=library / "Grand.sfz")
    window = open_keyboard(browser)
    first = browser.engine

    pick(browser, library / "Upright.sfz")
    assert loads == [library / "Grand.sfz", library / "Upright.sfz"]
    assert browser.engine is not first
    assert window._engine is browser.engine
    window.close()


def test_a_second_keyboard_shares_the_instrument_already_loaded(
    library, loads, monkeypatch
):
    monkeypatch.setattr(
        midi,
        "list_inputs",
        lambda: [
            midi.MidiDevice("Keys 49", midi.INPUT),
            midi.MidiDevice("Pads", midi.INPUT),
        ],
    )
    browser = MainWindow(instrument=library / "Grand.sfz")
    browser._open_device(browser.device_list.item(0))
    browser._open_device(browser.device_list.item(1))
    one, two = browser._player_windows
    assert loads == [library / "Grand.sfz"]
    assert one._engine is two._engine
    one.close()
    two.close()


def test_an_instrument_that_will_not_load_is_said_once(library, loads, warned):
    broken = library / "broken.sfz"
    broken.write_text("<region> sample=c.wav\n")
    browser = MainWindow(instrument=broken)

    window = open_keyboard(browser)
    assert warned == ["Could not load instrument"]
    assert window._engine is None, "the keyboard still opens, silent"
    assert "would not load" in browser.instrument_label.text()
    window.close()
    browser._player_windows.clear()

    open_keyboard(browser).close()
    assert len(warned) == 1, "not again for every keyboard"


def test_picking_another_after_a_failure_is_tried_afresh(library, loads, warned):
    broken = library / "broken.sfz"
    broken.write_text("<region> sample=c.wav\n")
    browser = MainWindow(instrument=broken)
    window = open_keyboard(browser)

    pick(browser, library / "Grand.sfz")
    assert loads == [library / "Grand.sfz"]
    assert window._engine is browser.engine is not None
    window.close()


def test_with_no_device_the_keyboard_still_opens(library, loads, monkeypatch):
    monkeypatch.setattr(midi, "list_inputs", lambda: [])
    browser = MainWindow(instrument=library / "Grand.sfz")
    assert browser.device_list.count() == 1

    window = open_keyboard(browser)
    assert window.device == midi.NO_DEVICE
    assert window._engine is browser.engine is not None
    assert window._typing_enabled

    # Clicked again, it is the same window brought forward, not a second.
    assert open_keyboard(browser) is window
    assert len(browser._player_windows) == 1
    window.close()


def test_a_keyboard_with_no_device_opens_no_port(monkeypatch):
    opened = []
    monkeypatch.setattr(midi, "open_input", lambda *args: opened.append(args))
    window = PlayerWindow(midi.NO_DEVICE)
    assert opened == []
    assert window._port is None
    assert "typing keyboard or the mouse" in window.statusBar().currentMessage()

    window.piano_roll.note_on(60, 100)
    window.piano_roll.note_off(60)
    window.close()


def test_with_nothing_asked_for_the_remembered_instrument_waits(library, loads):
    loader.remember_instrument(library / "Upright.sfz")
    browser = MainWindow()
    assert browser.instrument_combo.currentData() == library / "Upright.sfz"
    assert loads == []


def test_quit_closes_the_keyboards_as_well_as_the_browser(library, loads):
    browser = MainWindow(instrument=library / "Grand.sfz")
    browser.show()
    keyboard = open_keyboard(browser)
    assert keyboard.isVisible()
    browser.quit_action.trigger()
    assert not browser.isVisible()
    assert not keyboard.isVisible(), "a keyboard left open keeps the app running"


# -- a settings file edited by hand ------------------------------------------


@pytest.mark.parametrize(
    ("loads_settings", "key", "field"),
    [
        (PianoRollSettings.load, "piano_roll/first_note", "first_note"),
        (NoteLaneSettings.load, "note_lane/speed", "speed"),
        (RecordingSettings.load, "recording/tempo_bpm", "tempo_bpm"),
        (SoundSettings.load, "sound/min_velocity", "min_velocity"),
    ],
)
@pytest.mark.parametrize("slip", ["fast", "", "12 or so"])
def test_a_number_that_is_not_one_falls_back_to_the_default(
    loads_settings, key, field, slip
):
    """It used to raise, and no window that read the setting would open."""
    QSettings().setValue(key, slip)
    try:
        loaded = loads_settings()
    finally:
        QSettings().remove(key)
    assert getattr(loaded, field) == getattr(type(loaded)(), field)


def test_a_key_range_the_dialog_could_not_make_falls_back_to_all_88():
    for first, last in ((72, 48), (60, 64), (0, 127)):
        QSettings().setValue("piano_roll/first_note", first)
        QSettings().setValue("piano_roll/last_note", last)
        try:
            loaded = PianoRollSettings.load()
        finally:
            QSettings().remove("piano_roll/first_note")
            QSettings().remove("piano_roll/last_note")
        assert (loaded.first_note, loaded.last_note) == (21, 108)
