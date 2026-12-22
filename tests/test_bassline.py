from __future__ import annotations

import pytest

from music2bass.bassline import BasslineGenerator
from music2bass.constants import OPEN_MIDI
from music2bass.errors import AppError
from music2bass.harmony import resolve_harmony_policy


def _grid(bpm=100, bars=2):
    beat = 60.0 / bpm
    downbeats = [i * beat * 4 for i in range(bars)]
    beats = [i * beat for i in range(bars * 4)]
    return beats, downbeats


def _chords():
    return [
        {"start_sec": 0.0, "end_sec": 1.2, "root_pc": 0, "quality": "major", "symbol": "C", "confidence": 0.9},
        {"start_sec": 1.2, "end_sec": 2.4, "root_pc": 5, "quality": "major", "symbol": "F", "confidence": 0.85},
        {"start_sec": 2.4, "end_sec": 3.6, "root_pc": 9, "quality": "minor", "symbol": "Am", "confidence": 0.8},
        {"start_sec": 3.6, "end_sec": 4.8, "root_pc": 7, "quality": "major", "symbol": "G", "confidence": 0.8},
    ]


def test_generator_is_deterministic_and_covers_every_bar_strong_beat_and_chord_change():
    beats, downbeats = _grid(bars=2)
    chords = _chords()
    gen = BasslineGenerator()
    first = gen.generate(
        beat_times_sec=beats, downbeat_times_sec=downbeats, time_signature="4/4",
        chords=chords, duration_sec=4.8, key={"label": "C major"},
    )
    second = BasslineGenerator().generate(
        beat_times_sec=list(beats), downbeat_times_sec=list(downbeats), time_signature="4/4",
        chords=list(chords), duration_sec=4.8, key={"label": "C major"},
    )
    assert first == second
    notes = first["notes"]
    assert notes == sorted(notes, key=lambda n: (n["start_sec"], n["midi"]))
    roots = {0: 36, 5: 29, 9: 33, 7: 31}
    # Roots at bar starts (0.0, 2.4) and at every in-bar chord change (1.2, 3.6).
    for chord in chords:
        at = chord["start_sec"]
        matches = [n for n in notes if abs(n["start_sec"] - at) < 1e-6]
        assert matches, f"no note at chord change {at}"
        assert matches[0]["midi"] == roots[chord["root_pc"]] == gen.root_midi(chord["root_pc"])
        assert matches[0]["role"] == "root"
        assert matches[0]["chord_symbol"] == chord["symbol"]
    # Each half-bar chord here changes at the middle beat, so it must be a root, not a fifth.
    assert all(n["role"] == "root" for n in notes)
    assert len(notes) == 4
    for chord in chords:
        active = [n for n in notes if chord["start_sec"] - 1e-6 <= n["start_sec"] < chord["end_sec"] - 1e-6]
        for note in active:
            # C major: C/E/G; F: F/A/C; Am: A/C/E; G: G/B/D. Allowed bass lines are root or fifth.
            root_midi = roots[chord["root_pc"]]
            assert note["midi"] in (root_midi, root_midi + 7)
            assert note["midi"] % 12 in {chord["root_pc"], (chord["root_pc"] + 7) % 12}


def test_sustained_chord_uses_fifth_but_strong_beat_stays_root():
    beats, downbeats = _grid(bars=2)
    chords = [
        {"start_sec": 0.0, "end_sec": 2.4, "root_pc": 0, "quality": "major", "symbol": "C", "confidence": 0.9},
        {"start_sec": 2.4, "end_sec": 4.8, "root_pc": 9, "quality": "minor", "symbol": "Am", "confidence": 0.9},
    ]
    notes = BasslineGenerator().generate(
        beat_times_sec=beats, downbeat_times_sec=downbeats, time_signature="4/4",
        chords=chords, duration_sec=4.8,
    )["notes"]
    # 0.0 root C2, 1.2 fifth G2, 2.4 root A1, 3.6 fifth E2.
    assert [(n["start_sec"], n["midi"], n["role"]) for n in notes] == [
        (0.0, 36, "root"), (1.2, 43, "fifth"), (2.4, 33, "root"), (3.6, 40, "fifth"),
    ]
    assert all(OPEN_MIDI[0] <= n["midi"] <= OPEN_MIDI[-1] + 24 for n in notes)
    assert all(n["source"] == "BasslineGenerator" for n in notes)
    assert all(28 <= n["midi"] <= 39 for n in notes if n["role"] == "root")


