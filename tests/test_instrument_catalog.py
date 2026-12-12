"""Several SFZs, offered from one list: the catalog and the selector on it."""

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QDesktopServices

from pianoplayer import loader
from pianoplayer.settings import (
    BUNDLED_FOLDER_PREFIX,
    MEMORY_DOWNSCALE,
    MEMORY_LAZY,
    MEMORY_RAM,
    NO_INSTRUMENTS_TEXT,
    PianoRollSettings,
    SettingsDialog,
    SoundSettings,
)

INSTRUMENT_KEYS = (
    loader.INSTRUMENT_SETTINGS_KEY,
    loader.FOLDERS_SETTINGS_KEY,
    loader.RECENT_SETTINGS_KEY,
)


@pytest.fixture(autouse=True)
def clean_instrument_settings():
    """Each test starts with no folders, no recents and nothing remembered."""
    settings = QSettings()
    for key in INSTRUMENT_KEYS:
        settings.remove(key)
    yield
    for key in INSTRUMENT_KEYS:
        settings.remove(key)


@pytest.fixture
def library(tmp_path):
    """Build a small library: two variants of one piano, one nested deeper."""
    root = tmp_path / "library"
    (root / "Grand" / "sfz_daw").mkdir(parents=True)
    (root / "Grand" / "Grand.sfz").write_text("<region> sample=a.wav\n")
    (root / "Grand" / "sfz_daw" / "Grand bright.sfz").write_text(
        "<region> sample=b.wav\n"
    )
    (root / "Upright.sfz").write_text("<region> sample=c.wav\n")
    return root


@pytest.fixture
def stray(tmp_path):
    """Make an SFZ sitting on its own, outside every folder that is searched."""
    path = tmp_path / "elsewhere" / "Stray.sfz"
    path.parent.mkdir()
    path.write_text("<region> sample=d.wav\n")
    return path


def paths(entries):
    return [entry.path for entry in entries]


# -- search folders ----------------------------------------------------------


def test_search_folders_are_remembered_in_order_and_once(library, tmp_path):
    other = tmp_path / "other"
    assert loader.search_folders() == []
    assert loader.add_search_folder(library)
    assert loader.add_search_folder(other)
    assert not loader.add_search_folder(library), "already listed"
    assert loader.search_folders() == [library, other]

    loader.remove_search_folder(library)
    assert loader.search_folders() == [other]
    loader.remove_search_folder(other)
    assert loader.search_folders() == [], "an emptied list reads back empty"


def test_the_bundled_folder_is_never_a_search_folder():
    assert not loader.add_search_folder(loader.ASSETS_DIR)
    assert loader.search_folders() == []


def test_one_folder_reads_back_as_a_list_not_a_string(library):
    """QSettings hands a one-item list back as a bare string on some backends."""
    loader.add_search_folder(library)
    assert loader.search_folders() == [library]


# -- the catalog ---------------------------------------------------------------


def test_folder_instruments_are_labelled_by_their_path_within_the_folder(library):
    loader.add_search_folder(library)
    from_folder = [e for e in loader.catalog() if e.source == loader.SOURCE_FOLDER]
    assert [e.label for e in from_folder] == [
        "Upright",
        "Grand/Grand",
        "Grand/sfz_daw/Grand bright",
    ], "shallowest first, then A-Z, and variants read apart"
    assert all(e.root == library for e in from_folder)


def test_entries_know_their_library_folder(library):
    loader.add_search_folder(library)
    by_label = {e.label: e for e in loader.catalog() if e.root == library}
    assert by_label["Upright"].library is None
    assert by_label["Upright"].short_label == "Upright"
    assert by_label["Grand/Grand"].library == "Grand"
    assert by_label["Grand/Grand"].short_label == "Grand"
    assert by_label["Grand/sfz_daw/Grand bright"].library == "Grand"
    assert by_label["Grand/sfz_daw/Grand bright"].short_label == "sfz_daw/Grand bright"


