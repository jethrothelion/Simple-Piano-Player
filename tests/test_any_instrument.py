"""Nothing about the knobs or the loader may assume the bundled piano."""

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from pianoplayer import loader, sfz, sound


def instrument(**globals_):
    return sfz.Instrument(path=Path("any.sfz"), regions=[], globals=globals_)


def _silent_engine(inst):
    return sound.SoundEngine(inst, sound.EngineConfig(preload=False))


# -- finding the release control -------------------------------------------


def test_an_instrument_with_no_release_controller_says_so():
    assert instrument().release_control() is None
    # The pedal's own release modulation is half-pedalling, not a control.
    assert instrument(ampeg_releasecc64="15").release_control() is None


def test_the_release_controller_is_read_from_the_global_opcode():
    assert instrument(ampeg_release_oncc72="2").release_control() == (72, 2.0)
    assert instrument(ampeg_releasecc21="0.5").release_control() == (21, 0.5)


def test_a_labelled_release_controller_wins_over_an_unlabelled_one():
    inst = sfz.Instrument(
        path=Path("any.sfz"),
        regions=[],
        control={"label_cc80": "Release"},
        globals={"ampeg_release_oncc72": "1", "ampeg_release_oncc80": "3"},
    )
    assert inst.release_control() == (80, 3.0)


# -- the knob fits itself to the instrument --------------------------------


def test_release_knob_becomes_a_floor_without_a_controller():
    from pianoplayer.player_window import KNOB_APPLIERS, release_spec_for

    engine = _silent_engine(instrument())
    spec = release_spec_for(engine)
    assert spec.default == 0
    assert spec.format(0) == "instant"
    assert spec.format(100) == f"{sound.MAX_RELEASE_SECONDS:.2f} s"

    KNOB_APPLIERS["release"](engine, 50)
    assert engine.release_seconds == pytest.approx(sound.MAX_RELEASE_SECONDS / 2)
    assert 72 not in engine.sampler.cc_values, "no controller was invented"


def test_release_knob_drives_the_controller_when_there_is_one():
    from pianoplayer.player_window import KNOB_APPLIERS, release_spec_for

    inst = sfz.Instrument(
        path=Path("any.sfz"),
        regions=[],
        control={"set_hdcc20": "0.5"},
        globals={"ampeg_release_oncc20": "4"},
    )
    engine = _silent_engine(inst)
    spec = release_spec_for(engine)
    assert spec.default == 50, "resting where the SFZ sets the controller"
    assert spec.format(100) == "4.00 s"

    KNOB_APPLIERS["release"](engine, 100)
    assert engine.sampler.cc_values[20] == 127
    assert engine.release_seconds == 0, "the floor stays out of it"


def test_the_strip_can_be_built_with_no_engine_at_all():
    from pianoplayer.player_window import KNOB_SPECS, knob_specs_for

    specs = knob_specs_for(None)
    assert [spec.key for spec in specs] == [spec.key for spec in KNOB_SPECS]
    assert next(s for s in specs if s.key == "release").default == 0


# -- the loader -------------------------------------------------------------


def test_the_bundled_instrument_is_the_fallback():
    loader.forget_instrument()
    assert loader.resolve_instrument() == loader.find_default_instrument()


def test_a_remembered_instrument_is_used_only_while_it_exists(tmp_path):
    bundled = loader.find_default_instrument()
    if bundled is None:
        pytest.skip("no bundled instrument")
    loader.remember_instrument(bundled)
    assert loader.resolve_instrument() == bundled

    loader.remember_instrument(tmp_path / "gone.sfz")
    assert loader.resolve_instrument() == bundled, "a missing file falls back"
    loader.forget_instrument()


def test_an_explicit_path_always_wins(tmp_path):
    asked = tmp_path / "mine.sfz"
    assert loader.resolve_instrument(asked) == asked


def test_loading_nothing_or_nonsense_explains_itself(tmp_path):
    """Every failure is an InstrumentError with a message fit for a dialog.

    Both bad files here fail before any audio device is touched: a missing
    sample would only silence one region, which is not a loading failure.
    """
    with pytest.raises(loader.InstrumentError, match="No instrument"):
        loader.load_sound_engine(None, show_progress=False)

    empty = tmp_path / "empty.sfz"
    empty.write_text("<control>\ndefault_path=samples/\n")
    with pytest.raises(loader.InstrumentError, match="cannot sound"):
        loader.load_sound_engine(empty, show_progress=False)

    broken = tmp_path / "broken.sfz"
    broken.write_text('#include "nowhere.txt"\n')
    with pytest.raises(loader.InstrumentError, match="Could not read"):
        loader.load_sound_engine(broken, show_progress=False)


# -- which regions a key sets off -------------------------------------------


def written(tmp_path, text):
    path = tmp_path / "written.sfz"
    path.write_text(text)
    return sfz.parse(path)


def sounded(inst, note, velocity=100):
    return [r.sample_path.name for r in inst.regions_for(note, velocity, {})]


