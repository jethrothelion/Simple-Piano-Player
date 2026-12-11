"""The note lane: bars that rise from held keys and climb away when let go.

Checked on what it keeps -- a bar per held key, released bars until they
have scrolled off -- on where it draws, in line with the key and clamped to
the lane, on when it bothers to paint at all, and on each of its settings:
that they load and save, that the dialog drives them, and that the lane
draws by them.
"""

import pytest
from PySide6.QtCore import QSettings

from pianoplayer import note_lane
from pianoplayer.note_lane import VELOCITY_LEVELS, NoteLaneWidget
from pianoplayer.piano_roll import PianoRollWidget
from pianoplayer.settings import (
    MAX_SCROLL_SPEED,
    NoteLaneSettings,
    PianoRollSettings,
    SettingsDialog,
    SoundSettings,
)

WIDTH, HEIGHT = 700, 240
SPEED = NoteLaneSettings().speed
GAP = NoteLaneSettings().bar_gap


@pytest.fixture
def roll():
    roll = PianoRollWidget(PianoRollSettings(first_note=60, last_note=71))
    # Shown, because a hidden widget hears about a resize only once it is.
    roll.show()
    roll.resize(WIDTH, 100)
    return roll


@pytest.fixture
def lane(roll):
    lane = NoteLaneWidget(roll)
    lane.resize(WIDTH, HEIGHT)
    return lane


@pytest.fixture
def clock(monkeypatch):
    """Turn the clock by hand, so bar heights come out exact."""
    now = {"t": 100.0}
    monkeypatch.setattr(note_lane, "perf_counter", lambda: now["t"])

    def advance(seconds):
        now["t"] += seconds
        return now["t"]

    advance.now = lambda: now["t"]
    return advance


def rects(lane, now):
    """Every bar rectangle on screen, white keys' then black keys'."""
    groups = lane._rects(now, float(HEIGHT))
    return [rect for placed in groups.values() for rect, _bar in placed]


def whites_and_blacks(lane, now):
    groups = lane._rects(now, float(HEIGHT))
    whites = [
        r for (black, _lvl), placed in groups.items() if not black for r, _ in placed
    ]
    blacks = [r for (black, _lvl), placed in groups.items() if black for r, _ in placed]
    return whites, blacks


# -- what it keeps ------------------------------------------------------------


def test_the_lane_follows_the_keyboard_it_was_given(roll, lane):
    roll.note_on(60)
    roll.note_on(64, 100)
    assert lane.held_notes == [60, 64]
    roll.note_off(60)
    assert lane.held_notes == [64]
    assert lane.scrolling


def test_clearing_the_keyboard_reaches_the_lane_too(roll, lane):
    roll.note_on(62)
    roll.clear()
    assert lane.held_notes == []
    assert lane.scrolling  # the released bar is still on its way up


def test_a_note_the_keyboard_does_not_show_is_ignored(roll, lane):
    lane.note_on(21)
    assert lane.held_notes == []
    assert not lane.scrolling


def test_a_released_bar_is_forgotten_once_it_has_climbed_off(lane, clock):
    lane.note_on(60)
    clock(0.5)
    lane.note_off(60)
    clock(HEIGHT / SPEED - 0.01)
    lane._tick()
    assert lane.scrolling
    clock(0.02)
    lane._tick()
    assert not lane.scrolling


def test_striking_a_held_key_again_starts_a_fresh_bar(lane, clock):
    lane.note_on(60)
    clock(1.0)
    lane.note_on(60)
    clock(0.1)
    heights = sorted(rect.height() for rect in rects(lane, clock.now()))
    # The new one, just begun, and the old one let go a second long.
    assert heights == pytest.approx([0.1 * SPEED, SPEED])


# -- where it draws -----------------------------------------------------------


def test_a_held_bar_grows_from_the_bottom_at_the_scroll_speed(lane, clock):
    lane.note_on(60)
    clock(0.5)
    whites, blacks = whites_and_blacks(lane, clock.now())
    assert blacks == []
    (rect,) = whites
    assert rect.bottom() == pytest.approx(HEIGHT)
    assert rect.height() == pytest.approx(0.5 * SPEED)


def test_a_released_bar_keeps_its_length_and_lifts_off_the_keyboard(lane, clock):
    lane.note_on(60)
    clock(0.5)
    lane.note_off(60)
    clock(0.25)
    (rect,) = rects(lane, clock.now())
    assert rect.height() == pytest.approx(0.5 * SPEED)
    assert rect.bottom() == pytest.approx(HEIGHT - 0.25 * SPEED)


def test_a_bar_held_longer_than_the_lane_is_clamped_to_its_top(lane, clock):
    lane.note_on(60)
    clock(60.0)
    (rect,) = rects(lane, clock.now())
    assert rect.top() == 0.0
    assert rect.height() == HEIGHT