def test_a_library_is_headed_once_in_the_selector(library):
    loader.add_search_folder(library)
    box = dialog()
    combo = box.instrument_combo
    headings = [
        combo.itemText(i).strip()
        for i in range(combo.count())
        if combo.itemData(i) is None and combo.itemText(i).strip()
    ]
    assert headings.count("Grand") == 1
    assert headings.index("Search folders") < headings.index("Grand")
    shown = [
        combo.itemText(i).strip()
        for i in range(combo.count())
        if combo.itemData(i) is not None and combo.itemData(i).is_relative_to(library)
    ]
    assert "sfz_daw/Grand bright" in shown, "the library folder is not repeated"


def test_bundled_instruments_come_first_and_the_default_is_among_them():
    bundled = [e for e in loader.catalog() if e.source == loader.SOURCE_BUNDLED]
    default = loader.find_default_instrument()
    if default is None:
        pytest.skip("no bundled instrument")
    assert loader.catalog()[: len(bundled)] == bundled
    assert default in paths(bundled)


def test_recent_files_are_offered_newest_first_while_they_exist(stray, tmp_path):
    gone = tmp_path / "gone.sfz"
    gone.write_text("<region> sample=e.wav\n")
    loader.remember_recent(gone)
    loader.remember_recent(stray)
    recent = [e for e in loader.catalog() if e.source == loader.SOURCE_RECENT]
    assert paths(recent) == [stray, gone]
    assert recent[0].label == "Stray"

    gone.unlink()
    recent = [e for e in loader.catalog() if e.source == loader.SOURCE_RECENT]
    assert paths(recent) == [stray], "a deleted file drops out"


def test_reopening_a_recent_file_moves_it_to_the_top(stray, tmp_path):
    other = tmp_path / "other.sfz"
    other.write_text("<region> sample=f.wav\n")
    loader.remember_recent(stray)
    loader.remember_recent(other)
    loader.remember_recent(stray)
    assert loader.recent_instruments() == [stray, other]


def test_the_recent_list_is_capped(tmp_path):
    files = []
    for index in range(loader.MAX_RECENT + 3):
        path = tmp_path / f"{index}.sfz"
        path.write_text("<region> sample=x.wav\n")
        loader.remember_recent(path)
        files.append(path)
    assert loader.recent_instruments() == list(reversed(files))[: loader.MAX_RECENT]


def test_files_the_scan_already_finds_are_not_remembered_as_recent(library):
    loader.add_search_folder(library)
    loader.remember_recent(library / "Upright.sfz")
    assert loader.recent_instruments() == []

    bundled = loader.find_default_instrument()
    if bundled is not None:
        loader.remember_recent(bundled)
        assert loader.recent_instruments() == []


def test_a_file_reachable_two_ways_is_offered_once(library):
    """Recorded as recent before its folder was added: the folder wins."""
    target = library / "Upright.sfz"
    loader.remember_recent(target)
    loader.add_search_folder(library)
    matches = [e for e in loader.catalog() if e.path == target]
    assert len(matches) == 1
    assert matches[0].source == loader.SOURCE_FOLDER


# -- the selector -------------------------------------------------------------


def dialog(instrument=None):
    return SettingsDialog(PianoRollSettings(), SoundSettings(), instrument)


def test_the_selector_lists_the_catalog_and_shows_what_is_loaded(library):
    loader.add_search_folder(library)
    current = library / "Grand" / "Grand.sfz"
    box = dialog(current)
    assert box.instrument_paths() == paths(loader.catalog())
    assert box.instrument_combo.currentData() == current
    assert "Playing" in box.instrument_status.text()
    # The bundled folder heads the list, then the ones added.
    assert box.folder_list.count() == 2
    assert box.folder_list.item(0).data(Qt.ItemDataRole.UserRole) == loader.ASSETS_DIR
    assert box.folder_list.item(1).data(Qt.ItemDataRole.UserRole) == library


def test_headings_and_separators_cannot_be_chosen(library):
    loader.add_search_folder(library)
    box = dialog()
    combo = box.instrument_combo
    for index in range(combo.count()):
        if combo.itemData(index) is None:
            flags = combo.model().item(index).flags()
            assert not flags & Qt.ItemFlag.ItemIsEnabled
    # Nothing loaded: nothing is highlighted, but the list is usable.
    assert combo.currentIndex() == -1
    assert combo.isEnabled()


