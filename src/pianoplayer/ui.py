"""The device browser window.

This is what opens first, and it opens at once: nothing is loaded until a
keyboard is picked. The instrument selector here only says which instrument
that will be, so a big sample library costs nothing to someone who has not
yet decided what to play it with -- or who only came to change a setting.
"""

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from pianoplayer import __version__, loader, midi
from pianoplayer.player_window import PlayerWindow, knob_specs_for
from pianoplayer.settings import (
    SFZ_FILE_FILTER,
    KnobSettings,
    NoteLaneSettings,
    PianoRollSettings,
    RecordingSettings,
    SettingsDialog,
    SoundSettings,
)
from pianoplayer.sound import SoundEngine

__all__ = ["MainWindow"]

WINDOW_TITLE = "PianoPlayer"
DEFAULT_SIZE = (720, 480)


class MainWindow(QMainWindow):
    """Lists the MIDI input devices; opens one as a piano roll on click."""

    def __init__(
        self, engine: SoundEngine | None = None, instrument: Path | None = None
    ) -> None:
        super().__init__()
        self._engine = engine
        #: The instrument a keyboard will be given: the one playing, once
        #: one is, and until then the one asked for, remembered or bundled.
        self._chosen: Path | None = (
            engine.instrument.path
            if engine is not None
            else loader.resolve_instrument(instrument)
        )
        #: Set when loading `_chosen` has failed, so that every keyboard
        #: opened after does not try it again and complain again.
        self._load_failed = False
        self._syncing_instrument = False
        self.setWindowTitle(WINDOW_TITLE)
        self.resize(*DEFAULT_SIZE)

        # Player windows delete themselves on close, but Python has to hold a
        # reference in the meantime or they are garbage collected immediately.
        self._player_windows: list[PlayerWindow] = []
        self._settings_dialog: SettingsDialog | None = None

        self._create_actions()
        self._create_menus()
        self.setCentralWidget(self._create_central_widget())
        self.statusBar().showMessage("Ready")

        self.refresh_devices()

    # -- construction ------------------------------------------------------

    def _create_actions(self) -> None:
        self.refresh_action = QAction("&Refresh Devices", self)
        self.refresh_action.setShortcut(QKeySequence.StandardKey.Refresh)
        self.refresh_action.setStatusTip("Re-scan the system for MIDI inputs")
        self.refresh_action.triggered.connect(self.refresh_devices)

        self.open_instrument_action = QAction("&Open Instrument...", self)
        self.open_instrument_action.setShortcut(QKeySequence.StandardKey.Open)
        self.open_instrument_action.setStatusTip("Play a different SFZ instrument")
        self.open_instrument_action.triggered.connect(self.choose_instrument)

        self.bundled_instrument_action = QAction("Use &Bundled Instrument", self)
        self.bundled_instrument_action.setStatusTip(
            "Go back to the instrument that ships with PianoPlayer"
        )
        self.bundled_instrument_action.triggered.connect(self.use_bundled_instrument)

        self.settings_action = QAction("&Settings...", self)
        self.settings_action.setShortcut(QKeySequence.StandardKey.Preferences)
        self.settings_action.setStatusTip(
            "Choose the instrument and change how the piano looks and sounds"
        )
        self.settings_action.triggered.connect(self.show_settings)

        self.quit_action = QAction("&Quit", self)
        self.quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        self.quit_action.setStatusTip("Exit PianoPlayer")
        # Every window, not only this one: the keyboards are windows of
        # their own, and would otherwise be left open by a Quit that did
        # not. Each is closed properly, so a recording under way is saved.
        self.quit_action.triggered.connect(QApplication.closeAllWindows)

        self.about_action = QAction("&About", self)
        self.about_action.setStatusTip("Show information about PianoPlayer")
        self.about_action.triggered.connect(self.show_about)

    def _create_menus(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        file_menu.addAction(self.open_instrument_action)
        file_menu.addAction(self.bundled_instrument_action)
        file_menu.addSeparator()
        file_menu.addAction(self.settings_action)
        file_menu.addAction(self.refresh_action)
        file_menu.addSeparator()
        file_menu.addAction(self.quit_action)

        help_menu = self.menuBar().addMenu("&Help")
        help_menu.addAction(self.about_action)

    def _create_central_widget(self) -> QWidget:
        heading = QLabel("MIDI Input Devices")
        heading.setStyleSheet("font-size: 16px; font-weight: bold;")

        hint = QLabel(
            "Select a device to open its piano roll. With none connected, "
            "the keyboard can still be opened and played from this computer."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")

        self.backend_label = QLabel()
        self.backend_label.setStyleSheet("color: gray;")

        self.instrument_combo = QComboBox()
        self.instrument_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.instrument_combo.setMinimumContentsLength(24)
        self.instrument_combo.setToolTip(
            "The sound a keyboard plays. Nothing is loaded until you open "
            "a keyboard; after that, picking another swaps it in at once."
        )
        self.instrument_combo.currentIndexChanged.connect(self._on_instrument_picked)
        instrument_row = QHBoxLayout()
        instrument_row.addWidget(QLabel("Instrument:"))
        instrument_row.addWidget(self.instrument_combo, stretch=1)

        self.instrument_label = QLabel()
        self.instrument_label.setStyleSheet("color: gray;")
        self.refresh_instruments()

        self.device_list = QListWidget()
        self.device_list.itemClicked.connect(self._open_device)
        self.device_list.itemActivated.connect(self._open_device)

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh_devices)

        buttons = QHBoxLayout()
        buttons.addWidget(self.refresh_button)
        buttons.addStretch()

        layout = QVBoxLayout()
        layout.addWidget(heading)
        layout.addWidget(hint)
        layout.addWidget(self.backend_label)
        layout.addLayout(instrument_row)
        layout.addWidget(self.instrument_label)
        layout.addWidget(self.device_list)
        layout.addLayout(buttons)

        central = QWidget()
        central.setLayout(layout)
        return central

    # -- the instrument ----------------------------------------------------

    @property
    def engine(self) -> SoundEngine | None:
        """The engine every player window plays through right now."""
        return self._engine

    def choose_instrument(self) -> None:
        """Ask for an SFZ file and play through it from now on."""
        current = loader.resolve_instrument()
        start = str(current.parent) if current is not None else ""
        chosen, _filter = QFileDialog.getOpenFileName(
            self, "Open Instrument", start, SFZ_FILE_FILTER
        )
        if chosen:
            self.select_instrument(Path(chosen))

    def use_bundled_instrument(self) -> None:
        """Go back to the instrument that ships with the app."""
        self.select_instrument(None)

    def select_instrument(self, path: Path | None) -> bool:
        """Make an instrument (None for the bundled one) the one to play.

        With a keyboard open that means loading it now. With none, it is
        only noted and remembered: the first keyboard opened loads it.
        """
        if self._engine is not None or self._player_windows:
            return self.open_instrument(path)
        self._chosen = path if path is not None else loader.find_default_instrument()
        self._load_failed = False
        loader.remember_instrument(path)
        if path is not None:
            loader.remember_recent(path)
        self._show_instrument()
        if self._chosen is not None:
            self.statusBar().showMessage(
                f"{self._chosen.stem} will load when you open a keyboard"
            )
        return True

    def refresh_instruments(self) -> None:
        """Rescan for instruments and rebuild the selector around the choice."""
        entries = loader.catalog()
        self._syncing_instrument = True
        try:
            self.instrument_combo.clear()
            for entry in entries:
                self.instrument_combo.addItem(entry.label, entry.path)
            # One opened from somewhere the scan does not reach.
            if self._chosen is not None and self._chosen not in [
                entry.path for entry in entries
            ]:
                self.instrument_combo.addItem(self._chosen.stem, self._chosen)
            self.instrument_combo.setEnabled(self.instrument_combo.count() > 0)
        finally:
            self._syncing_instrument = False
        self._show_instrument()

    def _show_instrument(self) -> None:
        """Make the selector, the label and any open dialog show the choice."""
        index = self._index_of(self._chosen)
        if index < 0 and self._chosen is not None:
            self.refresh_instruments()
            return
        self._syncing_instrument = True
        try:
            self.instrument_combo.setCurrentIndex(index)
        finally:
            self._syncing_instrument = False
        self.instrument_label.setText(self._instrument_summary())
        if self._settings_dialog is not None:
            self._settings_dialog.set_instrument(self._chosen)

    def _index_of(self, path: Path | None) -> int:
        """Return where a path sits in the selector, or -1.

        Compared here rather than by `findData`, which does not know how
        to tell one `Path` from another.
        """
        for index in range(self.instrument_combo.count()):
            if self.instrument_combo.itemData(index) == path:
                return index
        return -1

    def _on_instrument_picked(self, index: int) -> None:
        if self._syncing_instrument or index < 0:
            return
        path = self.instrument_combo.itemData(index)
        if path is not None and path != self._chosen:
            self.select_instrument(path)
        # Whatever is true now, which after a failed load is not what was
        # picked.
        self._show_instrument()

    def _ensure_engine(self) -> None:
        """Load the chosen instrument, the first time a keyboard needs it.

        A failure is said once and the keyboard opens silent, as it would
        on a machine with no sound at all, rather than not opening.
        """
        if self._engine is not None or self._load_failed:
            return
        if not self.open_instrument(self._chosen):
            self._load_failed = True
            self._show_instrument()

    def open_instrument(self, path: Path | None) -> bool:
        """Load an instrument (None for the bundled one) and swap it in.

        Every open player window is moved over, then the old engine is
        stopped -- in that order, so no window is ever left pointing at a
        dead engine. On failure nothing changes and the reason is shown.
        """
        target = path if path is not None else loader.find_default_instrument()
        try:
            engine = loader.load_sound_engine(
                target, SoundSettings.load().engine_config()
            )
        except loader.InstrumentError as error:
            QMessageBox.warning(self, "Could not load instrument", str(error))
            return False

        previous, self._engine = self._engine, engine
        for window in self._player_windows:
            window.set_engine(engine)
        if previous is not None:
            previous.stop()

        loader.remember_instrument(path)
        if path is not None:
            loader.remember_recent(path)
        self._chosen = engine.instrument.path
        self._load_failed = False
        self._show_instrument()
        self.statusBar().showMessage(f"Playing {engine.instrument.name}")
        return True

    @property
    def instrument_path(self) -> Path | None:
        """The instrument now playing, or the one waiting for a keyboard."""
        return self._chosen

    # -- settings ----------------------------------------------------------

    def show_settings(self) -> None:
        """Open the settings window from the browser, reusing it if it's up.

        Every piano window has its own gear button, but there is no piano
        window without a MIDI device -- and the instrument selector should
        not need one. Piano roll changes made here reach every open window,
        except that each keeps the key range it detected for its device.
        """
        if self._settings_dialog is None:
            self._settings_dialog = SettingsDialog(
                PianoRollSettings.load(),
                SoundSettings.load(),
                self.instrument_path,
                NoteLaneSettings.load(),
                RecordingSettings.load(),
                knob_specs=knob_specs_for(self._engine),
                parent=self,
            )
            self._settings_dialog.knobs_changed.connect(self._apply_knob_settings)
            self._settings_dialog.knob_range_changed.connect(self._apply_knob_range)
            self._settings_dialog.settings_changed.connect(self._apply_roll_settings)
            self._settings_dialog.sound_changed.connect(self._apply_sound_settings)
            self._settings_dialog.lane_changed.connect(self._apply_lane_settings)
            self._settings_dialog.recording_changed.connect(
                self._apply_recording_settings
            )
            self._settings_dialog.shortcuts_changed.connect(self._apply_shortcuts)
            self._settings_dialog.instrument_chosen.connect(self.select_instrument)
            self._settings_dialog.finished.connect(self._on_settings_closed)
        self._settings_dialog.show()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()

    def _apply_roll_settings(self, settings: PianoRollSettings) -> None:
        for window in self._player_windows:
            current = window.piano_roll.settings
            window.apply_roll_settings(
                replace(
                    settings,
                    first_note=current.first_note,
                    last_note=current.last_note,
                )
            )

    def _apply_lane_settings(self, settings: NoteLaneSettings) -> None:
        for window in self._player_windows:
            window.apply_lane_settings(settings)

    def _apply_recording_settings(self, settings: RecordingSettings) -> None:
        for window in self._player_windows:
            window.apply_recording_settings(settings)

    def _apply_knob_settings(self, settings: KnobSettings) -> None:
        for window in self._player_windows:
            window.apply_knob_settings(settings)

    def _apply_knob_range(self, key: str, minimum: float, maximum: float) -> None:
        for window in self._player_windows:
            window.apply_knob_range(key, minimum, maximum)

    def _apply_shortcuts(self, mapping: dict[str, str]) -> None:
        for window in self._player_windows:
            window.apply_shortcuts(mapping)

    def _apply_sound_settings(self, sound: SoundSettings) -> None:
        if self._engine is not None:
            self._engine.min_velocity = sound.min_velocity

    def _on_settings_closed(self) -> None:
        self._settings_dialog = None

    # -- slots -------------------------------------------------------------

    def refresh_devices(self) -> None:
        """Re-scan for MIDI inputs and repopulate the list."""
        self.backend_label.setText(f"Backend: {midi.backend_name()}")
        self.refresh_instruments()
        self.device_list.clear()

        devices = midi.list_inputs()
        if not devices:
            # Not a dead end: the keyboard opens without a device, to be
            # played from the typing keyboard and the mouse.
            placeholder = QListWidgetItem(
                "No MIDI input devices found -- click to play with the "
                "computer keyboard and mouse"
            )
            placeholder.setData(Qt.ItemDataRole.UserRole, midi.NO_DEVICE)
            self.device_list.addItem(placeholder)
            self.statusBar().showMessage("No MIDI input devices found")
            return

        for device in devices:
            item = QListWidgetItem(device.name)
            item.setData(Qt.ItemDataRole.UserRole, device)
            self.device_list.addItem(item)

        self.statusBar().showMessage(f"Found {len(devices)} MIDI input(s)")

    def _open_device(self, item: QListWidgetItem) -> None:
        """Open the clicked device in its own piano roll window.

        One window per device: a MIDI port can only be held open once, and
        a double-click arrives as a click and an activation, so without this
        the second window would fail to open the port and complain about it.
        """
        device = item.data(Qt.ItemDataRole.UserRole)
        if device is None:
            return

        for existing in self._player_windows:
            if existing.device == device:
                existing.show()
                existing.raise_()
                existing.activateWindow()
                return

        self._ensure_engine()
        window = PlayerWindow(device, engine=self._engine)
        self._player_windows.append(window)
        window.instrument_requested.connect(self.select_instrument)
        window.destroyed.connect(lambda: self._forget_window(window))
        window.show()
        self.statusBar().showMessage(f"Opened {device.name}")

    def _instrument_summary(self) -> str:
        """Describe the loaded instrument, or say why there is no sound."""
        if self._engine is not None:
            return f"Playing {self._engine.instrument.name}"
        if self._chosen is None:
            return "Sound: unavailable (no instrument found)"
        if self._load_failed:
            return f"Sound: unavailable ({self._chosen.stem} would not load)"
        return f"{self._chosen.stem} loads when you open a keyboard"

    def _forget_window(self, window: PlayerWindow) -> None:
        """Drop our reference once a player window has been destroyed."""
        if window in self._player_windows:
            self._player_windows.remove(window)

    def show_about(self) -> None:
        """Show the About dialog."""
        QMessageBox.about(
            self,
            f"About {WINDOW_TITLE}",
            f"{WINDOW_TITLE} {__version__}\n\n"
            "Browse MIDI devices and play back piano parts through them.",
        )