def test_bars_sit_in_line_with_their_keys(roll, lane, clock):
    lane.note_on(60)  # C, white
    lane.note_on(61)  # C#, black
    clock(0.1)
    (white,), (black,) = whites_and_blacks(lane, clock.now())
    for rect, note in ((white, 60), (black, 61)):
        x, width, _ = roll.key_span(note)
        assert rect.left() == round(x + GAP / 2)
        assert rect.right() == round(x + width - GAP / 2)


def test_bars_move_with_their_keys_when_the_keyboard_is_resized(roll, lane, clock):
    lane.note_on(67)
    clock(0.1)
    before = rects(lane, clock.now())[0].left()
    roll.resize(WIDTH * 2, 100)
    after = rects(lane, clock.now())[0].left()
    assert after == pytest.approx(2 * before - GAP / 2, abs=1)


def test_bars_for_keys_that_leave_the_keyboard_go_with_them(roll, lane, clock):
    lane.note_on(60)
    lane.note_on(71)
    clock(0.1)
    roll.apply_settings(PianoRollSettings(first_note=60, last_note=65))
    assert lane.held_notes == [60]
    assert len(rects(lane, clock.now())) == 1


def test_bars_take_the_keyboards_highlight_colour_by_default(roll, lane):
    roll.apply_settings(
        PianoRollSettings(first_note=60, last_note=71, highlight_color="#ff0000")
    )
    assert lane._brushes[False, 0].name() == "#ff0000"
    assert lane._brushes[True, 0].name() != "#ff0000"


# -- when it paints -----------------------------------------------------------


def test_an_empty_lane_runs_no_timer(lane):
    lane.show()
    assert not lane._timer.isActive()


def test_the_timer_runs_only_while_something_is_moving(lane, clock):
    lane.show()
    lane.note_on(60)
    assert lane._timer.isActive()
    lane.note_off(60)
    assert lane._timer.isActive()
    clock(HEIGHT / SPEED + 1)
    lane._tick()
    assert not lane._timer.isActive()


def test_a_hidden_lane_paints_nothing_and_resumes_when_shown(lane):
    lane.show()
    lane.note_on(60)
    lane.hide()
    assert not lane._timer.isActive()
    lane.show()
    assert lane._timer.isActive()


def test_a_hidden_lane_does_not_pile_up_bars(lane, clock):
    for _ in range(50):
        lane.note_on(60)
        clock(0.1)
        lane.note_off(60)
        clock(HEIGHT / SPEED)
    assert len(lane._done) <= 2


# -- the settings -------------------------------------------------------------


@pytest.fixture
def scratch_settings():
    yield
    QSettings().remove("note_lane")


def test_lane_settings_round_trip_through_qsettings(scratch_settings):
    saved = NoteLaneSettings(
        enabled=False,
        direction="down",
        speed=200,
        bar_color="#123456",
        background_color="#000000",
        bar_gap=0,
        shade_by_velocity=True,
        fade_out=True,
        second_markers=True,
        note_names=True,
    )
    saved.save()
    assert NoteLaneSettings.load() == saved


def test_lane_settings_that_no_longer_make_sense_fall_back(scratch_settings):
    QSettings().setValue("note_lane/direction", "sideways")
    QSettings().setValue("note_lane/speed", 10_000)
    QSettings().setValue("note_lane/bar_gap", -3)
    loaded = NoteLaneSettings.load()
    assert loaded.direction == NoteLaneSettings().direction
    assert loaded.speed == MAX_SCROLL_SPEED
    assert loaded.bar_gap == 0


def test_the_dialog_shows_and_drives_the_lane_settings(scratch_settings):
    dialog = SettingsDialog(
        PianoRollSettings(), SoundSettings(), lane=NoteLaneSettings(speed=90)
    )
    assert dialog.lane_speed_spin.value() == 90
    assert dialog.lane_match_keys_check.isChecked()
    assert not dialog.lane_color_button.isEnabled()

    heard = []
    dialog.lane_changed.connect(heard.append)
    dialog.lane_speed_spin.setValue(300)
    dialog.lane_direction_combo.setCurrentIndex(
        dialog.lane_direction_combo.findData("down")
    )
    dialog.lane_names_check.setChecked(True)
    assert [s.speed for s in heard] == [300, 300, 300]
    assert heard[-1].direction == "down"
    assert heard[-1].note_names
    assert dialog.lane == heard[-1]
    assert NoteLaneSettings.load() == heard[-1]


def test_unticking_same_as_keys_starts_from_the_keys_colour(scratch_settings):
    dialog = SettingsDialog(
        PianoRollSettings(highlight_color="#ab34cd"), SoundSettings()
    )
    dialog.lane_match_keys_check.setChecked(False)
    assert dialog.lane.bar_color == "#ab34cd"
    assert dialog.lane_color_button.isEnabled()
    dialog.lane_match_keys_check.setChecked(True)
    assert dialog.lane.bar_color == ""


