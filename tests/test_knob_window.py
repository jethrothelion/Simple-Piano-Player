"""The knob values window: every knob as an exact number, with guidance.

Checked on the rows it builds, on staying in step with the knobs both ways,
on what its tooltips say, and on how a piano window opens it.
"""

from pathlib import Path

import pytest
from PySide6.QtCore import QSettings

from pianoplayer import midi, sfz, sound
from pianoplayer.knob import KnobPanel, KnobSpec
from pianoplayer.knob_window import KnobValuesDialog, guidance
from pianoplayer.player_window import (
    KNOB_SPECS,
    KNOB_VALUES_TEXT,
    PlayerWindow,
    knob_specs_for,
)

SPECS = [
    KnobSpec(
        "warm",
        "Warm",
        default=25,
        tooltip="Adds warmth.",
        detail="Past 80 it is more mud than warmth.",
        settings_key="test_knob_window/warm",
    ),
    KnobSpec(
        "tilt",
        "Tilt",
        minimum=-50,
        maximum=50,
        default=0,
        formatter=lambda value: "flat" if value == 0 else f"{value:+.0f}",
        settings_key="test_knob_window/tilt",
    ),
    KnobSpec(
        "fine",
        "Fine",
        maximum=1,
        default=0.5,
        decimals=2,
        suffix="",
        settings_key="test_knob_window/fine",
    ),
]


@pytest.fixture(autouse=True)
def clean_settings():
    keys = [spec.storage_key for spec in (*SPECS, *KNOB_SPECS)]
    keys += [spec.range_key for spec in (*SPECS, *KNOB_SPECS)]
    keys += ["knobs/mod_wheel", "knobs/controllers"]

    def clean():
        for key in keys:
            QSettings().remove(key)

    clean()
    yield
    clean()


@pytest.fixture
def panel():
    return KnobPanel(SPECS)


@pytest.fixture
def window(monkeypatch):
    # A fake device cannot be opened, and the warning would block the test.
    monkeypatch.setattr(PlayerWindow, "_open_port", lambda self: None)
    window = PlayerWindow(midi.MidiDevice("Keys", midi.INPUT))
    yield window
    window.close()


# -- the rows ----------------------------------------------------------------


def test_there_is_a_row_for_every_knob_showing_where_it_is_set(panel):
    panel.set_value("warm", 60)
    box = KnobValuesDialog(panel)
    assert list(box.spins) == ["warm", "tilt", "fine"]
    assert box.spins["warm"].value() == 60
    assert box.meanings["warm"].text() == "60%"
    assert box.meanings["tilt"].text() == "flat", "in the knob's own words"


def test_a_box_cannot_be_taken_past_the_knobs_limits(panel):
    box = KnobValuesDialog(panel)
    tilt = box.spins["tilt"]
    assert (tilt.minimum(), tilt.maximum()) == (-50, 50)
    tilt.setValue(999)
    assert tilt.value() == 50
    assert panel.base_values()["tilt"] == 50
    fine = box.spins["fine"]
    assert (fine.decimals(), fine.singleStep()) == (2, 0.01)


def test_a_number_typed_turns_the_knob_and_is_remembered(panel):
    box = KnobValuesDialog(panel)
    heard = []
    panel.value_changed.connect(lambda key, value: heard.append((key, value)))
    box.spins["warm"].setValue(72)
    assert panel.base_values()["warm"] == 72
    assert heard == [("warm", 72)], "whatever the knob drives is told"
    assert SPECS[0].load() == 72
    assert box.meanings["warm"].text() == "72%"


def test_a_knob_turned_elsewhere_moves_the_number(panel):
    box = KnobValuesDialog(panel)
    panel.knob("tilt").set_value(-12)
    assert box.spins["tilt"].value() == -12
    assert box.meanings["tilt"].text() == "-12"


def test_reset_puts_one_knob_back_and_is_only_offered_when_it_has_moved(panel):
    box = KnobValuesDialog(panel)
    assert not box.reset_buttons["warm"].isEnabled()
    box.spins["warm"].setValue(90)
    assert box.reset_buttons["warm"].isEnabled()
    assert "25%" in box.reset_buttons["warm"].toolTip()
    box.reset_buttons["warm"].click()
    assert panel.base_values()["warm"] == 25
    assert box.spins["warm"].value() == 25
    assert not box.reset_buttons["warm"].isEnabled()


def test_reset_all_puts_every_knob_back(panel):
    box = KnobValuesDialog(panel)
    box.spins["warm"].setValue(90)
    box.spins["fine"].setValue(0.25)
    box.reset_all_button.click()
    assert panel.base_values() == {"warm": 25, "tilt": 0, "fine": 0.5}
    assert box.spins["fine"].value() == 0.5


# -- the guidance ------------------------------------------------------------


