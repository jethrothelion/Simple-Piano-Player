"""Instruments that are not the bundled piano: what it takes to play them.

Drum kits, sustaining instruments, libraries written on Windows and
libraries split across a hundred files. Each instrument here is written
out for the test, with samples that make the result easy to measure: a
steady level where it is loudness that matters, a sine where it is pitch
or the seam of a loop.
"""

import struct

import numpy as np
import pytest
import soundfile as sf

from pianoplayer import loader, sfz, sound

SR = 44100
BLOCK = 512
#: Frames in one cycle of the sine `tone` writes: 441 Hz.
PERIOD = 100


def steady(path, seconds=1.0, level=0.5):
    """Write a sample that is one level all the way through."""
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, np.full(int(SR * seconds), level, dtype=np.float32), SR)
    return path


def tone(path, frames=1000, level=0.5, silent_from=None):
    """Write a sine that fits a whole number of cycles into any 100 frames.

    Silent from `silent_from` on, for telling a loop that goes back to its
    start from one that reads on past its end.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    wave = level * np.sin(2 * np.pi * np.arange(frames) / PERIOD)
    if silent_from is not None:
        wave[silent_from:] = 0.0
    sf.write(path, wave.astype(np.float32), SR, subtype="FLOAT")
    return path


def written(folder, text, name="written.sfz"):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return sfz.parse(path)


def player(inst):
    """Return a sampler with nothing between the voices and the output."""
    config = sound.EngineConfig(sample_rate=SR, reverb_mix=0.0, master_gain_db=0.0)
    return sound.Sampler(inst, sound.SampleLibrary(), config)


def render(sampler, seconds):
    blocks = max(1, round(seconds * SR / BLOCK))
    return np.concatenate([sampler.render(BLOCK).copy() for _ in range(blocks)])


def level(audio):
    """How loud a stretch is: the larger channel's peak."""
    return float(np.abs(audio).max())


def names(regions):
    return [region.sample_path.name for region in regions]


def pressed(sampler, note, velocity=100):
    """Press a key and say which samples it started, in file order."""
    by_data = {
        id(sampler.library.load(region.sample_path)[0]): region.sample_path.name
        for region in sampler.instrument.regions
        if region.sample_path.is_file()
    }
    sampler.note_on(note, velocity)
    sampler._apply_events()
    started = [voice for voice in sampler._voices if voice.born == sampler._presses]
    return [by_data[id(voice.data)] for voice in started]


def held(sampler, note, seconds):
    """Press a key and return what its voices alone play, left channel.

    Rendered straight from the voices rather than through the sampler: the
    tone control shifts phase even set flat, and these are compared with a
    sine frame for frame.
    """
    sampler.note_on(note, 127)
    sampler._apply_events()
    voices = [voice for voice in sampler._voices if voice.born == sampler._presses]
    blocks = []
    for _ in range(round(seconds * SR / BLOCK)):
        buffer = np.zeros((BLOCK, 2), dtype=np.float32)
        for voice in voices:
            voice.render_into(buffer)
        blocks.append(buffer[:, 0])
    return np.concatenate(blocks)


# -- finding the files an instrument names ------------------------------------


def test_a_sample_is_found_whatever_the_capitals_and_slashes(tmp_path):
    steady(tmp_path / "Samples" / "Grand" / "C4.wav")
    inst = written(tmp_path, "<region> sample=samples\\GRAND\\c4.WAV key=60\n")
    assert inst.regions[0].sample_path == tmp_path / "Samples" / "Grand" / "C4.wav"
    assert player(inst).note_on(60, 100) == 1


def test_a_sample_since_converted_is_found_under_its_new_extension(tmp_path):
    sf.write(tmp_path / "C4.flac", np.zeros(64, dtype=np.float32), SR)
    inst = written(tmp_path, "<region> sample=C4.wav key=60\n")
    assert inst.regions[0].sample_path.name == "C4.flac"


