"""The knobs on the piano window: what each one does to the sound.

Volume, tone, tune, attack, chorus and the octave shift, tested on the
audio they produce rather than on the widgets that drive them.
"""

import numpy as np
import pytest

from pianoplayer import midi, sound
from pianoplayer.chorus import Chorus
from pianoplayer.delay import Delay
from pianoplayer.piano_roll import PianoRollWidget
from pianoplayer.reverb import Reverb
from pianoplayer.saturation import Saturator
from pianoplayer.tone import ToneFilter

SR = 44100


def sine(hz, seconds=0.5, rate=SR):
    """Return a stereo sine, as a (frames, 2) float32 buffer."""
    t = np.arange(int(seconds * rate)) / rate
    wave = np.sin(2 * np.pi * hz * t).astype(np.float32)
    return np.column_stack((wave, wave))


def rms(audio):
    return float(np.sqrt((audio.astype(np.float64) ** 2).mean()))


def settled(audio, filter_):
    """Drop the first kernel's worth, which is still filling up."""
    return audio[filter_.delay * 2 :]


# -- tone --------------------------------------------------------------------


def test_flat_tone_passes_the_signal_through_delayed():
    tone = ToneFilter(SR)
    source = sine(440)
    out = tone.process(source.copy())
    assert np.allclose(out[tone.delay :], source[: -tone.delay], atol=1e-6)


def test_tilting_up_brightens_and_tilting_down_mellows():
    """Either end moves each band by at least 6 dB, in opposite directions."""
    low, high = sine(100), sine(5000)
    levels = {}
    for tilt in (-1.0, 0.0, 1.0):
        for name, source in (("low", low), ("high", high)):
            tone = ToneFilter(SR)
            tone.tilt = tilt
            levels[tilt, name] = rms(settled(tone.process(source.copy()), tone))

    assert levels[1.0, "high"] > levels[0.0, "high"] * 2
    assert levels[1.0, "low"] < levels[0.0, "low"] / 2
    assert levels[-1.0, "high"] < levels[0.0, "high"] / 2
    assert levels[-1.0, "low"] > levels[0.0, "low"] * 2


def test_the_tilt_is_gradual_rather_than_a_step_at_the_pivot():
    """Bands next to each other differ, so a turn is heard across the range."""
    tone = ToneFilter(SR)
    tone.tilt = 1.0
    levels = [rms(settled(tone.process(sine(hz)), tone)) for hz in (200, 400, 800)]
    assert levels[0] < levels[1] < levels[2]


def test_tone_is_the_same_however_the_blocks_are_cut():
    source = sine(1000, seconds=0.1)
    whole = ToneFilter(SR)
    whole.tilt = 0.6
    expected = whole.process(source.copy())

    chunked = ToneFilter(SR)
    chunked.tilt = 0.6
    out = source.copy()
    for start in range(0, len(out), 137):
        chunked.process(out[start : start + 137])
    assert np.allclose(out, expected, atol=1e-6)


def test_tone_tilt_is_clamped():
    tone = ToneFilter(SR)
    tone.tilt = 9.0
    assert tone.tilt == 1.0
    tone.tilt = -9.0
    assert tone.tilt == -1.0


def test_reset_clears_the_carried_over_tail():
    tone = ToneFilter(SR)
    tone.tilt = 0.5
    tone.process(sine(440, seconds=0.05))
    tone.reset()

    fresh = ToneFilter(SR)
    fresh.tilt = 0.5
    source = sine(440, seconds=0.05)
    assert np.array_equal(tone.process(source.copy()), fresh.process(source.copy()))


# -- volume ------------------------------------------------------------------


def voice(rate=SR, seconds=0.2):
    """Return a voice on a constant sample, so the output is just the envelope."""
    data = np.ones((int(rate * seconds), 2), dtype=np.float32)
    return sound.Voice(
        data, step=1.0, gain=0.1, note=60, attack_frames=1, release_frames=rate
    )


