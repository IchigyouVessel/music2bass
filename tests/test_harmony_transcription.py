from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from music2bass.config import Settings
from music2bass.errors import AppError
from music2bass.harmony import HarmonyAnalyzer, HarmonyConfig
from music2bass.transcription import _monophonize, transcribe_bass_stem

SR = 44100


def _triad_progression(frames: int = 44100 * 11) -> np.ndarray:
    """Clean 100 BPM C–Am–F–G half-bar/normal-bar chord synth for a fast analyzer test."""
    t = np.arange(frames) / SR
    y = np.zeros(frames, dtype=np.float64)
    beat = 0.6
    bar = 2.4
    voicings = [(48, 52, 55), (45, 48, 52), (41, 45, 48), (43, 47, 50)]
    click = np.exp(-((t % beat) / 0.012)) * (np.sin(2 * np.pi * 80 * t) * 0.35 + 0.15)
    for bar_index, voicing in enumerate(voicings):
        a = 0.25 + bar_index * bar
        b = min(len(y) / SR, a + bar)
        seg = (t >= a) & (t < b)
        for pitch in voicing:
            f = 440.0 * 2 ** ((pitch - 69) / 12)
            y[seg] += 0.18 * np.sin(2 * np.pi * f * t[seg])
        # A simple chord tone pluck each beat reinforces the chord and the beat grid.
        for beat_index in range(4):
            start = a + beat_index * beat
            s = int(start * SR)
            n = min(len(y) - s, int(0.45 * SR))
            if n <= 0:
                continue
            tt = np.arange(n) / SR
            env = np.exp(-tt / 0.12) * np.minimum(1.0, tt / 0.004)
            for j, pitch in enumerate(voicing):
                f = 440.0 * 2 ** ((pitch - 69) / 12)
                y[s:s + n] += 0.11 * env * np.sin(2 * np.pi * f * tt + j * 0.4)
    y += 0.25 * click
    y = y / max(1e-9, float(np.max(np.abs(y)))) * 0.8
    return y.astype(np.float32)


def test_harmony_analyzer_recovers_constant_bpm_key_and_triad_segments():
    y = _triad_progression()
    cfg = HarmonyConfig(sample_rate=SR, harmony_confidence_threshold=0.45, key_confidence_threshold=0.45)
    result = HarmonyAnalyzer(cfg).analyze(y, sample_rate=SR, duration_sec=len(y) / SR)
    assert result["time_signature"] == "4/4"
    assert abs(result["bpm"] - 100) <= 1
    assert result["key"]["tonic"] == "C" and result["key"]["mode"] == "major"
    assert result["key_estimate"] == "C major"
    assert result["conservative_mode"] is False
    assert result["harmony_confidence"] >= 0.45
    assert result["key_confidence"] >= 0.45
    for chord in result["chords"]:
        assert chord["quality"] in ("major", "minor")
        assert chord["end_sec"] > chord["start_sec"]
        assert 0 <= chord["root_pc"] <= 11
        assert 0 <= chord["confidence"] <= 1
    symbols = [c["symbol"] for c in result["chords"] if c["end_sec"] - c["start_sec"] >= 0.6]
    # Ignore a possible short anacrusis/tail slot; all full chord windows should match C–Am–F–G.
    assert symbols[:4] == ["C", "Am", "F", "G"], [(c["symbol"], c["start_sec"], c["end_sec"]) for c in result["chords"]]
    assert result["beat_times_sec"] and result["downbeat_times_sec"]
    assert len(result["beat_times_sec"]) >= 10
    assert result["downbeat_times_sec"][0] == pytest.approx(0.0, abs=0.65)
    assert any(w["code"] == "CONSTANT_TEMPO_TIME_ASSUMED" for w in result["warnings"])
    assert any("单一恒定" in a for a in result["assumptions"])
    assert result["bpm_source"]
    # The analyzer is a pure function of y for a fixed config.
    again = HarmonyAnalyzer(cfg).analyze(y, sample_rate=SR, duration_sec=len(y) / SR)
    assert again["bpm"] == result["bpm"]
    assert again["chords"] == result["chords"]
    assert again["beat_times_sec"] == result["beat_times_sec"]


def test_harmony_analyzer_rejects_silence_and_unidentifiable_noise():
    analyzer = HarmonyAnalyzer(HarmonyConfig(sample_rate=SR))
    with pytest.raises(AppError) as silent:
        analyzer.analyze(np.zeros(SR * 4, dtype=np.float32), sample_rate=SR, duration_sec=4.0)
    assert silent.value.code == "HARMONY_UNRELIABLE"
    rng = np.random.default_rng(12345)
    noise = rng.standard_normal(SR * 6).astype(np.float32) * 0.2
    with pytest.raises(AppError) as noise_error:
        analyzer.analyze(noise, sample_rate=SR, duration_sec=6.0)
    assert noise_error.value.code == "HARMONY_UNRELIABLE"
    assert "无法可靠" in noise_error.value.message