def test_default_path_is_a_prefix_or_a_folder_with_the_slash_left_off(tmp_path):
    steady(tmp_path / "samples" / "Piano_C4.wav")
    prefix = written(
        tmp_path,
        "<control> default_path=samples/Piano_\n<region> sample=C4.wav\n",
        "prefix.sfz",
    )
    folder = written(
        tmp_path,
        "<control> default_path=samples\n<region> sample=Piano_C4.wav\n",
        "folder.sfz",
    )
    for inst in (prefix, folder):
        assert inst.regions[0].sample_path == tmp_path / "samples" / "Piano_C4.wav"


def test_a_sample_that_is_nowhere_keeps_the_path_it_was_given(tmp_path):
    inst = written(
        tmp_path, "<control> default_path=Samples/\n<region> sample=gone.wav\n"
    )
    assert inst.regions[0].sample_path == tmp_path / "Samples" / "gone.wav"


def test_an_instrument_with_none_of_its_samples_says_so(tmp_path):
    path = tmp_path / "moved.sfz"
    path.write_text("<region> sample=a.wav key=60\n<region> sample=b.wav key=61\n")
    with pytest.raises(loader.InstrumentError, match="none of its 2 samples"):
        loader.load_sound_engine(path, show_progress=False)


# -- reading the file ---------------------------------------------------------


def test_includes_start_from_the_instrument_not_from_the_file_including(tmp_path):
    # How the big drum libraries are laid out: the instrument includes a
    # map, the map includes its pieces, and every path is from the top.
    maps = tmp_path / "maps"
    (maps / "kick").mkdir(parents=True)
    (maps / "kick_map.sfz").write_text('#include "maps/kick/close.sfz"\n')
    (maps / "kick" / "close.sfz").write_text("<region> sample=kick.wav key=36\n")
    inst = written(tmp_path, '#include "MAPS/kick_map.sfz"\n', "kit.sfz")
    assert names(inst.regions) == ["kick.wav"]


def test_an_include_beside_the_file_that_asks_for_it_still_works(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "outer.txt").write_text('#include "inner.txt"\n')
    (tmp_path / "data" / "inner.txt").write_text("<region> sample=a.wav\n")
    inst = written(tmp_path, '#include "data/outer.txt"\n')
    assert names(inst.regions) == ["a.wav"]


def test_a_missing_include_costs_only_what_was_in_it(tmp_path):
    inst = written(
        tmp_path, '<region> sample=a.wav\n#include "gone.sfz"\n<region> sample=b.wav\n'
    )
    assert names(inst.regions) == ["a.wav", "b.wav"]
    # With nothing else to play, the include is the reason, and is named.
    with pytest.raises(sfz.SfzError, match=r"missing file .*gone\.sfz"):
        written(tmp_path, '#include "gone.sfz"\n', "only.sfz")


def test_a_file_that_includes_itself_is_read_once(tmp_path):
    inst = written(tmp_path, '<region> sample=a.wav\n#include "loop.sfz"\n', "loop.sfz")
    assert names(inst.regions) == ["a.wav"]


def test_a_byte_order_mark_does_not_swallow_the_first_line(tmp_path):
    for encoding in ("utf-8-sig", "utf-16"):
        path = tmp_path / f"{encoding}.sfz"
        path.write_text("#define $KEY 62\n<region> sample=a.wav key=$KEY\n", encoding)
        assert sfz.parse(path).regions[0].lokey == 62


def test_a_macro_ends_where_its_name_does(tmp_path):
    inst = written(
        tmp_path,
        "#define $NOTE c4\n#define $NOTE_LONG d4\n"
        "<region> sample=$NOTE_01.wav\n<region> sample=$NOTE_LONG.wav\n",
    )
    assert names(inst.regions) == ["c4_01.wav", "d4.wav"]


def test_opcode_names_are_read_whatever_their_case_or_vintage(tmp_path):
    inst = written(
        tmp_path,
        "<region> SAMPLE=a.wav LoKey=60 HIKEY=62 loopmode=one_shot "
        "loopstart=10 loopend=20 offby=3 pitch=7\n",
    )
    region = inst.regions[0]
    assert (region.lokey, region.hikey) == (60, 62)
    assert region.loop_mode == sfz.ONE_SHOT
    assert region.loop_points == (10, 20)
    assert (region.off_by, region.tune) == (3, 7.0)