def test_key_stands_for_the_range_and_the_pitch_at_once(tmp_path):
    inst = written(
        tmp_path,
        "<region> sample=d.wav key=62\n"
        "<region> sample=c.wav key=c5\n"
        "<region> sample=wide.wav key=40 lokey=38 hikey=41\n",
    )
    assert sounded(inst, 62) == ["d.wav"]
    assert sounded(inst, 72) == ["c.wav"]
    assert sounded(inst, 61) == [], "a region that is one key is not every key"
    by_sample = {r.sample_path.name: r for r in inst.regions}
    assert by_sample["d.wav"].pitch_keycenter == 62
    # Spelled out, the range wins; the pitch is still the key's.
    assert sounded(inst, 38) == sounded(inst, 41) == ["wide.wav"]
    assert by_sample["wide.wav"].pitch_keycenter == 40


def test_regions_kept_for_other_moments_do_not_sound_on_the_press(tmp_path):
    # Key-up samples and pedal thumps are not played yet -- and must not
    # come out on the key going down instead, on top of the note.
    inst = written(
        tmp_path,
        "<region> sample=note.wav key=60\n"
        "<region> sample=first.wav key=60 trigger=first\n"
        "<group> trigger=release <region> sample=damper.wav key=60\n"
        "<group> trigger=release_key <region> sample=thump.wav key=60\n"
        "<group> trigger=legato <region> sample=slur.wav key=60\n"
        "<group> <region> sample=pedal.wav on_locc64=64 on_hicc64=127\n",
    )
    assert sounded(inst, 60) == ["note.wav", "first.wav"]


def test_looking_regions_up_by_key_finds_what_asking_each_one_does(tmp_path):
    inst = written(
        tmp_path,
        "<region> sample=all.wav\n"
        "<region> sample=low.wav lokey=0 hikey=59\n"
        "<region> sample=soft.wav lokey=55 hikey=65 hivel=63\n"
        "<region> sample=loud.wav lokey=55 hikey=65 lovel=64\n"
        "<region> sample=nowhere.wav lokey=-1 hikey=-1\n",
    )
    for note in (0, 54, 55, 59, 60, 65, 66, 127):
        for velocity in (1, 63, 64, 127):
            asked = [
                r.sample_path.name
                for r in inst.regions
                if r.matches(note, velocity, {})
            ]
            assert sounded(inst, note, velocity) == asked  # and in file order


# -- holding samples smaller -------------------------------------------------


@pytest.fixture
def recorded(tmp_path):
    """Write a second of a quiet, decaying 24-bit stereo tone to a file."""
    t = np.arange(44100) / 44100
    wave = 0.4 * np.sin(2 * np.pi * 220.0 * t) * np.exp(-3.0 * t)
    path = tmp_path / "note.wav"
    sf.write(path, np.column_stack((wave, wave * 0.5)), 44100, subtype="PCM_24")
    return path


def held_voice(library, path):
    """Play a file through a voice the way the sampler would build it."""
    data, _rate = library.load(path)
    one = sound.Voice(data, 1.25, 0.5 * library.scale, 60, 1, 4410)
    out = np.zeros((4096, 2), dtype=np.float32)
    one.render_into(out)  # the attack, and on into the note
    one.release()
    tail = np.zeros((4096, 2), dtype=np.float32)
    one.render_into(tail)
    return np.concatenate((out, tail))


def test_samples_held_smaller_take_a_half_and_a_quarter_the_memory(recorded):
    sizes = {}
    for bits in (32, 24, 16, 8):
        library = sound.SampleLibrary(bits)
        library.load(recorded)
        sizes[bits] = library.bytes_held
    assert sizes[24] * 4 == sizes[32] * 3
    assert sizes[16] * 2 == sizes[32]
    assert sizes[8] * 4 == sizes[32]


def test_samples_held_smaller_play_at_the_same_level(recorded):
    exact = held_voice(sound.SampleLibrary(), recorded)
    assert np.abs(exact).max() > 0.1
    for bits, worst in ((16, 1e-4), (8, 1e-2)):
        smaller = held_voice(sound.SampleLibrary(bits), recorded)
        assert smaller.dtype == np.float32
        assert np.abs(smaller - exact).max() < worst, f"{bits}-bit strayed"


def test_a_24_bit_instrument_held_at_24_bits_loses_nothing(recorded):
    exact = held_voice(sound.SampleLibrary(), recorded)
    packed = held_voice(sound.SampleLibrary(24), recorded)
    assert np.array_equal(packed, exact)


def test_packing_keeps_the_sign_and_both_ends_of_the_range():
    wide = np.array([[-(2**31), 2**31 - 256], [-256, 256], [0, 5 << 8]], dtype=np.int32)
    packed = sound._pack24(wide)
    assert packed.shape == (3, 2, 3)
    assert np.array_equal(sound._unpack24(packed), wide.astype(np.float32))


def test_a_library_cannot_be_asked_for_a_depth_that_saves_nothing():
    with pytest.raises(ValueError, match="8, 16, 24 or 32"):
        sound.SampleLibrary(12)


def test_an_engine_builds_the_library_its_config_asks_for():
    engine = sound.SoundEngine(
        instrument(), sound.EngineConfig(preload=False, sample_bits=16)
    )
    assert engine.library.bits == 16
    assert engine.library.scale == pytest.approx(1 / 32768)