def test_generator_covers_all_12_chromatic_roots_without_out_of_range_notes():
    beats, downbeats = _grid(bars=12)
    chords = [
        {"start_sec": i * 2.4, "end_sec": (i + 1) * 2.4, "root_pc": i, "quality": "minor" if i % 2 else "major", "confidence": 0.9}
        for i in range(12)
    ]
    notes = BasslineGenerator().generate(
        beat_times_sec=beats, downbeat_times_sec=downbeats, time_signature="4/4",
        chords=chords, duration_sec=28.8,
    )["notes"]
    roots = [n for n in notes if n["role"] == "root"]
    assert len(roots) == 12
    assert sorted(n["midi"] for n in roots) == list(range(28, 40))
    assert all(28 <= n["midi"] <= 67 for n in notes)
    assert all(n["midi"] <= 46 for n in notes)


def test_generator_rejects_missing_grid_or_chords():
    gen = BasslineGenerator()
    with pytest.raises(AppError) as no_beats:
        gen.generate(beat_times_sec=[], downbeat_times_sec=[0], time_signature="4/4", chords=[], duration_sec=2)
    assert no_beats.value.code == "NO_BEAT_GRID"
    beats, downbeats = _grid()
    with pytest.raises(AppError) as no_chords:
        gen.generate(beat_times_sec=beats, downbeat_times_sec=downbeats, time_signature="4/4", chords=[], duration_sec=4.8)
    assert no_chords.value.code == "NO_CHORDS"


def test_harmony_policy_conservative_fallback_and_unreliable_failure():
    raw_slots = [{"start_sec": 0.0, "end_sec": 2.4, "confidence": 0.21}, {"start_sec": 2.4, "end_sec": 4.8, "confidence": 0.18}]
    junk_chords = [{"start_sec": 0.0, "end_sec": 4.8, "root": "C", "quality": "major", "confidence": 0.2}]
    key_ok = {
        "tonic": "C", "tonic_pc": 0, "mode": "major", "label": "C major",
        "confidence": 0.82, "profile_correlation": 0.74, "margin": 0.08,
    }
    fallback = resolve_harmony_policy(
        raw_slots=raw_slots, chords=junk_chords, key=key_ok,
        bar_ranges=[(0.0, 2.4), (2.4, 4.8)], first_downbeat_sec=0.0,
        duration_sec=4.8, harmony_threshold=0.5, key_threshold=0.45,
    )
    assert fallback["conservative_mode"] is True
    assert fallback["low_confidence"] is True
    assert [w["code"] for w in fallback["warnings"]] == ["LOW_HARMONY_CONFIDENCE"]
    assert [(c["symbol"], c["root_pc"], c["quality"], c["conservative"]) for c in fallback["chords"]] == [
        ("C", 0, "major", True), ("C", 0, "major", True)
    ]
    assert all(c["confidence"] == 0.82 for c in fallback["chords"])

    key_bad = {**key_ok, "confidence": 0.1, "profile_correlation": 0.1, "margin": 0.0}
    with pytest.raises(AppError) as unreliable:
        resolve_harmony_policy(
            raw_slots=raw_slots, chords=junk_chords, key=key_bad,
            bar_ranges=[(0.0, 2.4)], first_downbeat_sec=0.0, duration_sec=2.4,
            harmony_threshold=0.5, key_threshold=0.45,
        )
    assert unreliable.value.code == "HARMONY_UNRELIABLE"

    confident = resolve_harmony_policy(
        raw_slots=[{"start_sec": 0.0, "end_sec": 2.4, "confidence": 0.9}],
        chords=[{"start_sec": 0.0, "end_sec": 2.4, "root": "C", "quality": "major", "confidence": 0.9}],
        key=key_ok, bar_ranges=[(0.0, 2.4)], first_downbeat_sec=0.0, duration_sec=2.4,
        harmony_threshold=0.5, key_threshold=0.45,
    )
    assert confident["conservative_mode"] is False
    assert confident["chords"][0]["root"] == "C"
    assert confident["warnings"] == []