def test_note_and_octave_offsets_move_every_key(tmp_path):
    inst = written(
        tmp_path,
        "<control> note_offset=2 octave_offset=-1\n"
        "<region> sample=a.wav lokey=60 hikey=c5 pitch_keycenter=66\n"
        "<region> sample=b.wav key=72 pitch_keycenter=sample\n",
    )
    a, b = inst.regions
    assert (a.lokey, a.hikey, a.pitch_keycenter) == (50, 62, 56)
    assert (b.lokey, b.hikey, b.pitch_keycenter) == (62, 62, 62)


# -- listing a library --------------------------------------------------------


def test_the_pieces_of_an_instrument_are_not_listed_as_instruments(tmp_path):
    (tmp_path / "Kit" / "maps" / "kick").mkdir(parents=True)
    kit = tmp_path / "Kit" / "kit.sfz"
    kit.write_text('#include "maps/kick_map.sfz"\n')
    (tmp_path / "Kit" / "maps" / "kick_map.sfz").write_text(
        '#include "maps\\KICK\\close.sfz"\n'
    )
    (tmp_path / "Kit" / "maps" / "kick" / "close.sfz").write_text("<region>\n")
    shouting = tmp_path / "LOUD.SFZ"
    shouting.write_text("<region> sample=a.wav\n")
    assert sfz.find_instruments(tmp_path) == [shouting, kit]


def test_two_instruments_that_include_each_other_are_not_both_lost(tmp_path):
    # Nonsense, but the listing must not answer it by showing nothing.
    (tmp_path / "a.sfz").write_text('#include "a.sfz"\n<region> sample=a.wav\n')
    assert sfz.find_instruments(tmp_path) == [tmp_path / "a.sfz"]


# -- taking turns -------------------------------------------------------------


def turns(tmp_path, body):
    for name in ("one", "two", "three", "other"):
        steady(tmp_path / f"{name}.wav", 0.05)
    return player(written(tmp_path, body))


def test_round_robin_takes_the_recordings_in_order(tmp_path):
    sampler = turns(
        tmp_path,
        "<group> key=60 seq_length=3\n"
        "<region> sample=one.wav seq_position=1\n"
        "<region> sample=two.wav seq_position=2\n"
        "<region> sample=three.wav seq_position=3\n"
        "<region> sample=other.wav key=62\n",
    )
    played = [pressed(sampler, 60) for _ in range(4)]
    assert played == [["one.wav"], ["two.wav"], ["three.wav"], ["one.wav"]]
    # Another key in between does not use up anybody's turn.
    assert pressed(sampler, 62) == ["other.wav"]
    assert pressed(sampler, 60) == ["two.wav"]


def test_random_takes_sound_one_at_a_time(tmp_path):
    sampler = turns(
        tmp_path,
        "<group> key=60\n"
        "<region> sample=one.wav lorand=0 hirand=0.5\n"
        "<region> sample=two.wav lorand=0.5 hirand=1\n",
    )
    for draw, expected in ((0.0, "one.wav"), (0.49, "one.wav"), (0.5, "two.wav")):
        sampler._draw = lambda value=draw: value
        assert pressed(sampler, 60) == [expected]
    sampler._draw = sound.random.random
    assert all(len(pressed(sampler, 60)) == 1 for _ in range(50))


def test_a_keyswitch_chooses_the_articulation_and_makes_no_sound(tmp_path):
    sampler = turns(
        tmp_path,
        "<global> sw_lokey=24 sw_hikey=25 sw_default=25\n"
        "<region> sample=one.wav key=60 sw_last=24\n"
        "<region> sample=two.wav key=60 sw_last=25\n"
        "<region> sample=other.wav key=60\n",
    )
    assert sampler.instrument.switch_keys == {24, 25}
    assert pressed(sampler, 60) == ["two.wav", "other.wav"]
    assert sampler.note_on(24, 100) == 0
    assert pressed(sampler, 60) == ["one.wav", "other.wav"]


def test_with_no_default_the_lowest_keyswitch_is_on(tmp_path):
    # Otherwise the instrument is silent until a key is pressed that an
    # 88-key keyboard may not even have.
    sampler = turns(
        tmp_path,
        "<region> sample=two.wav key=60 sw_last=11\n"
        "<region> sample=one.wav key=60 sw_last=c0\n",
    )
    assert pressed(sampler, 60) == ["two.wav"]


