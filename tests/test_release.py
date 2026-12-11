"""Release timing and the sustain pedal, measured on real audio."""

from pathlib import Path

import numpy as np
import pytest

from pianoplayer import sfz, sound

SR = 44100
SFZ = Path("Assets/Samples/SplendidGrandPiano/Splendid Grand Piano.sfz")

pytestmark = pytest.mark.skipif(not SFZ.is_file(), reason="instrument not present")


@pytest.fixture(scope="module")
def instrument():
    return sfz.parse(SFZ)


@pytest.fixture(scope="module")
def library():
    return sound.SampleLibrary()


def sampler(instrument, library, **config):
    # Reverb off: its tail would dominate every level measurement here.
    options = {"reverb_mix": 0.0, "master_gain_db": 0.0, **config}
    return sound.Sampler(instrument, library, sound.EngineConfig(**options))


def render(sampler_, seconds):
    blocks = [sampler_.render(512).copy() for _ in range(int(seconds * SR / 512))]
    return np.concatenate(blocks)


def rms(audio):
    return float(np.sqrt((audio.astype(np.float64) ** 2).mean()))


def test_middle_of_keyboard_rings_after_release(instrument, library):
    """The bug: C4 used to be silent 60 ms after key-up."""
    player = sampler(instrument, library)
    player.note_on(60, 90)
    render(player, 0.5)
    player.note_off(60)
    tail = render(player, 1.0)

    at_100ms = rms(tail[int(0.09 * SR) : int(0.11 * SR)])
    at_500ms = rms(tail[int(0.49 * SR) : int(0.51 * SR)])
    assert at_100ms > 1e-4, "still ringing 100 ms after release"
    assert at_500ms > 1e-5, "still ringing 500 ms after release"


def test_release_time_matches_the_instrument(instrument, library):
    """Roughly 0.69 s for the middle of the keyboard, from ampeg_release_oncc72."""
    player = sampler(instrument, library)
    player.note_on(60, 90)
    render(player, 0.3)
    player.note_off(60)
    tail = render(player, 2.0)

    silent = np.abs(tail).max(axis=1) < 1e-6
    first_silent = int(np.argmax(silent)) if silent.any() else len(tail)
    assert 0.55 * SR < first_silent < 0.85 * SR, first_silent / SR


def test_top_octave_still_rings_undamped(instrument, library):
    """Notes above the damper line carry ampeg_release=10."""
    player = sampler(instrument, library)
    region = instrument.regions_for(100, 90, instrument.initial_cc())[0]
    assert region.number("ampeg_release", 0.0) == 10.0
    spec = player._release_spec(region)
    assert spec.seconds(player.cc_values) > 10.0


@pytest.mark.parametrize(
    ("cc64", "low", "high"),
    [(0, 0.6, 0.8), (64, 5.0, 5.4), (127, 15.4, 16.0)],
)
def test_pedal_lengthens_release(instrument, library, cc64, low, high):
    player = sampler(instrument, library)
    player.control_change(64, cc64)
    region = instrument.regions_for(60, 90, player.cc_values)[0]
    seconds = player._release_spec(region).seconds(player.cc_values)
    assert low < seconds < high, seconds


