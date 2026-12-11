"""The release envelope: shape, continuity, retiming and block independence."""

import math

import numpy as np
import pytest

from pianoplayer import sound

SR = 44100
RELEASE = 0.69


def render(voice, blocks, block=512):
    """Render a voice whose sample data is all ones, so output == envelope."""
    out = []
    for _ in range(blocks):
        buffer = np.zeros((block, 2), dtype=np.float32)
        voice.render_into(buffer)
        out.append(buffer[:, 0].copy())
    return np.concatenate(out)


def make(shape=-6.0, release=RELEASE, seconds=40):
    data = np.ones((int(SR * seconds), 2), dtype=np.float32)
    return sound.Voice(
        data,
        step=1.0,
        gain=1.0,
        note=60,
        attack_frames=32,
        release_frames=int(release * SR),
        release_shape=shape,
    )


def released(**kwargs):
    voice = make(**kwargs)
    render(voice, 20)
    voice.release()
    return voice


def test_release_is_exponential_not_linear():
    voice = released()
    envelope = render(voice, 80)
    expected = (math.exp(-3) - math.exp(-6)) / (1 - math.exp(-6))
    assert abs(envelope[int(RELEASE * SR) // 2] - expected) < 0.01


def test_release_reaches_exact_zero_and_finishes():
    voice = released()
    envelope = render(voice, 80)
    assert envelope[int(RELEASE * SR) + 10] == 0.0
    assert voice.finished


def test_release_is_monotone():
    voice = released()
    envelope = render(voice, 80)[: int(RELEASE * SR)]
    assert np.all(np.diff(envelope) <= 1e-7)


def test_release_mid_attack_is_continuous():
    voice = make()
    render(voice, 1, block=8)
    before = voice.envelope
    assert 0.0 < before < 1.0
    voice.release()
    assert abs(render(voice, 1, block=8)[0] - before) < 1e-6


def test_envelope_is_block_size_independent():
    reference = None
    for block in (64, 128, 512, 1024):
        voice = make()
        render(voice, max(1, 4096 // block), block=block)
        voice.release()
        envelope = render(voice, int(1.2 * SR / block) + 1, block=block)
        if reference is None:
            reference = envelope
        else:
            shared = min(len(reference), len(envelope))
            assert np.abs(reference[:shared] - envelope[:shared]).max() < 1e-6


def test_retiming_mid_release_does_not_click_and_still_ends():
    voice = released(release=15.0)
    before = render(voice, 40)
    voice.retime_release(int(RELEASE * SR))
    after = render(voice, 120)
    assert abs(after[0] - before[-1]) < 1e-3
    render(voice, 120)
    assert voice.finished


def test_release_is_idempotent():
    """note_polyphony releases a note, then the key-up releases it again."""
    voice = released(release=0.2)
    render(voice, 4)
    level = voice.envelope
    voice.release()
    assert render(voice, 2)[0] <= level + 1e-6


def test_shape_zero_falls_back_to_linear():
    voice = released(shape=0.0)
    envelope = render(voice, 80)
    assert abs(envelope[int(RELEASE * SR) // 2] - 0.5) < 0.02


def test_a_short_attack_is_not_stretched_to_the_block():
    """A 22-frame attack must be over after 22 frames, not after 512."""
    voice = make()  # attack_frames=32
    envelope = render(voice, 1)
    assert envelope[31] == pytest.approx(1.0)
    assert envelope[40] == 1.0, "flat at full after the attack, not still rising"
    assert envelope[511] == 1.0
    assert 0.4 < envelope[15] < 0.6, "and half way up half way through"


def test_a_long_attack_ramps_across_blocks_without_a_seam():
    voice = make()
    voice.attack_frames = 2048
    envelope = render(voice, 5)
    ramp = envelope[:2048]
    assert np.all(np.diff(ramp) > 0), "monotone across block boundaries"
    assert np.allclose(np.diff(ramp), 1 / 2048, atol=1e-6), "at one steady slope"
    assert np.all(envelope[2048:] == 1.0)
