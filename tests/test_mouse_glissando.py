"""Playing the keyboard with the mouse: a press is a finger on the keys.

Checked on the hit-test -- the key under a point, black keys winning where
they overlap the whites -- and on dragging: sliding a held press across the
keyboard lets each key go as the next one is reached, and sliding off the
keyboard lets go altogether.
"""

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QImage, QMouseEvent, QRegion

from pianoplayer.piano_roll import (
    BLACK_KEY_HEIGHT_RATIO,
    BLACK_KEY_WIDTH_RATIO,
    PianoRollWidget,
)
from pianoplayer.settings import PianoRollSettings

WIDTH, HEIGHT = 700, 100
LEFT = Qt.MouseButton.LeftButton
NONE = Qt.MouseButton.NoButton
MODS = Qt.KeyboardModifier.NoModifier


@pytest.fixture
def roll():
    roll = PianoRollWidget(PianoRollSettings(first_note=60, last_note=71))
    roll.show()  # a hidden widget hears about a resize only once it is
    roll.resize(WIDTH, HEIGHT)
    return roll


@pytest.fixture
def heard(roll):
    events = []
    roll.note_pressed.connect(lambda note, _velocity: events.append(("on", note)))
    roll.note_released.connect(lambda note: events.append(("off", note)))
    return events


def mouse(roll, kind, x, y, button=LEFT, buttons=LEFT):
    point = QPointF(x, y)
    event = QMouseEvent(kind, point, point, button, buttons, MODS)
    handler = {
        QEvent.Type.MouseButtonPress: roll.mousePressEvent,
        QEvent.Type.MouseMove: roll.mouseMoveEvent,
        QEvent.Type.MouseButtonRelease: roll.mouseReleaseEvent,
    }[kind]
    handler(event)


def press(roll, x, y):
    mouse(roll, QEvent.Type.MouseButtonPress, x, y)


def move(roll, x, y, buttons=LEFT):
    mouse(roll, QEvent.Type.MouseMove, x, y, button=NONE, buttons=buttons)


def release(roll, x, y):
    mouse(roll, QEvent.Type.MouseButtonRelease, x, y, buttons=NONE)


def centre(roll, note):
    x, width, _is_black = roll.key_span(note)
    return x + width / 2


# -- the hit-test -------------------------------------------------------------


def test_every_key_is_found_at_its_own_centre(roll):
    for note in range(60, 72):
        y = HEIGHT * BLACK_KEY_HEIGHT_RATIO / 2  # inside black and white alike
        assert roll._key_at(centre(roll, note), y) == note


def test_a_black_key_wins_only_where_it_is_drawn(roll):
    x = centre(roll, 61)  # C#, straddling C and D
    assert roll._key_at(x, HEIGHT * BLACK_KEY_HEIGHT_RATIO - 1) == 61
    assert roll._key_at(x, HEIGHT * BLACK_KEY_HEIGHT_RATIO + 1) in (60, 62)
    x_c, width, _ = roll.key_span(60)
    just_inside_c = x_c + width - width * BLACK_KEY_WIDTH_RATIO / 2 - 1
    just_inside_black = x_c + width - width * BLACK_KEY_WIDTH_RATIO / 2 + 1
    assert roll._key_at(just_inside_c, 10) == 60
    assert roll._key_at(just_inside_black, 10) == 61


def test_points_off_the_keyboard_find_nothing(roll):
    assert roll._key_at(-1, 10) is None
    assert roll._key_at(WIDTH + 1, 10) is None
    assert roll._key_at(10, -1) is None
    assert roll._key_at(10, HEIGHT) is None


def test_the_hit_test_agrees_with_the_key_rectangles(roll):
    """The shortcut gives the same answer as a search over the drawn keys."""
    for x in range(0, WIDTH, 3):
        for y in (5, 55, 95):
            found = None
            for key in reversed(roll._keys):
                if key.rect.contains(x, y):
                    found = key.note
                    break
            assert roll._key_at(x, y) == found


# -- dragging -----------------------------------------------------------------


def test_a_press_sounds_the_key_and_a_release_lets_it_go(roll, heard):
    press(roll, centre(roll, 60), 80)
    assert roll.held_notes == [60]
    release(roll, centre(roll, 60), 80)
    assert roll.held_notes == []
    assert heard == [("on", 60), ("off", 60)]


def test_sliding_across_the_keys_plays_each_in_turn(roll, heard):
    press(roll, centre(roll, 60), 80)
    for note in (62, 64, 65):
        move(roll, centre(roll, note), 80)
    release(roll, centre(roll, 65), 80)
    assert heard == [
        ("on", 60),
        ("off", 60),
        ("on", 62),
        ("off", 62),
        ("on", 64),
        ("off", 64),
        ("on", 65),
        ("off", 65),
    ]
    assert roll.held_notes == []


def test_moving_within_the_same_key_changes_nothing(roll, heard):
    press(roll, centre(roll, 60), 80)
    move(roll, centre(roll, 60) + 3, 70)
    move(roll, centre(roll, 60) - 3, 90)
    assert heard == [("on", 60)]


def test_sliding_off_the_keyboard_lets_go_and_back_on_plays_again(roll, heard):
    press(roll, centre(roll, 60), 80)
    move(roll, centre(roll, 60), HEIGHT + 20)
    assert roll.held_notes == []
    move(roll, centre(roll, 62), 80)
    assert roll.held_notes == [62]
    release(roll, centre(roll, 62), 80)
    assert heard == [("on", 60), ("off", 60), ("on", 62), ("off", 62)]


def test_a_move_without_the_button_down_plays_nothing(roll, heard):
    move(roll, centre(roll, 60), 80, buttons=NONE)
    assert heard == []
    assert roll.held_notes == []


def test_the_right_button_is_not_a_finger(roll, heard):
    mouse(
        roll,
        QEvent.Type.MouseButtonPress,
        centre(roll, 60),
        80,
        button=Qt.MouseButton.RightButton,
        buttons=Qt.MouseButton.RightButton,
    )
    assert heard == []


def test_a_key_changing_repaints_only_that_key_and_gets_it_right(roll):
    """Repainting just the part asked for leaves what a full repaint would."""

    def painted():
        image = QImage(roll.size(), QImage.Format.Format_ARGB32)
        roll.render(image)
        return image

    canvas = painted()
    asked = []
    roll.update = lambda *area: asked.append(area)
    # A white key with a black one over each edge, then a black key, then
    # letting the white one go from under them.
    for change, note in ((roll.note_on, 62), (roll.note_on, 61), (roll.note_off, 62)):
        asked.clear()
        change(note)
        (area,) = asked
        assert area, "the whole keyboard was repainted for one key"
        (rect,) = area
        assert rect.width() < WIDTH / 4
        roll.render(canvas, rect.topLeft(), QRegion(rect))
        assert canvas == painted()
