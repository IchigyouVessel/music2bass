from __future__ import annotations

import math

import numpy as np
import pytest

from music2bass.audio import peak, read_audio, rms, wav_info, write_wav_pcm16
from music2bass.errors import AppError
from music2bass.synth import SynthConfig, mix_accompaniment_and_bass, render_bassline

SR = 44100


def _events():
    return [
        {"start_sec": 0.05, "end_sec": 0.85, "midi": 33, "velocity": 104, "confidence": 1.0},
        {"start_sec": 0.92, "end_sec": 1.65, "midi": 36, "velocity": 96, "confidence": 1.0},
        {"start_sec": 1.72, "end_sec": 2.55, "midi": 40, "velocity": 100, "confidence": 1.0},
    ]


def _stereo(signal: np.ndarray) -> np.ndarray:
    return np.repeat(np.asarray(signal, dtype=np.float32)[:, None], 2, axis=1)


def _dominant_frequency(audio: np.ndarray, sr: int, start_sec: float, duration_sec: float) -> float:
    mono = audio.mean(axis=1)
    start = int(start_sec * sr)
    end = min(len(mono), start + int(duration_sec * sr))
    segment = mono[start:end].astype(np.float64)
    segment = (segment - np.mean(segment)) * np.hanning(len(segment))
    spectrum = np.abs(np.fft.rfft(segment, n=131072))
    freqs = np.fft.rfftfreq(131072, 1.0 / sr)
    band = (freqs >= 35) & (freqs <= 700)
    return float(freqs[band][int(np.argmax(spectrum[band]))])


def test_synth_is_deterministic_pcm_playable_non_silent_and_has_events_at_correct_pitch(tmp_path):
    events = _events()
    first, meta_one = render_bassline(events, 2.8, SynthConfig(sample_rate=SR))
    second, meta_two = render_bassline(events, 2.8, SynthConfig(sample_rate=SR))
    assert first.shape == (int(round(2.8 * SR)), 2)
    assert first.dtype == np.float32
    assert np.array_equal(first, second)
    assert meta_one == meta_two
    assert peak(first) == pytest.approx(0.65, abs=1e-6)
    assert rms(first) > 0.02
    assert np.all(np.isfinite(first))
    assert meta_one["events_rendered"] == 3
    out = tmp_path / "generated_bass.wav"
    write_wav_pcm16(out, first, sr=SR)
    info = wav_info(out)
    assert info["subtype"] == "PCM_16" and info["samplerate"] == SR and info["channels"] == 2
    assert info["frames"] == int(round(2.8 * SR))
    sr, read_back = read_audio(out)
    assert sr == SR and read_back.shape == first.shape
    assert peak(read_back) < 0.66 and rms(read_back) > 0.02
    for note in events:
        expected_hz = 440.0 * 2 ** ((note["midi"] - 69) / 12)
        detected = _dominant_frequency(read_back, SR, note["start_sec"] + 0.06, 0.38)
        assert abs(detected - expected_hz) / expected_hz < 0.035, (note, detected, expected_hz)
    # Encoding the same rendered array again is byte-for-byte deterministic.
    out2 = tmp_path / "generated_bass_2.wav"
    write_wav_pcm16(out2, second, sr=SR)
    assert out.read_bytes() == out2.read_bytes()


def test_synth_rejects_empty_or_invalid_events():
    with pytest.raises(AppError) as empty:
        render_bassline([], 2.0)
    assert empty.value.code == "NO_GENERATED_NOTES"
    with pytest.raises(AppError) as outside:
        render_bassline([{"start_sec": 5.0, "end_sec": 6.0, "midi": 40, "velocity": 90}], 2.0)
    assert outside.value.code == "SYNTHESIS_FAILED"


def _mix_fixture(scale: float = 1.0):
    frames = 3 * SR
    t = np.arange(frames) / SR
    vocals = _stereo(0.045 * scale * np.sin(2 * np.pi * 330 * t))
    guitar = _stereo(0.04 * scale * np.sin(2 * np.pi * 440 * t + 0.3))
    piano = _stereo(0.035 * scale * np.sin(2 * np.pi * 523.25 * t + 0.8))
    other = _stereo(0.03 * scale * np.sin(2 * np.pi * 659.25 * t + 1.1))
    drums = _stereo(0.05 * scale * np.sin(2 * np.pi * 164.8 * t) * np.exp(-((t % 0.3) / 0.035)))
    old_bass = _stereo(0.08 * scale * np.sin(2 * np.pi * 73.42 * t + 0.7))  # 73.42Hz, not a new bass pitch
    non_bass = {"vocals": vocals, "guitar": guitar, "piano": piano, "other": other, "drums": drums}
    events = _events()
    generated, _ = render_bassline(events, 3.0, SynthConfig(sample_rate=SR))
    return non_bass, old_bass, generated, events