def player(**config):
    """Return a sampler with no instrument, fed voices by hand."""
    instrument = _SilentInstrument()
    options = {"reverb_mix": 0.0, **config}
    return sound.Sampler(
        instrument, sound.SampleLibrary(), sound.EngineConfig(**options)
    )


class _SilentInstrument:
    """The little of `sfz.Instrument` that `Sampler` touches at construction."""

    sustain_cc = 64
    default_switch = None

    def initial_cc(self):
        return {}


def render(sampler_, blocks=8, frames=512):
    return np.concatenate([sampler_.render(frames).copy() for _ in range(blocks)])


def render_voice(one, blocks, frames=512):
    """Render a voice on its own, so the output is just its envelope."""
    out = []
    for _ in range(blocks):
        block = np.zeros((frames, 2), dtype=np.float32)
        one.render_into(block)
        out.append(block[:, 0].copy())
    return np.concatenate(out)


def test_volume_scales_the_mix():
    quiet, loud = player(volume=0.5), player(volume=1.0)
    for each in (quiet, loud):
        each._voices.append(voice())
    assert rms(render(quiet)) == pytest.approx(rms(render(loud)) / 2, rel=0.02)


def test_volume_is_clamped_to_the_usable_range():
    sampler_ = player()
    sampler_.volume = 99.0
    assert sampler_.volume == sound.MAX_VOLUME
    sampler_.volume = -1.0
    assert sampler_.volume == 0.0


def test_volume_at_zero_is_silence():
    sampler_ = player(volume=0.0)
    sampler_._voices.append(voice())
    assert rms(render(sampler_)) == 0.0


# -- tune --------------------------------------------------------------------


def test_tuning_shifts_the_read_rate():
    one = voice()
    one.retune(2.0 ** (100 / 1200))  # a semitone up
    assert one.step == pytest.approx(1.0594631)
    one.retune(1.0)
    assert one.step == 1.0


def test_tuning_bends_notes_that_are_already_sounding():
    sampler_ = player()
    sounding = voice()
    sampler_._voices.append(sounding)

    sampler_.tune_cents = 50
    sampler_.render(512)
    assert sounding.step == pytest.approx(2.0 ** (50 / 1200))


def test_tuning_is_clamped_to_a_semitone_either_way():
    sampler_ = player()
    sampler_.tune_cents = 5000
    assert sampler_.tune_cents == sound.MAX_TUNE_CENTS
    sampler_.tune_cents = -5000
    assert sampler_.tune_cents == -sound.MAX_TUNE_CENTS


# -- attack ------------------------------------------------------------------


def test_attack_floors_the_regions_own_ramp():
    sampler_ = player()
    sampler_.attack_seconds = 0.5
    assert sampler_._seconds_to_frames(sampler_.attack_seconds) == SR // 2


def test_attack_is_clamped():
    sampler_ = player()
    sampler_.attack_seconds = 99.0
    assert sampler_.attack_seconds == sound.MAX_ATTACK_SECONDS
    sampler_.attack_seconds = -1.0
    assert sampler_.attack_seconds == 0.0