def test_picking_an_instrument_asks_for_it_and_snaps_back_until_told(library):
    loader.add_search_folder(library)
    current = library / "Upright.sfz"
    wanted = library / "Grand" / "Grand.sfz"
    box = dialog(current)
    asked = []
    box.instrument_chosen.connect(asked.append)

    box.instrument_combo.setCurrentIndex(box._index_of(wanted))
    assert asked == [wanted]
    assert box.instrument_combo.currentData() == current, "nobody loaded it"
    assert box.instrument == current

    # The owner loads it and says so.
    box.set_instrument(wanted)
    assert box.instrument_combo.currentData() == wanted
    assert asked == [wanted], "being told is not asking again"

    # Re-picking what is already loaded asks for nothing.
    box.instrument_combo.setCurrentIndex(box._index_of(wanted))
    assert asked == [wanted]


def test_refresh_picks_up_instruments_added_since(library):
    loader.add_search_folder(library)
    box = dialog()
    before = box.instrument_paths()
    new = library / "New.sfz"
    new.write_text("<region> sample=g.wav\n")
    assert new not in box.instrument_paths()

    box.refresh_instruments_button.click()
    assert new in box.instrument_paths()
    assert len(box.instrument_paths()) == len(before) + 1


def test_an_instrument_loaded_from_elsewhere_is_still_shown(stray):
    box = dialog(stray)
    assert box.instrument_combo.currentData() == stray
    assert box.instrument_combo.currentText().strip() == "Stray"

    # Once the owner records it as recent, a rescan files it under recents.
    loader.remember_recent(stray)
    box.set_instrument(stray)
    assert box.instrument_paths().count(stray) == 1
    assert box.instrument_combo.currentData() == stray


def test_removing_a_folder_drops_its_instruments(library):
    loader.add_search_folder(library)
    box = dialog()
    assert library / "Upright.sfz" in box.instrument_paths()
    box.folder_list.item(1).setSelected(True)
    assert box.remove_folder_button.isEnabled()
    box.remove_folder_button.click()
    assert library / "Upright.sfz" not in box.instrument_paths()
    assert box.folder_list.count() == 1
    assert not box.remove_folder_button.isEnabled()


def test_the_bundled_folder_is_listed_but_cannot_be_removed():
    box = dialog()
    assert box.folder_list.count() == 1
    item = box.folder_list.item(0)
    assert item.data(Qt.ItemDataRole.UserRole) == loader.ASSETS_DIR
    assert item.text().startswith(BUNDLED_FOLDER_PREFIX)

    item.setSelected(True)
    assert not box.remove_folder_button.isEnabled()
    assert box.open_folder_button.isEnabled()


def test_open_folder_shows_the_selected_folder(library, monkeypatch):
    opened = []
    monkeypatch.setattr(
        QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile())
    )
    loader.add_search_folder(library)
    box = dialog()
    assert not box.open_folder_button.isEnabled()

    box.folder_list.item(1).setSelected(True)
    box.open_folder_button.click()

    assert opened == [str(library)]


def test_a_missing_folder_cannot_be_opened(tmp_path):
    loader.add_search_folder(tmp_path / "gone")
    box = dialog()
    box.folder_list.item(1).setSelected(True)

    assert not box.open_folder_button.isEnabled()
    assert box.remove_folder_button.isEnabled()


def test_an_empty_catalog_says_so(monkeypatch):
    monkeypatch.setattr(loader, "catalog", list)
    monkeypatch.setattr(loader, "find_default_instrument", lambda: None)
    box = dialog()
    assert box.instrument_paths() == []
    assert not box.instrument_combo.isEnabled()
    assert box.instrument_combo.itemText(0) == NO_INSTRUMENTS_TEXT
    assert "Nothing is loaded" in box.instrument_status.text()


def test_sound_settings_seed_the_engine():
    config = SoundSettings(min_velocity=40, reverb_percent=50).engine_config()
    assert config.min_velocity == 40
    assert config.reverb_mix == pytest.approx(0.5)