def test_mix_uses_all_non_bass_stems_unity_relative_gain_excludes_old_bass_and_is_headroom_safe(tmp_path):
    non_bass, old_bass, generated, events = _mix_fixture()
    result = mix_accompaniment_and_bass(non_bass, generated, events=events, sample_rate=SR)
    acc = result["accompaniment"].astype(np.float64)
    bass = result["generated_bass"].astype(np.float64)
    mix = result["bass_version"].astype(np.float64)
    report = result["report"]
    assert report["non_bass_stems"] == sorted(non_bass)
    assert report["original_bass_included"] is False
    assert report["all_non_bass_stems_present"] is True
    assert report["phase_polarity_inverted"] is False
    assert report["mix_equals_accompaniment_plus_generated_bass_max_error"] < 1e-6
    np.testing.assert_allclose(mix, acc + bass, atol=1e-6, rtol=0)
    assert peak(mix) < 0.94 + 1e-4
    assert peak(mix) < 0.999
    assert rms(mix) > 0.01 and rms(acc) > 0.01 and rms(bass) > 0.01
    # All non-bass stems contribute with the SAME master gain, so raw stem sum * gain == acc.
    raw_sum = sum(a.astype(np.float64) for a in non_bass.values())
    gain = report["overall_mix_gain"]
    np.testing.assert_allclose(acc, raw_sum * gain, atol=2e-6, rtol=0)
    # Original bass (73.42 Hz) is not mixed in: no energy at that frequency in accompaniment/mix,
    # while the song's 330/440/523.25/659.25 Hz components remain present.
    dominant = _dominant_frequency(acc, SR, 0.3, 0.8)
    assert abs(dominant - 330.0) / 330.0 < 0.06
    spectrum = np.abs(np.fft.rfft(acc.mean(axis=1), n=262144))
    hz = np.fft.rfftfreq(262144, 1.0 / SR)
    at_old = float(spectrum[(hz > 71) & (hz < 76)].max())
    mix_spectrum = np.abs(np.fft.rfft(mix.mean(axis=1), n=262144))
    for freq in (330.0, 440.0, 523.25, 659.25):
        band = (hz > freq - 1.5) & (hz < freq + 1.5)
        at_song = float(spectrum[band].max())
        assert at_song > at_old * 5.0, (freq, at_song, at_old)
        # The same song component is still plainly present in the final bass version.
        at_mix = float(mix_spectrum[band].max())
        assert at_mix > at_old * 5.0
    # New bass is present in both generated_bass and the full mix, and its gain stays below the peak cap.
    assert abs(report["bass_to_accompaniment_rms_ratio"] - 0.32) < 0.08
    assert peak(bass) <= 0.72 + 1e-5
    assert _dominant_frequency(bass, SR, 0.11, 0.38) == pytest.approx(55.0, rel=0.045)
    # Verify the exact PCM files satisfy the same addition identity within PCM16 rounding.
    for key in ("accompaniment", "generated_bass", "bass_version"):
        write_wav_pcm16(tmp_path / f"{key}.wav", result[key], sr=SR)
        info = wav_info(tmp_path / f"{key}.wav")
        assert info["subtype"] == "PCM_16" and info["samplerate"] == SR and info["channels"] == 2
        assert info["frames"] == 3 * SR
    _, acc_pcm = read_audio(tmp_path / "accompaniment.wav")
    _, bass_pcm = read_audio(tmp_path / "generated_bass.wav")
    _, mix_pcm = read_audio(tmp_path / "bass_version.wav")
    assert float(np.max(np.abs(mix_pcm - (acc_pcm + bass_pcm)))) < 4.0 / 32768.0 + 1e-7
    assert peak(mix_pcm) < 0.945 and peak(mix_pcm) < 0.999


def test_mix_applies_uniform_master_gain_when_raw_sum_would_clip_and_reports_warning():
    non_bass, _old, generated, events = _mix_fixture(scale=12.0)
    result = mix_accompaniment_and_bass(non_bass, generated, events=events, sample_rate=SR)
    report = result["report"]
    assert report["overall_mix_gain"] < 1.0
    assert peak(result["bass_version"]) < 0.94 + 1e-4
    codes = [w["code"] for w in result["warnings"]]
    assert "MIX_HEADROOM_GAIN" in codes
    # The same gain applies to accompaniment and new bass (relative balance is maintained).
    raw_acc = sum(a.astype(np.float64) for a in non_bass.values())
    np.testing.assert_allclose(result["accompaniment"], raw_acc * report["overall_mix_gain"], atol=3e-6, rtol=0)


def test_mix_requires_non_silent_non_bass_content_and_matching_lengths():
    _non_bass, _old, generated, events = _mix_fixture()
    with pytest.raises(AppError) as no_stems:
        mix_accompaniment_and_bass({}, generated, events=events, sample_rate=SR)
    assert no_stems.value.code == "MIXING_FAILED"
    shorter = {"vocals": np.zeros((100, 2), dtype=np.float32)}
    with pytest.raises(AppError) as mismatch:
        mix_accompaniment_and_bass(shorter, generated, events=events, sample_rate=SR)
    assert mismatch.value.code == "MIXING_FAILED"
    silent = {"vocals": np.zeros_like(generated)}
    with pytest.raises(AppError) as silent_error:
        mix_accompaniment_and_bass(silent, generated, events=events, sample_rate=SR)
    assert silent_error.value.code == "MIXING_FAILED"