def test_a_tooltip_says_what_the_knob_does_its_limits_and_its_nuances(panel):
    box = KnobValuesDialog(panel)
    tip = box.spins["warm"].toolTip()
    assert "Adds warmth." in tip
    assert (
        "The number runs from 0 to 100 in steps of 1, which is 0% to 100%. "
        "Default: 25 (25%)."
    ) in tip
    assert "more mud than warmth" in tip
    assert box.meanings["warm"].toolTip() == tip, "anywhere along the row"


def test_limits_give_the_number_to_type_and_what_it_means():
    assert SPECS[1].limits() == (
        "The number runs from -50 to 50 in steps of 1, which is -50 to +50. "
        "Default: 0 (flat)."
    )
    assert SPECS[2].limits() == (
        "The number runs from 0.00 to 1.00 in steps of 0.01, which is 0.00 to "
        "1.00. Default: 0.50 (0.50)."
    )


def test_a_knob_driven_from_elsewhere_says_so_in_its_tooltip(panel):
    box = KnobValuesDialog(panel)
    assert "mod wheel" not in box.spins["warm"].toolTip()
    panel.set_mod_wheel("warm", True)
    assert "follows the mod wheel" in box.spins["warm"].toolTip()
    panel.set_controller("tilt", 21)
    assert "controller 21" in box.spins["tilt"].toolTip()
    panel.set_mod_wheel("warm", False)
    assert "mod wheel" not in box.spins["warm"].toolTip()


def test_the_number_is_where_the_knob_is_set_not_where_the_wheel_holds_it(panel):
    box = KnobValuesDialog(panel)
    panel.set_value("warm", 40)
    panel.set_mod_wheel("warm", True)
    panel.set_modulation(1.0)
    assert panel.value("warm") == 100
    assert box.spins["warm"].value() == 40


def test_every_real_knob_has_its_limits_and_nuances_written_down():
    for spec in knob_specs_for(None):
        assert len(spec.detail) > 80, f"{spec.key} has no guidance to speak of"
        assert spec.limits() in guidance(spec)


# -- ranges ------------------------------------------------------------------


def test_each_row_shows_the_range_and_holds_it_to_what_is_allowed(panel):
    box = KnobValuesDialog(panel)
    low, high = box.lows["tilt"], box.highs["tilt"]
    assert (low.value(), high.value()) == (-50, 50)
    # Tilt has no hard limits of its own, so it narrows but does not widen.
    assert low.minimum() == -50
    assert high.maximum() == 50
    assert low.maximum() == 49, "a step short of the other end"
    assert high.minimum() == -49


def test_narrowing_a_range_holds_the_knob_and_the_value_box_inside_it(panel):
    box = KnobValuesDialog(panel)
    panel.set_value("warm", 90)
    heard = []
    panel.value_changed.connect(lambda key, value: heard.append((key, value)))

    box.highs["warm"].setValue(60)
    assert panel.knob("warm").spec.maximum == 60
    assert panel.base_values()["warm"] == 60, "brought to the nearest end"
    assert heard == [("warm", 60)], "and what it drives is told"
    assert box.spins["warm"].maximum() == 60
    assert box.spins["warm"].value() == 60
    assert SPECS[0].load() == 60

    box.lows["warm"].setValue(40)
    assert box.spins["warm"].minimum() == 40
    assert box.highs["warm"].minimum() == 41


def test_a_narrower_range_is_the_whole_travel_of_wheel_and_controller(panel):
    box = KnobValuesDialog(panel)
    box.lows["warm"].setValue(20)
    box.highs["warm"].setValue(40)
    knob = panel.knob("warm")
    knob.apply_controller(127)
    assert knob.base_value == 40
    knob.apply_controller(0)
    assert knob.base_value == 20
    panel.set_mod_wheel("warm", True)
    panel.set_modulation(1.0)
    assert panel.value("warm") == 40, "the wheel reaches the range's end, not 100"
    panel.set_mod_wheel("warm", False)


def test_a_range_is_remembered_and_a_new_panel_opens_with_it(panel):
    KnobValuesDialog(panel).highs["warm"].setValue(60)
    assert SPECS[0].load_range() == (0, 60)

    again = KnobPanel(SPECS)
    assert again.knob("warm").spec.maximum == 60
    assert KnobValuesDialog(again).highs["warm"].value() == 60


def test_reset_means_the_nearest_the_range_comes_to_the_default(panel):
    box = KnobValuesDialog(panel)
    box.lows["warm"].setValue(50)  # the default, 25, is now outside
    assert panel.base_values()["warm"] == 50
    assert not box.reset_buttons["warm"].isEnabled(), "already as near as it gets"
    box.spins["warm"].setValue(80)
    box.reset_buttons["warm"].click()
    assert panel.base_values()["warm"] == 50


