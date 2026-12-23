from __future__ import annotations

from pathlib import Path

import pytest

from music2bass import melody
from music2bass.config import Settings
from music2bass.errors import AppError
from music2bass.melody import (
    DEFAULT_MELODY_CONFIG,
    MelodyConfig,
    _lead_path,
    arrange_melody_as_bass,
    transcribe_melody_sources,
)


def _note(start: float, end: float, midi: int, confidence: float = 0.8, stem: str = "other") -> dict:
    return {
        "start_sec": start,
        "end_sec": end,
        "midi": midi,
        "velocity": 96,
        "confidence": confidence,
        "amplitude": confidence,
        "source": "basic_pitch_onnx",
        "source_stem": stem,
    }


def _harmony(duration: float = 6.0) -> dict:
    chords = [
        {"start_sec": 0.0, "end_sec": 2.0, "root": "C", "root_pc": 0, "quality": "major", "symbol": "C", "confidence": 0.9},
        {"start_sec": 2.0, "end_sec": 4.0, "root": "F", "root_pc": 5, "quality": "major", "symbol": "F", "confidence": 0.88},
        {"start_sec": 4.0, "end_sec": duration, "root": "G", "root_pc": 7, "quality": "major", "symbol": "G", "confidence": 0.86},
    ]
    return {"bpm": 100, "time_signature": "4/4", "chords": chords, "harmony_confidence": 0.88, "low_confidence": False}


def _transcription(notes: list[dict], stem: str = "other") -> dict:
    return {
        "sources": [
            {
                "stem": stem,
                "label": {"other": "其他伴奏", "vocals": "人声"}.get(stem, stem),
                "notes": notes,
                "stats": {"raw_events": len(notes) + 4, "candidates": len(notes)},
                "rms": 0.08,
                "eligible": True,
                "meta": {},
            }
        ],
        "excluded": {},
        "rms": {stem: 0.08},
        "warnings": [],
        "rms_floor": 0.0016,
    }


def test_lead_path_coalesces_sustains_and_prefers_upper_melody_over_chords_and_harmonics():
    notes = []
    # A low C4 chord/arpeggio played every 16th should not beat the lead.
    for index in range(8):
        notes.append(_note(0.55 + index * 0.6, 0.55 + index * 0.6 + 0.29, 60, 0.42))
    # Two sustained, high melody notes, split into Basic Pitch fragments.
    notes += [
        _note(0.60, 1.15, 76, 0.71),
        _note(1.16, 1.45, 76, 0.70),
        _note(1.45, 1.76, 76, 0.69),
        _note(1.81, 2.89, 79, 0.72),
        # A probable octave harmonic above the penalised threshold.
        _note(2.1, 2.65, 84, 0.55),
        _note(4.19, 5.26, 72, 0.70),
    ]
    path = _lead_path(notes, DEFAULT_MELODY_CONFIG)
    path_midis = [int(n["midi"]) for n in path]
    assert path_midis[:2] == [76, 79], path_midis
    assert 72 in path_midis and 84 not in path_midis
    # Where a strong lead exists (C5 from 4.19), nearby quiet accompaniment does not win.
    assert [int(n["midi"]) for n in path if n["start_sec"] >= 4.15] == [72]
    # Coalesced sustain is a single note rather than three re-triggered fragments.
    assert len([m for m in path_midis if m == 76]) == 1
    assert path[0]["end_sec"] == pytest.approx(1.76, abs=1e-6)
    assert [n["start_sec"] for n in path] == sorted(n["start_sec"] for n in path)