# -- pitch and level ----------------------------------------------------------


def started(tmp_path, body, note=60, velocity=127):
    """Press one key on an instrument of steady samples; return its voices."""
    for name in ("a", "b"):
        steady(tmp_path / f"{name}.wav")
    sampler = player(written(tmp_path, body))
    sampler.note_on(note, velocity)
    sampler._apply_events()
    return sampler, sampler._voices


def test_a_drum_spread_over_several_keys_is_one_pitch_on_all_of_them(tmp_path):
    body = "<region> sample=a.wav lokey=36 hikey=48 pitch_keycenter=36 {}\n"
    _, tracked = started(tmp_path, body.format(""), note=48)
    _, drum = started(tmp_path, body.format("pitch_keytrack=0"), note=48)
    _, moved = started(tmp_path, body.format("pitch_keytrack=0 transpose=12"), note=48)
    assert tracked[0].step == pytest.approx(2.0)
    assert drum[0].step == pytest.approx(1.0)
    assert moved[0].step == pytest.approx(2.0)


def test_level_opcodes_multiply_up(tmp_path):
    def gain(opcodes, note=60, velocity=127):
        _, voices = started(
            tmp_path, f"<region> sample=a.wav {opcodes}\n", note, velocity
        )
        return voices[0].gain if voices else 0.0

    plain = gain("")
    assert gain("amplitude=50") == pytest.approx(plain / 2)
    assert gain("master_volume=-6 global_volume=-6") == pytest.approx(
        plain * sound.db_to_gain(-12)
    )
    assert gain("amp_keytrack=-1 amp_keycenter=48") == pytest.approx(
        plain * sound.db_to_gain(-12)
    )
    # Points of its own replace the curve from velocity to loudness.
    assert gain("amp_velcurve_64=0.9", velocity=64) == pytest.approx(plain * 0.9)
    assert gain("amp_velcurve_64=0.9", velocity=32) == pytest.approx(plain * 0.45, 0.02)
    assert gain("amplitude=0") == 0.0, "nothing is started for a silent region"
    assert gain("end=-1") == 0.0, "the way an instrument switches a region off"


def test_layers_cross_over_instead_of_piling_up(tmp_path):
    body = (
        "<region> sample=a.wav xfout_lovel=40 xfout_hivel=80\n"
        "<region> sample=b.wav xfin_lovel=40 xfin_hivel=80\n"
    )
    sampler, soft = started(tmp_path, body, velocity=20)
    assert len(soft) == 1, "below the crossing only the soft layer sounds"
    _, both = started(tmp_path, body, velocity=60)
    quiet, loud = (voice.gain for voice in both)
    track = sound._velocity_gain(sampler.instrument.regions[0], 60)
    # Equal power half-way: the two together are as loud as either alone.
    assert (quiet / track) ** 2 + (loud / track) ** 2 == pytest.approx(1.0)
    assert quiet == pytest.approx(loud)

    wheel = "<region> sample=a.wav xfin_locc1=0 xfin_hicc1=127 xf_cccurve=gain\n"
    sampler = player(written(tmp_path, wheel))
    assert sampler.note_on(60, 127) == 0, "faded right out with the wheel down"
    sampler.control_change(1, 127)
    assert sampler.note_on(60, 127) == 1


def test_pan_moves_a_voice_and_leaves_the_centre_alone(tmp_path):
    sampler, _ = started(tmp_path, "<region> sample=a.wav\n")
    centre = render(sampler, 0.1)[-1]
    sampler, _ = started(tmp_path, "<region> sample=a.wav pan=-100\n")
    left = render(sampler, 0.1)[-1]
    assert centre[0] == pytest.approx(centre[1]) == pytest.approx(0.5, rel=1e-3)
    assert left[1] == pytest.approx(0.0, abs=1e-6)
    assert left[0] == pytest.approx(centre[0] * np.sqrt(2), rel=1e-3)


# -- drums: one-shots and choking ---------------------------------------------