def test_harmony_low_confidence_on_harmonically_ambiguous_noise_is_explicit_failure():
    # Low-level broadband noise with sparse clicks can produce beat candidates but no key/chords.
    rng = np.random.default_rng(7)
    y = rng.standard_normal(SR * 9).astype(np.float32) * 0.02
    events = np.zeros_like(y)
    for i in range(15):
        pos = int(i * 0.6 * SR)
        n = min(len(y) - pos, int(0.04 * SR))
        events[pos:pos + n] = np.exp(-np.arange(n) / (SR * 0.01)) * 0.8
    noise = y + events
    analyzer = HarmonyAnalyzer(HarmonyConfig(sample_rate=SR))
    with pytest.raises(AppError) as unreliable:
        analyzer.analyze(noise, sample_rate=SR, duration_sec=len(y) / SR)
    assert unreliable.value.code == "HARMONY_UNRELIABLE"


def test_harmony_uses_non_bass_harmonic_chroma_with_original_beat_tracking():
    clean = _triad_progression()
    t = np.arange(len(clean), dtype=np.float64) / SR
    # A loud, harmonically misleading old bass is present in the complete original mix.
    misleading_old_bass = 0.22 * np.sin(2 * np.pi * 92.5 * t).astype(np.float32)  # F#2
    original_mix = clean + misleading_old_bass
    cfg = HarmonyConfig(sample_rate=SR, harmony_confidence_threshold=0.3, key_confidence_threshold=0.3)
    analyzer = HarmonyAnalyzer(cfg)
    result = analyzer.analyze(
        original_mix, sample_rate=SR, duration_sec=len(clean) / SR,
        chord_audio=clean, chord_sample_rate=SR,
    )
    assert result["analysis"]["chroma_source"] == "non_bass_harmonic_stems"
    assert result["analysis"]["chroma_source_fallback"] is None
    assert result["key"]["tonic"] == "C" and result["key"]["mode"] == "major"
    symbols = [c["symbol"] for c in result["chords"] if c["end_sec"] - c["start_sec"] >= 0.6]
    assert symbols[:4] == ["C", "Am", "F", "G"], result["chords"]
    assert any("非贝斯" in a for a in result["assumptions"])

    fallback = analyzer.analyze(
        clean, sample_rate=SR, duration_sec=len(clean) / SR,
        chord_audio=np.zeros(len(clean), dtype=np.float32), chord_sample_rate=SR,
    )
    assert fallback["analysis"]["chroma_source"] == "original_mix_fallback"


def test_monophonize_prefers_bass_register_records_discarded_polyphony_and_resolves_overlaps():
    events = [
        {"start_sec": 0.0, "end_sec": 0.6, "midi": 64, "velocity": 100, "confidence": 0.99, "source": "t"},
        {"start_sec": 0.0, "end_sec": 0.45, "midi": 36, "velocity": 90, "confidence": 0.7, "source": "t"},
        {"start_sec": 0.012, "end_sec": 0.5, "midi": 48, "velocity": 90, "confidence": 0.8, "source": "t"},
        {"start_sec": 0.30, "end_sec": 0.9, "midi": 33, "velocity": 88, "confidence": 0.8, "source": "t"},
        {"start_sec": 0.60, "end_sec": 0.9, "midi": 38, "velocity": 88, "confidence": 0.85, "source": "t"},
    ]
    resolved, stats, warnings = _monophonize(events, min_duration_sec=0.06)
    assert stats["polyphonic_clusters"] == 1
    assert stats["removed_polyphonic"] == 2
    assert stats["overlap_trimmed"] >= 1
    # Cluster 0 chooses the low-register E2 (MIDI 36) even though the high note had higher confidence.
    assert resolved[0]["midi"] == 36
    assert all(n["end_sec"] > n["start_sec"] for n in resolved)
    for a, b in zip(resolved, resolved[1:]):
        # Any overlap is kept within the 20 ms tolerance and no two notes share an onset cluster.
        assert b["start_sec"] >= a["end_sec"] - 0.021
    codes = [w["code"] for w in warnings]
    assert "POLYPHONIC_NOTES_REMOVED" in codes
    assert "OVERLAPPING_NOTES_RESOLVED" in codes
    removed = next(w for w in warnings if w["code"] == "POLYPHONIC_NOTES_REMOVED")["details"]["discarded"]
    assert {item["midi"] for item in removed} == {64, 48}
    assert len(resolved) + sum(w["details"].get("count", 0) for w in warnings if w["code"] == "POLYPHONIC_NOTES_REMOVED") + sum(
        len(w["details"].get("removed", [])) for w in warnings if w["code"] == "OVERLAPPING_NOTES_RESOLVED"
    ) == len(events)


def test_transcription_missing_model_has_explicit_dependency_error(tmp_path):
    settings = Settings.from_env(data_dir=tmp_path / "data", model_dir=tmp_path / "models")
    wav_path = tmp_path / "bass.wav"
    wav_path.write_bytes(b"not even used")
    with pytest.raises(AppError) as missing:
        transcribe_bass_stem(settings, wav_path, duration_sec=2.0)
    assert missing.value.code == "TRANSCRIPTION_MODEL_MISSING"
    assert "setup.ps1" in missing.value.message