def test_a_long_attack_makes_a_note_swell_rather_than_land():
    slow = sound.Voice(
        np.ones((SR, 2), dtype=np.float32),
        step=1.0,
        gain=1.0,
        note=60,
        attack_frames=SR // 2,
        release_frames=SR,
    )
    envelope = render_voice(slow, blocks=SR // 512)
    assert envelope[512] < 0.05, "still arriving after one block"
    assert 0.45 < envelope[SR // 4] < 0.55, "half way up half way through"
    assert envelope[SR // 2 + 512] == pytest.approx(1.0)


# -- chorus ------------------------------------------------------------------


def test_chorus_off_is_a_bit_exact_bypass():
    effect = Chorus(SR)
    source = sine(440, seconds=0.1)
    assert np.array_equal(effect.process(source.copy()), source)


def test_chorus_adds_a_delayed_copy_that_moves():
    """The delayed copy drifts in and out of phase with the dry signal.

    A fixed delay would comb a steady sine to one steady level; a wandering
    one walks the two copies through each other over the LFO cycle.
    """
    effect = Chorus(SR)
    effect.mix = 1.0
    source = sine(440, seconds=2.5)
    out = effect.process(source.copy())

    # One channel: the two are a quarter cycle apart, so averaging them
    # would fill in each other's dips -- which is the point of the offset.
    window = SR // 10
    levels = [
        rms(out[at : at + window, 0]) for at in range(0, len(out) - window, window)
    ]
    assert max(levels) > rms(source[:, 0]), "the copy reinforces at some point"
    assert min(levels) < rms(source[:, 0]) / 2, "and cancels at another"


def test_chorus_is_the_same_however_the_blocks_are_cut():
    whole, chunked = Chorus(SR), Chorus(SR)
    whole.mix = chunked.mix = 0.7
    source = sine(330, seconds=0.2)
    expected = whole.process(source.copy())

    out = source.copy()
    for start in range(0, len(out), 251):
        chunked.process(out[start : start + 251])
    assert np.allclose(out, expected, atol=1e-6)


def test_a_bypassed_chorus_still_fills_its_delay_line():
    """Turning the knob up starts from what was played, not from silence."""
    warm = Chorus(SR)
    warm.process(sine(440, seconds=0.5))
    warm.mix = 1.0

    cold = Chorus(SR)
    cold.mix = 1.0
    source = sine(440, seconds=0.05)
    assert not np.allclose(warm.process(source.copy()), cold.process(source.copy()))


# -- octave shift ------------------------------------------------------------


def test_the_octave_shift_moves_which_key_is_sounded():
    sampler_ = player()
    assert sampler_._sounding_note(60) == 60
    sampler_.octave_shift = 1
    assert sampler_._sounding_note(60) == 72
    sampler_.octave_shift = -2
    assert sampler_._sounding_note(60) == 36


def test_the_octave_shift_stays_inside_the_midi_range():
    sampler_ = player()
    sampler_.octave_shift = 3
    assert sampler_._sounding_note(120) == 127
    sampler_.octave_shift = -3
    assert sampler_._sounding_note(10) == 0


def test_the_octave_shift_is_clamped():
    sampler_ = player()
    sampler_.octave_shift = 99
    assert sampler_.octave_shift == sound.MAX_OCTAVE_SHIFT
    sampler_.octave_shift = -99
    assert sampler_.octave_shift == -sound.MAX_OCTAVE_SHIFT


# -- what the keyboard says it is playing ------------------------------------


def test_the_roll_labels_follow_the_octave_shift():
    roll = PianoRollWidget()
    assert roll.note_label(60) == "C4"
    roll.octave_shift = 1
    assert roll.note_label(60) == "C5"
    roll.octave_shift = -2
    assert roll.note_label(60) == "C2"


def test_the_roll_and_the_sampler_agree_on_every_key():
    roll = PianoRollWidget()
    sampler_ = player()
    for octaves in range(-sound.MAX_OCTAVE_SHIFT, sound.MAX_OCTAVE_SHIFT + 1):
        roll.octave_shift = octaves
        sampler_.octave_shift = octaves
        for note in range(128):
            if not midi.transposes(note, octaves):
                continue
            assert roll.note_label(note) == midi.note_name(
                sampler_._sounding_note(note)
            )


def test_a_key_shifted_off_the_end_is_left_unlabelled():
    """Nothing is left to sound there, so nothing claims to."""
    roll = PianoRollWidget()
    roll.octave_shift = 2
    assert roll.note_label(108) == "", "C8 up two octaves is past MIDI's end"
    assert roll.note_label(96) == "C9", "but C7 still lands on a real note"
    roll.octave_shift = -2
    assert roll.note_label(21) == "", "A0 down two octaves is below MIDI's start"


def test_the_octave_knob_relabels_the_roll_without_an_engine():
    """A machine with no audio still gets a keyboard that says the truth."""
    from pianoplayer.player_window import KNOB_ROLL_APPLIERS

    roll = PianoRollWidget()
    KNOB_ROLL_APPLIERS["octave"](roll, -1)
    assert roll.octave_shift == -1
    assert roll.note_label(60) == "C3"


# -- the pitch wheel ---------------------------------------------------------


def test_the_pitch_wheel_is_read_off_two_seven_bit_bytes():
    assert midi._parse_message([0xE0, 0x00, 0x40]) == midi.PitchBend(8192)
    assert midi._parse_message([0xE0, 0x00, 0x00]).offset == -1.0
    assert midi._parse_message([0xE0, 0x7F, 0x7F]).offset == pytest.approx(
        1.0, abs=1e-3
    )
    # The channel nibble is not part of the status.
    assert midi._parse_message([0xE5, 0x00, 0x60]).offset == 0.5


def test_the_pitch_wheel_bends_notes_that_are_already_sounding():
    sampler_ = player()
    sounding = voice()
    sampler_._voices.append(sounding)

    sampler_.pitch_bend = 1.0
    sampler_.render(512)
    semitones = sound.PITCH_BEND_SEMITONES
    assert sounding.step == pytest.approx(2.0 ** (semitones / 12))

    sampler_.pitch_bend = 0.0
    sampler_.render(512)
    assert sounding.step == pytest.approx(1.0)


def test_the_wheel_and_the_tune_knob_add_up():
    sampler_ = player()
    sampler_.tune_cents = 50
    sampler_.pitch_bend = -0.5
    cents = 50 - 0.5 * sound.PITCH_BEND_SEMITONES * 100
    one = voice()
    sampler_._voices.append(one)
    sampler_.render(512)
    assert one.step == pytest.approx(2.0 ** (cents / 1200))


def test_the_pitch_wheel_is_clamped():
    sampler_ = player()
    sampler_.pitch_bend = 9.0
    assert sampler_.pitch_bend == 1.0
    sampler_.pitch_bend = -9.0
    assert sampler_.pitch_bend == -1.0


# -- the mod wheel -----------------------------------------------------------


def knob_of(**changes):
    """Return a lone knob, outside a panel, from a spec."""
    from pianoplayer.knob import Knob, KnobSpec

    return Knob(KnobSpec(**{"key": "k", "label": "K", "default": 20, **changes}))


def test_an_unmapped_knob_ignores_the_wheel():
    one = knob_of()
    one.set_modulation(1.0)
    assert one.value == 20


def test_the_wheel_reaches_for_whichever_end_it_is_pushed_towards():
    one = knob_of()
    one.set_mod_wheel(True)
    one.set_modulation(0.0)
    assert one.value == 20
    one.set_modulation(0.5)
    assert one.value == 60, "half way from the knob to the top"
    one.set_modulation(1.0)
    assert one.value == 100
    one.set_modulation(-0.5)
    assert one.value == 10, "half way from the knob to the bottom"
    one.set_modulation(-1.0)
    assert one.value == 0


def test_the_wheel_sits_at_its_middle_for_no_push_at_all():
    from pianoplayer.knob import mod_wheel_amount

    assert mod_wheel_amount(64) == 0.0
    assert mod_wheel_amount(0) == -1.0
    assert mod_wheel_amount(127) == 1.0


def test_the_wheel_reaches_the_ends_before_its_own_travel_runs_out():
    """The point of the sensitivity: a small nudge is already audible."""
    from pianoplayer.knob import MOD_WHEEL_SENSITIVITY, mod_wheel_amount

    assert MOD_WHEEL_SENSITIVITY > 1
    assert mod_wheel_amount(96) == 1.0, "a quarter turn up is already full"
    assert mod_wheel_amount(32) == -1.0, "and a quarter turn down"
    assert mod_wheel_amount(80) == pytest.approx(0.5)
    assert mod_wheel_amount(48) == pytest.approx(-0.5)


def test_the_wheel_only_moves_knobs_that_asked_for_it():
    one, other = knob_of(), knob_of()
    one.set_mod_wheel(True)
    one.set_modulation(-1.0)
    other.set_modulation(-1.0)
    assert one.value == 0
    assert other.value == 20


def test_the_knob_stays_where_it_was_set_under_the_wheel():
    one = knob_of()
    one.set_mod_wheel(True)
    one.set_modulation(1.0)
    assert one.value == 100
    assert one.base_value == 20, "the wheel pushes, it does not rewrite"
    one.set_modulation(0.0)
    assert one.value == 20


def test_unmapping_drops_the_knob_back_to_where_it_is_set():
    one = knob_of()
    one.set_mod_wheel(True)
    one.set_modulation(1.0)
    one.set_mod_wheel(False)
    assert one.value == 20


def test_dragging_a_knob_under_the_wheel_moves_what_it_returns_to():
    one = knob_of()
    one.set_mod_wheel(True)
    one.set_modulation(0.5)
    one.set_value(40)
    assert one.value == 70, "half way from the new setting to the top"
    one.set_modulation(0.0)
    assert one.value == 40


def test_the_right_click_menu_maps_the_knob_to_the_wheel():
    from pianoplayer.knob import MOD_WHEEL_MENU_TEXT

    one = knob_of()
    follow = next(
        action
        for action in one.menu().actions()
        if action.text() == MOD_WHEEL_MENU_TEXT
    )
    assert follow.isCheckable() and not follow.isChecked()

    follow.setChecked(True)
    assert one.mod_wheel, "checking it maps the knob"
    assert next(
        action
        for action in one.menu().actions()
        if action.text() == MOD_WHEEL_MENU_TEXT
    ).isChecked(), "and the menu opens showing it mapped"


def test_a_reset_says_when_the_wheel_is_still_holding_the_knob():
    one = knob_of()
    held = []
    one.reset_held.connect(lambda: held.append(one.value))

    one.set_value(40)
    one.reset()
    assert one.value == 20 and held == [], "nothing in the way: nothing to say"

    one.set_mod_wheel(True)
    one.set_modulation(-1.0)
    one.reset()
    assert one.base_value == 20, "the knob itself is at its default"
    assert held == [0], "but the wheel has it at the bottom, and it says so"


# -- delay -------------------------------------------------------------------


def click(at, length=SR, level=1.0):
    """Return a buffer of silence with one loud sample in it."""
    buffer = np.zeros((length, 2), dtype=np.float32)
    buffer[at] = level
    return buffer


def test_the_delay_repeats_what_went_in():
    echo = Delay(SR)
    echo.mix = 1.0
    out = echo.process(click(0, length=SR))
    time = round(echo.config.time * SR)
    assert out[0, 0] == pytest.approx(1.0), "the dry sample is untouched"
    assert out[time, 0] > 0.1, "and comes back one delay later"
    assert out[time // 2, 0] == 0.0, "with nothing in between"


def test_the_echo_bounces_between_the_channels():
    """Even for a sound played up the middle, which is the point."""
    echo = Delay(SR)
    echo.mix = 1.0
    out = echo.process(click(0, length=4 * SR))
    time = round(echo.config.time * SR)
    assert out[time, 0] > 0 and out[time, 1] == 0, "first repeat comes back left"
    assert out[2 * time, 1] > 0 and out[2 * time, 0] == 0, "the next crosses over"
    assert out[3 * time, 0] > 0 and out[3 * time, 1] == 0, "and back again"


def test_each_repeat_is_quieter_than_the_last():
    echo = Delay(SR)
    echo.mix = 1.0
    out = echo.process(click(0, length=4 * SR))
    time = round(echo.config.time * SR)
    peaks = [float(np.abs(out[at * time]).max()) for at in range(1, 5)]
    assert peaks == sorted(peaks, reverse=True), peaks
    assert peaks[-1] < peaks[0] / 2


def test_the_delay_off_is_a_bit_exact_bypass():
    echo = Delay(SR)
    source = click(10, length=2 * SR)
    assert np.array_equal(echo.process(source.copy()), source)


def test_the_delay_is_the_same_however_the_blocks_are_cut():
    whole, chunked = Delay(SR), Delay(SR)
    whole.mix = chunked.mix = 0.8
    source = click(5, length=SR)
    expected = whole.process(source.copy())

    out = source.copy()
    for start in range(0, len(out), 373):
        chunked.process(out[start : start + 373])
    assert np.allclose(out, expected, atol=1e-6)


# -- saturation --------------------------------------------------------------


def test_saturation_off_is_a_bit_exact_bypass():
    curve = Saturator()
    source = sine(220, seconds=0.1) * 0.3
    assert np.array_equal(curve.process(source.copy()), source)


def test_saturation_adds_harmonics():
    def harmonics(amount):
        curve = Saturator()
        curve.amount = amount
        out = curve.process((sine(220, seconds=1.0) * 0.2).astype(np.float32))
        spectrum = np.abs(np.fft.rfft(out[:, 0].astype(float)))
        return spectrum[440:].sum() / spectrum[220]

    assert harmonics(0.0) == pytest.approx(0.0, abs=1e-6)
    assert harmonics(0.5) > harmonics(0.25) > harmonics(0.0)


def test_saturation_leaves_the_level_alone_where_the_piano_plays():
    """The point of the pivot: the knob changes character, not loudness.

    Squaring the waveform up does add a little energy even with the peak
    held, so this is "within a decibel", not "untouched".
    """
    from pianoplayer.saturation import PIVOT_LEVEL

    source = (sine(220, seconds=0.5) * PIVOT_LEVEL).astype(np.float32)
    curve = Saturator()
    curve.amount = 1.0
    out = curve.process(source.copy())
    assert abs(20 * np.log10(rms(out) / rms(source))) < 1.5
    assert np.abs(out).max() == pytest.approx(PIVOT_LEVEL, rel=0.02), "peak held"


def test_saturation_rounds_off_what_is_louder_than_the_pivot():
    curve = Saturator()
    curve.amount = 1.0
    loud = (sine(220, seconds=0.2) * 0.6).astype(np.float32)
    assert rms(curve.process(loud.copy())) < rms(loud) / 1.5


def test_saturation_is_clamped():
    curve = Saturator()
    curve.amount = 9.0
    assert curve.amount == 1.0
    curve.amount = -9.0
    assert curve.amount == 0.0


# -- engine housekeeping -----------------------------------------------------


def test_a_controller_only_retimes_voices_whose_release_listens_to_it():
    from pianoplayer import sfz

    spec = sound.ReleaseSpec(
        base=0.5, terms=((64, 15.0, sfz.Curve.linear()),), floor=0.01, sample_rate=SR
    )
    one = voice()
    one.release_spec = spec
    before = one.release_frames

    one.update_release({1: 127, 64: 0}, controller=1)  # the mod wheel
    assert one.release_frames == before, "CC1 is nothing to this release"

    one.update_release({1: 127, 64: 127}, controller=64)  # the pedal
    assert one.release_frames == pytest.approx(15.5 * SR, rel=1e-3)


def test_reset_forgets_voices_events_and_tails():
    sampler_ = player()
    sampler_._voices.append(voice())
    sampler_.tune_cents = 20  # queues an event
    sampler_.reset()
    assert sampler_.active_voices == 0
    assert not sampler_._events
    assert np.all(sampler_.render(512) == 0)


def test_the_engine_sleeps_once_everything_has_rung_out():
    sampler_ = player(reverb_mix=0.5, delay_mix=0.5, chorus_mix=0.5)
    sampler_._voices.append(voice())
    render(sampler_, blocks=10 * SR // 512)  # the echoes take seconds to die
    assert sampler_._asleep

    def awake(_buffer):
        raise AssertionError("an effect ran while the engine was asleep")

    for effect in (sampler_.tone, sampler_.chorus, sampler_.delay, sampler_.reverb):
        effect.process = awake
    assert np.all(render(sampler_) == 0)


def test_a_tail_still_ringing_keeps_the_engine_awake():
    sampler_ = player(reverb_mix=0.5, delay_mix=0.5)
    sampler_._voices.append(voice())
    render(sampler_, blocks=SR // 512)  # the voice is over, its echoes are not
    assert sampler_.active_voices == 0
    assert not sampler_._asleep
    assert rms(render(sampler_)) > 1e-4


def test_a_note_wakes_a_sleeping_engine():
    sampler_ = player()
    render(sampler_, blocks=SR // 512)
    assert sampler_._asleep

    sampler_._events.append(sound._Event("add", 60, voice()))
    assert rms(render(sampler_)) > 1e-3
    assert not sampler_._asleep


def test_the_reverb_is_the_same_however_the_blocks_are_cut():
    # 3000 frames is longer than any of its delay lines, 100 shorter than all.
    source = sine(440.0, seconds=0.4)
    outputs = []
    for size in (100, 512, 3000):
        reverb = Reverb(SR)
        audio = source.copy()
        for start in range(0, len(audio), size):
            reverb.process(audio[start : start + size])
        outputs.append(audio)
    assert np.array_equal(outputs[0], outputs[1])
    assert np.array_equal(outputs[0], outputs[2])
    assert not np.array_equal(outputs[0], source)


def test_the_engine_can_adopt_the_rate_the_device_prefers():
    from pianoplayer import sfz

    engine = sound.SoundEngine(_SilentInstrument(), sound.EngineConfig(preload=False))
    engine._adopt_sample_rate(48000)
    assert engine.config.sample_rate == 48000
    assert engine.sampler.config.sample_rate == 48000
    del sfz


# -- learning a controller ---------------------------------------------------


def panel_of():
    from pianoplayer.knob import KnobPanel, KnobSpec

    return KnobPanel(
        [
            KnobSpec("a", "A", default=10),
            KnobSpec("b", "B", minimum=-50, maximum=50, default=0),
        ]
    )


def test_a_learned_controller_is_the_knob():
    strip = panel_of()
    strip.set_controller("a", 74)
    assert strip.control_change(74, 0) is True
    assert strip.value("a") == 0
    strip.control_change(74, 127)
    assert strip.value("a") == 100
    assert strip.control_change(75, 64) is False, "nobody asked for CC75"
    assert strip.value("a") == 100


def test_learning_takes_the_next_controller_the_keyboard_sends():
    strip = panel_of()
    strip.knob("b").begin_learning()
    assert strip.learning_key == "b"

    strip.control_change(21, 127)
    assert strip.knob("b").controller == 21
    assert strip.learning_key is None, "one reading is enough"
    assert strip.value("b") == 50, "and it moved the knob straight away"

    strip.control_change(21, 64)
    assert strip.value("b") == pytest.approx(0, abs=1)


def test_only_one_knob_listens_at_a_time():
    strip = panel_of()
    strip.knob("a").begin_learning()
    strip.knob("b").begin_learning()
    assert not strip.knob("a").learning
    assert strip.learning_key == "b"


def test_learned_controllers_are_remembered():
    strip = panel_of()
    strip.set_controller("a", 7)
    strip.set_controller("b", 10)
    again = panel_of()
    assert again.controllers == {"a": 7, "b": 10}
    again.set_controller("a", None)
    assert panel_of().controllers == {"b": 10}


def test_the_menu_offers_to_learn_and_to_stop():
    from pianoplayer.knob import LEARN_MENU_TEXT, STOP_LEARNING_MENU_TEXT

    one = knob_of()
    texts = [a.text() for a in one.menu().actions()]
    assert LEARN_MENU_TEXT in texts
    one.begin_learning()
    texts = [a.text() for a in one.menu().actions()]
    assert STOP_LEARNING_MENU_TEXT in texts and LEARN_MENU_TEXT not in texts
    one.set_controller(74)
    assert any("74" in t for t in (a.text() for a in one.menu().actions()))


# -- the scroll wheel --------------------------------------------------------


def test_the_scroll_wheel_banks_fractions_of_a_detent():
    """A trackpad's quarter-detents add up to a step instead of rounding away."""
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent

    def scroll(knob, eighths_of_a_degree):
        knob.wheelEvent(
            QWheelEvent(
                QPointF(1, 1),
                QPointF(1, 1),
                QPoint(0, 0),
                QPoint(0, eighths_of_a_degree),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.ScrollUpdate,
                False,
            )
        )

    one = knob_of()
    for _ in range(3):
        scroll(one, 30)
    assert one.value == 20, "three quarters of a detent is not yet a step"
    scroll(one, 30)
    assert one.value == 21
    scroll(one, -120)
    assert one.value == 20, "a whole detent back is a whole step back"


# -- which audio device ------------------------------------------------------


class _FakeSoundDevice:
    """Stands in for sounddevice: a Windows machine with MME and WASAPI."""

    def __init__(self, refuses=()):
        #: Device 0 is what PortAudio calls the default (MME); 3 is WASAPI's.
        self.rates = {None: 44100.0, 0: 44100.0, 3: 48000.0}
        self.refuses = set(refuses)
        self.opened = []
        fake = self

        class OutputStream:
            def __init__(self, samplerate, device=None, **_rest):
                if (device, samplerate) in fake.refuses or device in fake.refuses:
                    raise OSError("invalid device or sample rate")
                fake.opened.append((device, samplerate))

            def start(self):
                pass

            def stop(self):
                pass

            def close(self):
                pass

        self.OutputStream = OutputStream

    def query_hostapis(self):
        return (
            {"name": "MME", "default_output_device": 0},
            {"name": "Windows WASAPI", "default_output_device": 3},
        )

    def query_devices(self, device=None, kind=None):
        return {"default_samplerate": self.rates[device]}


def _engine_on(monkeypatch, platform, fake):
    import sys

    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    monkeypatch.setattr(sound.sys, "platform", platform)
    engine = sound.SoundEngine(_SilentInstrument(), sound.EngineConfig(preload=False))
    engine.start()
    return engine


def test_windows_plays_through_wasapi_at_the_rate_it_runs_at(monkeypatch):
    # PortAudio's default on Windows is MME, a tenth of a second behind the
    # keys; WASAPI only opens at the rate the device is already mixing at.
    fake = _FakeSoundDevice(refuses={(3, 44100)})
    engine = _engine_on(monkeypatch, "win32", fake)
    assert fake.opened == [(3, 48000)]
    assert engine.config.sample_rate == 48000


def test_windows_falls_back_to_the_default_device_if_wasapi_will_not_open(
    monkeypatch,
):
    fake = _FakeSoundDevice(refuses={3})
    engine = _engine_on(monkeypatch, "win32", fake)
    assert fake.opened == [(None, 44100)]
    assert engine.config.sample_rate == 44100


def test_elsewhere_the_default_device_is_the_one_opened(monkeypatch):
    fake = _FakeSoundDevice()
    _engine_on(monkeypatch, "linux", fake)
    assert fake.opened == [(None, 44100)]