def test_a_one_shot_plays_out_whatever_its_key_does(tmp_path):
    steady(tmp_path / "hit.wav", 0.5, level=0.25)
    sampler = player(written(tmp_path, "<region> sample=hit.wav loop_mode=one_shot\n"))
    sampler.note_on(60, 127)
    sampler.note_off(60)
    assert level(render(sampler, 0.3)[-BLOCK:]) == pytest.approx(0.25, rel=1e-3)
    # Struck again, the first hit is not cut short to make room.
    sampler.note_on(60, 127)
    assert level(render(sampler, 0.1)[-BLOCK:]) == pytest.approx(0.5, rel=1e-3)
    assert sampler.active_voices == 2
    render(sampler, 0.6)
    assert sampler.active_voices == 0, "and it ends when the sample does"


def test_letting_go_of_everything_stops_a_one_shot_too(tmp_path):
    steady(tmp_path / "hit.wav", 5.0)
    sampler = player(written(tmp_path, "<region> sample=hit.wav loop_mode=one_shot\n"))
    sampler.note_on(60, 127)
    sampler.all_notes_off()
    render(sampler, 0.2)
    assert sampler.active_voices == 0


HI_HAT = (
    "<group> loop_mode=one_shot\n"
    "<region> sample=open.wav key=46 group=1 off_by=2 {off}\n"
    "<region> sample=open.wav key=46 group=1 off_by=2 {off}\n"
    "<region> sample=closed.wav key=42 group=2\n"
    "<region> sample=ride.wav key=51\n"
)


def hi_hat(tmp_path, off=""):
    for name in ("open", "closed", "ride"):
        steady(tmp_path / f"{name}.wav", 5.0, level=0.25)
    return player(written(tmp_path, HI_HAT.format(off=off)))


def test_the_closed_hat_cuts_the_open_one_off(tmp_path):
    sampler = hi_hat(tmp_path)
    sampler.note_on(46, 127)
    render(sampler, 0.05)
    assert sampler.active_voices == 2, "the two layers of one hit spare each other"
    sampler.note_on(51, 127)
    render(sampler, 0.05)
    assert sampler.active_voices == 3, "and a group that cuts nothing cuts nothing"

    sampler.note_on(42, 127)
    render(sampler, 0.05)
    assert sampler.active_voices == 2, "the open hat is gone in milliseconds"
    assert level(render(sampler, 0.05)) == pytest.approx(0.5, rel=1e-3)


@pytest.mark.parametrize(
    "off", ["off_mode=time off_time=0.5", "off_mode=normal ampeg_release=0.5"]
)
def test_how_fast_a_cut_is_can_be_set(tmp_path, off):
    sampler = hi_hat(tmp_path, off)
    sampler.note_on(46, 127)
    render(sampler, 0.05)
    sampler.note_on(42, 127)
    render(sampler, 0.1)
    assert sampler.active_voices == 3, "half a second, not six milliseconds"
    render(sampler, 0.6)
    assert sampler.active_voices == 1


# -- sustaining instruments: loops and the envelope ---------------------------