def test_restore_defaults_covers_the_lane(scratch_settings):
    dialog = SettingsDialog(
        PianoRollSettings(), SoundSettings(), lane=NoteLaneSettings(speed=300)
    )
    dialog._restore_defaults()
    assert dialog.lane == NoteLaneSettings()
    assert dialog.lane_speed_spin.value() == NoteLaneSettings().speed


# -- the lane drawing by them ---------------------------------------------------


def test_a_switched_off_lane_takes_no_notes(lane):
    lane.note_on(60)
    lane.apply_settings(NoteLaneSettings(enabled=False))
    assert not lane.scrolling
    lane.note_on(60)
    assert not lane.scrolling


def test_speed_is_read_from_the_settings(lane, clock):
    lane.apply_settings(NoteLaneSettings(speed=240))
    lane.note_on(60)
    clock(0.5)
    (rect,) = rects(lane, clock.now())
    assert rect.height() == pytest.approx(120)


def test_bars_fall_from_the_top_when_told_to(lane, clock):
    lane.apply_settings(NoteLaneSettings(direction="down"))
    lane.note_on(60)
    clock(0.5)
    lane.note_off(60)
    clock(0.25)
    (rect,) = rects(lane, clock.now())
    assert rect.top() == pytest.approx(0.25 * SPEED)
    assert rect.height() == pytest.approx(0.5 * SPEED)


def test_a_bar_gap_of_zero_lets_bars_touch(roll, lane, clock):
    lane.apply_settings(NoteLaneSettings(bar_gap=0))
    lane.note_on(60)
    clock(0.1)
    (rect,) = rects(lane, clock.now())
    x, width, _ = roll.key_span(60)
    assert (rect.left(), rect.right()) == (round(x), round(x + width))


def test_a_colour_of_its_own_overrides_the_keys(lane):
    lane.apply_settings(NoteLaneSettings(bar_color="#00ff00"))
    assert lane._brushes[False, 0].name() == "#00ff00"


def test_velocity_shading_draws_soft_notes_fainter(lane, clock):
    lane.apply_settings(NoteLaneSettings(shade_by_velocity=True))
    lane.note_on(60, 10)
    lane.note_on(62, 127)
    clock(0.1)
    groups = {
        key: placed
        for key, placed in lane._rects(clock.now(), HEIGHT).items()
        if placed
    }
    assert set(groups) == {(False, 0), (False, VELOCITY_LEVELS - 1)}
    faint = lane._brushes[False, 0]
    full = lane._brushes[False, VELOCITY_LEVELS - 1]
    assert full.name() == PianoRollSettings().highlight_color
    assert faint.lightness() < full.lightness()
    assert faint.alpha() == 255  # blended, not translucent


def test_switching_shading_off_keeps_a_shaded_bar_drawable(lane, clock):
    """A louder bar must still find a brush once the fainter ones are gone."""
    lane.apply_settings(NoteLaneSettings(shade_by_velocity=True))
    lane.note_on(62, 127)
    clock(0.1)
    lane.apply_settings(NoteLaneSettings(shade_by_velocity=False))
    groups = lane._rects(clock.now(), float(HEIGHT))
    assert set(groups) == {(False, 0), (True, 0)}
    assert len(groups[False, 0]) == 1


def test_note_names_are_remembered_from_when_the_key_was_struck(roll, lane):
    lane.apply_settings(NoteLaneSettings(note_names=True))
    lane.note_on(60)
    roll.octave_shift = 1
    assert lane._held[60].label == "C4"


def test_bars_keep_a_steady_pixel_height_as_they_travel(lane, clock):
    """A bar 37.3 px long must not flicker between 37 and 38 as it climbs."""
    lane.note_on(60)
    clock(37.3 / SPEED)
    lane.note_off(60)
    heights = set()
    for _ in range(60):
        clock(0.0163)  # a frame that is not a whole number of pixels
        (rect,) = rects(lane, clock.now())
        heights.add(rect.height())
        assert rect.top() == int(rect.top())
    assert heights == {37}


def test_released_bars_travel_together_without_shifting_against_each_other(lane, clock):
    """Bars let go at odd instants must still climb as one sheet.

    Each bar rounding its own distance to whole pixels lets neighbours step
    on different frames, so the offset between two of them flickers by a
    pixel -- short notes close together visibly wiggle.
    """
    for note, held, rest in (
        (60, 0.0431, 0.0517),
        (62, 0.0713, 0.0289),
        (64, 0.0377, 0.0),
    ):
        lane.note_on(note)
        clock(held)
        lane.note_off(note)
        clock(rest)
    offsets = set()
    for _ in range(60):
        clock(0.0163)
        tops = [
            rect.top()
            for rect in sorted(rects(lane, clock.now()), key=lambda r: r.left())
        ]
        offsets.add((tops[1] - tops[0], tops[2] - tops[1]))
    assert len(offsets) == 1


def test_the_fade_is_only_built_when_asked_for(lane):
    assert lane._fade is None
    lane.apply_settings(NoteLaneSettings(fade_out=True))
    assert lane._fade is not None