def test_pedal_keeps_a_released_note_alive(instrument, library):
    player = sampler(instrument, library)
    player.control_change(64, 127)
    player.note_on(60, 90)
    render(player, 0.3)
    player.note_off(60)
    held = render(player, 2.0)
    assert rms(held[-SR // 2 :]) > 1e-4, "pedal down should hold the note"


def test_lifting_the_pedal_damps_a_ringing_note(instrument, library):
    """ampeg_dynamic=1: the envelope re-reads its release time live."""
    player = sampler(instrument, library)
    player.control_change(64, 127)
    player.note_on(60, 90)
    render(player, 0.3)
    player.note_off(60)
    before = render(player, 1.0)

    player.control_change(64, 0)
    after = render(player, 1.5)
    assert rms(before[-SR // 4 :]) > 1e-4
    assert rms(after[-SR // 4 :]) < rms(before[-SR // 4 :]) / 20


def test_pedal_unlocks_the_resonance_layer(instrument, library):
    player = sampler(instrument, library)
    player.note_on(60, 90)
    render(player, 0.05)
    assert player.active_voices == 1

    player.control_change(64, 127)
    player.note_on(62, 90)
    render(player, 0.05)
    assert player.active_voices == 3, "resonance layer joins with the pedal down"


def test_release_knob_shortens_the_tail(instrument, library):
    """CC72 is the instrument's Release control; the knob moves it."""
    player = sampler(instrument, library)
    region = instrument.regions_for(60, 90, player.cc_values)[0]
    default = player._release_spec(region).seconds(player.cc_values)

    player.control_change(72, 0)
    shortest = player._release_spec(region).seconds(player.cc_values)
    player.control_change(72, 127)
    longest = player._release_spec(region).seconds(player.cc_values)

    assert shortest < default < longest
    assert longest == pytest.approx(2.0, abs=0.05)


def test_tails_are_capped_under_a_held_pedal(instrument, library):
    """15-second releases must not pile up without limit."""
    player = sampler(instrument, library, max_voices=16)
    player.control_change(64, 127)
    for note in range(30, 90):
        player.note_on(note, 90)
        player.note_off(note)
        # Long enough for a hurried tail (FAST_RELEASE_SECONDS) to finish,
        # so what is counted is the cap and not fades still in flight.
        render(player, sound.FAST_RELEASE_SECONDS * 1.2)
    allowed = 16 * sound.RELEASE_VOICE_MULTIPLIER
    assert player.active_voices <= allowed, player.active_voices


def test_the_tail_cap_spares_a_key_still_held(instrument, library):
    """Hurrying tails along must never take a note the player is holding."""
    player = sampler(instrument, library, max_voices=4)
    player.control_change(72, 127)  # long releases, so tails pile up fast
    player.note_on(30, 90)  # held for the whole test
    for note in range(40, 100):
        player.note_on(note, 90)
        player.note_off(note)
        render(player, sound.FAST_RELEASE_SECONDS * 1.2)
    assert player.active_voices <= 4 * sound.RELEASE_VOICE_MULTIPLIER
    bass = [voice for voice in player._voices if voice.note == 30]
    assert bass and not any(voice.releasing for voice in bass)


def test_the_release_knob_really_spans_two_seconds(instrument, library):
    """Pins the knob's readout to the instrument it claims to describe.

    The readout says the knob adds up to `RELEASE_SECONDS_AT_FULL` seconds,
    linearly. That comes from `ampeg_release_oncc$RELEASE=2` in this SFZ, so
    if the instrument ever changes the readout must change with it.
    """
    from pianoplayer.player_window import MIDI_MAX, release_spec_for

    engine = sound.SoundEngine(instrument, sound.EngineConfig(preload=False), library)
    controller, seconds_at_full = engine.release_control
    knob = release_spec_for(engine)
    assert knob.default == 35, "from set_hdcc72=0.35"

    player = sampler(instrument, library)
    region = instrument.regions_for(60, 90, player.cc_values)[0]
    spec = player._release_spec(region)
    for percent in (0, 35, 100):
        player.control_change(controller, round(percent / 100 * MIDI_MAX))
        shown = percent / 100 * seconds_at_full
        assert spec.seconds(player.cc_values) == pytest.approx(shown, abs=0.02), (
            percent,
            knob.format(percent),
        )

    assert knob.format(0) == "instant"
    assert knob.format(35) == "700 ms"
    assert knob.format(100) == "2.00 s"


def test_restriking_a_key_under_the_pedal_takes_it_off_the_pedal(instrument, library):
    """Lifting the pedal must not damp a key the player is still pressing.

    This instrument routes its own sustain to CC90, so the pedal-holds-notes
    path is exercised here by pointing it at CC64 the way a plain SFZ would.
    """
    player = sampler(instrument, library)
    player._sustain_cc = 64
    player.control_change(64, 127)
    player.note_on(60, 90)
    player.note_off(60)  # key up, pedal holding it
    render(player, 0.05)
    player.note_on(60, 90)  # key down again, and held
    render(player, 0.05)

    player.control_change(64, 0)  # pedal up, key still down
    render(player, 0.05)
    held = [
        voice for voice in player._voices if voice.note == 60 and not voice.releasing
    ]
    assert held, "the restruck note is still sounding, not damped by the pedal"