def off_the_sine(audio, per_frame=1.0, amplitude=0.5):
    """How far a looped `tone` strays from the sine it should stay, at worst."""
    ideal = amplitude * np.sin(2 * np.pi * np.arange(len(audio)) * per_frame / PERIOD)
    return float(np.abs(audio - ideal)[SR // 10 :].max())  # past the attack


@pytest.mark.parametrize(
    ("note", "per_frame"), [(60, 1.0), (72, 2.0), (67, 2 ** (7 / 12)), (48, 0.5)]
)
def test_a_loop_goes_round_without_a_seam(tmp_path, note, per_frame):
    # A sine, looped over five whole cycles of it, with silence straight
    # after the loop: if the join is right the output is the same sine for
    # as long as the key is held, at any pitch, and none of the silence.
    tone(tmp_path / "organ.wav", silent_from=725)
    sampler = player(
        written(
            tmp_path,
            "<region> sample=organ.wav pitch_keycenter=60 "
            "loop_mode=loop_continuous loop_start=225 loop_end=724\n",
        )
    )
    audio = held(sampler, note, 2.0)
    assert off_the_sine(audio, per_frame) < 0.005
    render(sampler, 0.1)
    assert sampler.active_voices == 1, "still sounding long after the sample ended"


def test_a_looping_note_dies_away_when_released(tmp_path):
    tone(tmp_path / "organ.wav")
    body = "<region> sample=organ.wav loop_start=200 loop_end=699 ampeg_release=0.2\n"
    sampler = player(written(tmp_path, body))
    assert sampler.instrument.regions[0].loop_mode is None, "points alone mean loop"
    sampler.note_on(60, 127)
    render(sampler, 1.0)
    sampler.note_off(60)
    assert level(render(sampler, 0.1)) > 0.05, "the loop carries on under the release"
    render(sampler, 0.2)
    assert sampler.active_voices == 0


def test_loop_sustain_plays_on_to_the_end_once_the_key_is_up(tmp_path):
    tone(tmp_path / "bell.wav", frames=20000)
    sampler = player(
        written(
            tmp_path,
            "<region> sample=bell.wav loop_mode=loop_sustain "
            "loop_start=200 loop_end=699 ampeg_release=30\n",
        )
    )
    sampler.note_on(60, 127)
    render(sampler, 1.0)
    assert sampler.active_voices == 1
    sampler.note_off(60)
    render(sampler, 0.3)
    assert sampler.active_voices == 1, "out of the loop, through the rest"
    render(sampler, 0.3)
    assert sampler.active_voices == 0, "and over when the sample is"


def test_no_loop_and_one_shot_ignore_loop_points(tmp_path):
    tone(tmp_path / "pluck.wav")
    for mode in ("no_loop", "one_shot"):
        body = f"<region> sample=pluck.wav loop_mode={mode} loop_start=0 loop_end=99\n"
        sampler = player(written(tmp_path, body))
        sampler.note_on(60, 127)
        render(sampler, 0.2)
        assert sampler.active_voices == 0


def test_told_to_loop_with_no_points_the_whole_sample_goes_round(tmp_path):
    tone(tmp_path / "pad.wav")
    sampler = player(
        written(tmp_path, "<region> sample=pad.wav loop_mode=loop_continuous\n")
    )
    assert off_the_sine(held(sampler, 60, 1.0)) < 0.005


def test_a_loop_that_makes_no_sense_is_no_loop(tmp_path):
    tone(tmp_path / "pad.wav")
    for points in ("loop_start=500 loop_end=500", "loop_start=900 loop_end=100"):
        sampler = player(written(tmp_path, f"<region> sample=pad.wav {points}\n"))
        sampler.note_on(60, 127)
        render(sampler, 0.2)
        assert sampler.active_voices == 0


def mark_loop(path, start, end):
    """Add a `smpl` chunk to a WAV file: the loop, kept in the file itself."""
    body = struct.pack("<9I", 0, 0, 0, 60, 0, 0, 0, 1, 0)
    body += struct.pack("<6I", 0, 0, start, end, 0, 0)
    data = path.read_bytes() + b"smpl" + struct.pack("<I", len(body)) + body
    path.write_bytes(data[:4] + struct.pack("<I", len(data) - 8) + data[8:])


def test_a_loop_marked_in_the_file_is_used_when_the_sfz_names_none(tmp_path):
    mark_loop(tone(tmp_path / "organ.wav"), 200, 699)
    tone(tmp_path / "plain.wav")
    sampler = player(
        written(
            tmp_path,
            "<region> sample=organ.wav key=60\n"
            "<region> sample=plain.wav key=62\n"
            "<region> sample=organ.wav key=64 loop_mode=no_loop\n",
        )
    )
    assert sampler.library.loop_points(tmp_path / "organ.wav") is None, "not loaded"
    for note in (62, 64):
        sampler.note_on(note, 127)
    assert off_the_sine(held(sampler, 60, 1.0)) < 0.005
    assert sampler.library.loop_points(tmp_path / "organ.wav") == (200, 699)
    render(sampler, 0.1)
    assert sampler.active_voices == 1, "only the one left to loop is still going"


@pytest.mark.parametrize("junk", [b"", b"RIFF", b"RIFF\x00\x00\x00\x00WAVEsmpl\xff"])
def test_a_file_that_is_not_a_whole_wav_has_no_loop(tmp_path, junk):
    path = tmp_path / "junk.wav"
    path.write_bytes(junk)
    assert sound._wav_loop(path) is None
    assert sound._wav_loop(tmp_path / "missing.wav") is None


def test_a_note_holds_then_decays_to_its_sustain_level(tmp_path):
    steady(tmp_path / "pad.wav", 3.0)
    body = (
        "<region> sample=pad.wav ampeg_hold=0.5 ampeg_decay=1 ampeg_sustain=25 "
        "ampeg_release=0.1\n"
    )
    sampler = player(written(tmp_path, body))
    sampler.note_on(60, 127)
    audio = np.abs(render(sampler, 2.5)[:, 0])
    assert audio[int(0.45 * SR)] == pytest.approx(0.5, rel=1e-3), "held at full"
    assert 0.125 < audio[int(0.7 * SR)] < 0.5, "falling"
    assert audio[int(1.6 * SR)] == pytest.approx(0.125, rel=1e-3), "at a quarter"
    assert audio[-1] == pytest.approx(0.125, rel=1e-3), "and staying there"
    assert np.diff(audio[SR // 10 :]).max() <= 1e-6, "never rising, never a step up"
    assert np.diff(audio[SR // 10 :]).min() > -0.001, "and never a step down"

    sampler.note_off(60)
    tail = np.abs(render(sampler, 0.2)[:, 0])
    assert tail[0] == pytest.approx(0.125, rel=0.05), "released from where it was"
    assert sampler.active_voices == 0


def test_a_note_that_decays_to_nothing_is_over_with_the_key_still_down(tmp_path):
    steady(tmp_path / "pluck.wav", 3.0)
    body = "<region> sample=pluck.wav ampeg_decay=0.5 ampeg_sustain=0\n"
    sampler = player(written(tmp_path, body))
    sampler.note_on(60, 127)
    audio = np.abs(render(sampler, 1.0)[:, 0])
    assert sampler.active_voices == 0
    assert audio[int(0.6 * SR) :].max() == 0.0
    assert np.diff(audio[SR // 10 :]).min() > -0.001, "faded, not cut"


def test_the_envelope_can_follow_the_key_being_played(tmp_path):
    # As the bundled piano does: `_oncc133` is the key, so that the top of
    # the keyboard dies away sooner than the bottom.
    steady(tmp_path / "string.wav")
    body = "<region> sample=string.wav ampeg_decay=10 ampeg_decay_oncc133=-8\n"
    sampler = player(written(tmp_path, body + "ampeg_sustain=0\n"))
    for note in (0, 127):
        sampler.note_on(note, 100)
    sampler._apply_events()
    low, high = sampler._voices
    assert low.decay_frames == 10 * SR
    assert high.decay_frames == pytest.approx(2 * SR, abs=1)


# -- values that make no sense -------------------------------------------------


@pytest.mark.parametrize("value", ["inf", "-inf", "nan", "1e999", "", "loud"])
def test_a_number_that_is_not_one_costs_an_opcode_not_a_key_press(tmp_path, value):
    # float() takes "inf" and "nan" gladly, and they then turn up as an
    # error wherever a time is counted out in frames.
    steady(tmp_path / "a.wav", 0.1)
    opcodes = [
        "volume",
        "tune",
        "offset",
        "end",
        "ampeg_attack",
        "ampeg_hold",
        "ampeg_decay",
        "ampeg_sustain",
        "ampeg_release",
        "ampeg_release_oncc64",
        "ampeg_release_shape",
        "amp_veltrack",
        "amp_velcurve_64",
        "pan",
        "amplitude",
        "pitch_keytrack",
        "seq_length",
        "lorand",
        "loop_end",
        "off_by",
        "xfin_lovel",
        "xfout_hicc1",
        "hicc1",
    ]
    body = f"<control> set_cc1={value} set_hdcc2={value} note_offset={value}\n"
    body += f"<global> sustain_cc={value}\n<curve> curve_index={value} v000={value}\n"
    body += "".join(f"<region> sample=a.wav {opcode}={value}\n" for opcode in opcodes)
    sampler = player(written(tmp_path, body))
    assert sampler.instrument.release_control() is None
    for note in (0, 60, 127):
        sampler.note_on(note, 100)
        sampler.control_change(64, 127)
        assert np.isfinite(render(sampler, 0.05)).all()
        sampler.note_off(note)
    sampler.all_notes_off()