def test_resetting_the_ranges_gives_each_knob_back_its_own(panel):
    box = KnobValuesDialog(panel)
    box.highs["warm"].setValue(60)
    box.spins["warm"].setValue(55)
    box.lows["tilt"].setValue(-10)
    box.reset_ranges_button.click()
    assert (box.lows["warm"].value(), box.highs["warm"].value()) == (0, 100)
    assert (box.lows["tilt"].value(), box.highs["tilt"].value()) == (-50, 50)
    assert SPECS[0].load_range() is None, "back to its own is nothing to remember"
    assert panel.base_values()["warm"] == 55, "the knob stays where it was left"


def test_a_range_cannot_be_turned_inside_out_or_past_its_limits():
    spec = SPECS[0]
    assert (spec.with_range(80, 20).minimum, spec.with_range(80, 20).maximum) == (
        80,
        81,
    )
    wide = spec.with_range(-500, 500)
    assert (wide.minimum, wide.maximum) == (0, 100)
    assert spec.with_range(40, 60).default == 40, "the default comes inside too"


def test_the_range_tooltips_say_what_narrowing_does_and_how_far_it_goes(panel):
    box = KnobValuesDialog(panel)
    tip = box.highs["warm"].toolTip()
    assert "finer control" in tip
    assert "This end can be set from 1 (1%) to 100 (100%)." in tip
    assert "cannot be taken past it" in tip
    assert "lowest" in box.lows["warm"].toolTip()


def test_tune_and_octave_can_be_widened_as_far_as_the_engine_goes(window):
    window.show_knob_values()
    box = window._knob_values
    assert box.highs["tune"].maximum() == sound.MAX_TUNE_CENTS
    assert box.lows["octave"].minimum() == -sound.MAX_OCTAVE_SHIFT
    assert "can be widened that far" in box.highs["tune"].toolTip()
    assert "cannot be taken past it" in box.highs["volume"].toolTip()

    box.highs["tune"].setValue(100)
    box.spins["tune"].setValue(100)
    assert window.knobs.base_values()["tune"] == 100
    box.highs["octave"].setValue(3)
    box.spins["octave"].setValue(3)
    assert window.piano_roll.octave_shift == 3


def test_no_knob_can_be_ranged_past_what_its_engine_setting_allows():
    """Whatever range is set, the top of it is a value the engine takes whole."""
    from pianoplayer.player_window import KNOB_APPLIERS

    engine = sound.SoundEngine(
        sfz.Instrument(path=Path("any.sfz"), regions=[]),
        sound.EngineConfig(preload=False),
    )
    readers = {
        "reverb": lambda: engine.reverb_mix * 100,
        "chorus": lambda: engine.chorus_mix * 100,
        "delay": lambda: engine.delay_mix * 100,
        "saturate": lambda: engine.saturation * 100,
        "tone": lambda: engine.tone_tilt * 50,
        "tune": lambda: engine.tune_cents,
        "octave": lambda: engine.octave_shift,
    }
    for spec in knob_specs_for(engine):
        if spec.key not in readers:
            continue
        for end in (spec.lowest, spec.highest):
            KNOB_APPLIERS[spec.key](engine, end)
            assert readers[spec.key]() == pytest.approx(end), (
                f"{spec.key} at {end} was cut short by the engine"
            )


# -- in the piano window -----------------------------------------------------


def test_the_presets_menu_opens_the_one_knob_values_window(window):
    (action,) = [
        a for a in window.preset_menu().actions() if a.text() == KNOB_VALUES_TEXT
    ]
    action.trigger()
    first = window._knob_values
    assert first is not None and first.isVisible()
    assert list(first.spins) == [spec.key for spec in KNOB_SPECS]
    action.trigger()
    assert window._knob_values is first, "reused, not opened twice"


def test_a_value_set_there_reaches_what_the_knob_drives(window):
    window.show_knob_values()
    window._knob_values.spins["octave"].setValue(1)
    assert window.knobs.base_values()["octave"] == 1
    assert window.piano_roll.octave_shift == 1


def test_a_new_instrument_refits_the_window_to_its_knobs(window):
    window.show_knob_values()
    box = window._knob_values
    assert "floor" in box.spins["release"].toolTip()

    instrument = sfz.Instrument(
        path=Path("any.sfz"),
        regions=[],
        globals={"ampeg_release_oncc72": "2"},
    )
    engine = sound.SoundEngine(instrument, sound.EngineConfig(preload=False))
    window.set_engine(engine)
    assert "instrument's own Release control" in box.spins["release"].toolTip()
    assert box.meanings["release"].text() != ""

    box.spins["release"].setValue(50)
    assert window.knobs.base_values()["release"] == 50, "it edits the new knobs"


def test_resetting_a_knob_the_wheel_is_holding_explains_why_it_stays(window):
    tune = window.knobs.knob("tune")
    tune.set_mod_wheel(True)
    tune.set_modulation(-1.0)
    tune.reset()
    message = window.statusBar().currentMessage()
    assert "Tune" in message and "mod wheel" in message
    assert tune.spec.format(tune.value) in message, "and where it is held"

    window.reset_knobs()
    message = window.statusBar().currentMessage()
    assert "reset" in message and "Tune" in message, "resetting them all says so too"