def test_arrange_melody_as_bass_preserves_contour_and_reports_mapping_and_chords():
    source_notes = [
        _note(0.0, 0.65, 69, 0.9),
        _note(0.8, 1.75, 76, 0.88),
        _note(1.95, 2.7, 72, 0.83),
        _note(2.9, 3.8, 74, 0.86),
        _note(4.0, 5.2, 76, 0.87),
    ]
    result = arrange_melody_as_bass(
        _transcription(source_notes, stem="vocals"),
        harmony=_harmony(),
        duration_sec=6.0,
    )
    notes = result["notes"]
    assert len(notes) == 5
    assert result["meta"]["source_stem"] == "vocals" and result["meta"]["source_label"] == "人声"
    mapping = result["meta"]["mapping"]
    assert mapping["mode"] == "global_octave_shift" and mapping["per_note_octave_folded"] == 0
    shift = mapping["global_octave_shift_semitones"]
    assert shift == -36
    for source, note in zip(source_notes, notes):
        assert note["midi"] == source["midi"] + shift
        assert note["melody_source_midi"] == source["midi"]
        assert 28 <= note["midi"] <= 55
        assert note["role"] == "melody" and note["source"] == "MelodyBassArranger"
        assert note["melody_octave_shift"] == shift
        assert note["chord_symbol"] in ("C", "F", "G")
    assert [n["midi"] - notes[0]["midi"] for n in notes] == [m["midi"] - source_notes[0]["midi"] for m in source_notes]
    assert [w["code"] for w in result["warnings"]] == ["MELODY_BASS_ARRANGED"]
    assert result["arrangement"]["output_note_count"] == 5
    assert result["melody"]["selected_notes"][0]["midi"] == 69


def test_wide_melody_uses_per_note_octave_folding_and_warns():
    # E3..E6 spans 36 semitones, wider than the 27-semitone bass target register.
    source_notes = [_note(0.0, 0.8, 52, 0.9), _note(1.0, 1.8, 88, 0.9)]
    result = arrange_melody_as_bass(_transcription(source_notes), harmony=_harmony(4.0), duration_sec=4.0)
    mapping = result["meta"]["mapping"]
    assert mapping["mode"] == "per_note_octave_fold"
    assert mapping["global_octave_shift_semitones"] is None
    assert mapping["per_note_octave_folded"] == 2
    assert all(28 <= n["midi"] <= 55 for n in result["notes"])
    assert "MELODY_OCTAVE_FOLDED" in [w["code"] for w in result["warnings"]]


def test_transcribe_sources_skips_quiet_stems_and_no_sources_is_explicit(tmp_path, monkeypatch):
    settings = Settings.from_env(data_dir=tmp_path / "data")
    paths = {name: tmp_path / f"{name}.wav" for name in ("vocals", "piano", "guitar", "other")}
    called: list[str] = []

    def fake_transcribe(settings, stem_path, *, stem_name, duration_sec, config, progress_callback=None):
        called.append(stem_name)
        if progress_callback:
            progress_callback(50)
        return {"stem": stem_name, "label": stem_name, "notes": [_note(0.0, 0.5, 69, 0.8, stem_name)], "stats": {"candidates": 1, "raw_events": 1}, "meta": {}}

    monkeypatch.setattr(melody, "transcribe_melody_stem", fake_transcribe)
    progress: list[int] = []
    result = transcribe_melody_sources(
        settings, paths, duration_sec=4.0, progress_callback=progress.append,
        stem_rms={"vocals": 0.08, "piano": 0.001, "guitar": 0.0, "other": 0.0002},
    )
    assert called == ["vocals"]
    assert [s["stem"] for s in result["sources"]] == ["vocals"]
    assert set(result["excluded"]) == {"piano", "guitar", "other"}
    assert result["rms_floor"] == pytest.approx(0.0016)
    assert progress and progress[-1] == 100

    silent = transcribe_melody_sources(
        settings, paths, duration_sec=4.0, stem_rms={name: 0.0 for name in paths},
    )
    assert silent["sources"] == []
    assert silent["warnings"][0]["code"] == "MELODIC_STEMS_SILENT"
    with pytest.raises(AppError) as error:
        arrange_melody_as_bass(silent, harmony=_harmony(4.0), duration_sec=4.0)
    assert error.value.code == "NO_MELODY_DETECTED"
    assert error.value.stage == "transcribing"