def test_saving_sound_settings_leaves_the_reverb_knob_alone():
    """The dialog loads the reverb once; the knob may have moved since."""
    stored = QSettings()
    try:
        stored.setValue("sound/reverb_percent", 80)
        SoundSettings(min_velocity=40, reverb_percent=25).save()
        assert SoundSettings.load() == SoundSettings(min_velocity=40, reverb_percent=80)
    finally:
        stored.remove("sound")


# -- how samples are kept in memory --------------------------------------------


@pytest.fixture
def clean_sound_settings():
    yield
    QSettings().remove("sound")


def test_the_memory_mode_decides_how_an_engine_holds_its_samples():
    in_ram = SoundSettings(memory_mode=MEMORY_RAM, downscale_bits=8).engine_config()
    assert (in_ram.preload, in_ram.sample_bits) == (True, 32)

    small = SoundSettings(memory_mode=MEMORY_DOWNSCALE, downscale_bits=8)
    assert (small.engine_config().preload, small.engine_config().sample_bits) == (
        True,
        8,
    )

    lazy = SoundSettings(memory_mode=MEMORY_LAZY, downscale_bits=8).engine_config()
    assert (lazy.preload, lazy.sample_bits) == (False, 32)


def test_the_memory_mode_is_remembered(clean_sound_settings):
    SoundSettings(memory_mode=MEMORY_DOWNSCALE, downscale_bits=8).save()
    assert SoundSettings.load().memory_mode == MEMORY_DOWNSCALE
    assert SoundSettings.load().downscale_bits == 8


def test_a_stored_mode_or_depth_that_makes_no_sense_is_put_right(
    clean_sound_settings,
):
    stored = QSettings()
    stored.setValue("sound/memory_mode", "on punched cards")
    stored.setValue("sound/downscale_bits", 13)
    assert SoundSettings.load().memory_mode == MEMORY_RAM
    assert SoundSettings.load().downscale_bits == 16


def test_changing_the_memory_mode_asks_for_the_instrument_again(
    library, clean_sound_settings
):
    current = library / "Upright.sfz"
    box = dialog(current)
    asked = []
    box.instrument_chosen.connect(asked.append)
    assert not box.downscale_bits_spin.isEnabled()

    box.memory_combo.setCurrentIndex(box.memory_combo.findData(MEMORY_DOWNSCALE))
    assert asked == [current]
    assert box.downscale_bits_spin.isEnabled()
    assert "half" in box.memory_hint.text()
    # Saved before asking: the owner reads the settings back when it loads.
    assert SoundSettings.load().engine_config().sample_bits == 16

    box.downscale_bits_spin.stepDown()
    assert asked == [current, current]
    assert SoundSettings.load().engine_config().sample_bits == 8
    assert "a quarter" in box.memory_hint.text()

    box.downscale_bits_spin.stepUp()
    box.downscale_bits_spin.stepUp()
    assert box.downscale_bits_spin.value() == 24
    assert SoundSettings.load().engine_config().sample_bits == 24
    assert "processor" in box.memory_hint.text()
    assert "processor" in box.downscale_bits_spin.toolTip(), "the cost is said"
    assert len(asked) == 4, "once for each depth passed through"

    box.memory_combo.setCurrentIndex(box.memory_combo.findData(MEMORY_LAZY))
    assert asked == [current] * 5
    assert not SoundSettings.load().engine_config().preload


def test_a_depth_typed_between_the_two_settles_on_the_nearer(
    library, clean_sound_settings
):
    box = SettingsDialog(
        PianoRollSettings(),
        SoundSettings(memory_mode=MEMORY_DOWNSCALE),
        library / "Upright.sfz",
    )
    asked = []
    box.instrument_chosen.connect(asked.append)
    box.downscale_bits_spin.setValue(10)
    assert box.downscale_bits_spin.value() == 8
    assert box.sound.downscale_bits == 8
    assert len(asked) == 1


def test_the_memory_mode_changes_nothing_with_no_instrument_loaded(
    clean_sound_settings,
):
    box = dialog()
    asked = []
    box.instrument_chosen.connect(asked.append)
    box.memory_combo.setCurrentIndex(box.memory_combo.findData(MEMORY_LAZY))
    assert asked == []
    assert SoundSettings.load().memory_mode == MEMORY_LAZY
