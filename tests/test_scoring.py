from __future__ import annotations

import math

import pytest

from music2bass.constants import OPEN_MIDI
from music2bass.errors import AppError
from music2bass.scoring import (
    assign_fingering,
    build_score,
    candidates_for_midi,
    expand_score_to_alphatab_beats,
    quantize_notes,
)


def _events(midis, step=0.5, length=0.4):
    return [
        {
            "start_sec": i * step + 0.02,
            "end_sec": i * step + 0.02 + length,
            "midi": midi,
            "velocity": 96,
            "confidence": 0.9,
            "source": "test",
        }
        for i, midi in enumerate(midis)
    ]


def test_candidates_and_open_strings_map_exactly():
    assert OPEN_MIDI == (28, 33, 38, 43)
    for string_index, midi in enumerate(OPEN_MIDI):
        result = assign_fingering(_events([midi]), max_fret=24)
        note = result["notes"][0]
        assert (note["string_index"], note["fret"]) == (string_index, 0)
        assert OPEN_MIDI[note["string_index"]] + note["fret"] == note["midi"] == midi
    assert candidates_for_midi(28, 24) == [(0, 0)]
    assert candidates_for_midi(43, 24) == [(0, 15), (1, 10), (2, 5), (3, 0)]
    assert candidates_for_midi(27, 24) == []
    assert candidates_for_midi(68, 24) == []


def test_dp_fingering_is_playable_deterministic_and_cost_sensitive():
    mids = [28, 31, 33, 36, 38, 40, 43, 45, 48, 52, 55, 60, 64, 67]
    notes = _events(mids, step=0.4, length=0.32)
    first = assign_fingering(notes, max_fret=24)
    second = assign_fingering([dict(n) for n in notes], max_fret=24)
    assert first == second
    assert len(first["notes"]) == len(notes)
    for before, after in zip(notes, first["notes"]):
        assert after["midi"] == before["midi"]
        assert 0 <= after["fret"] <= 24
        assert OPEN_MIDI[after["string_index"]] + after["fret"] == after["midi"]
        assert after["fingering_verified"] is True
    # The lowest playable E1 and the highest 24th-fret G4 are forced positions.
    assert (first["notes"][0]["string_index"], first["notes"][0]["fret"]) == (0, 0)
    assert (first["notes"][-1]["string_index"], first["notes"][-1]["fret"]) == (3, 24)
    # A slowly rising line near the middle of the neck should not lurch across strings at every note.
    line = assign_fingering(_events([45, 47, 48, 50, 52], step=0.5, length=0.4))
    assert line["total_cost"] < 25
    assert all(n["fret"] >= 0 for n in line["notes"])


def test_out_of_range_errors_and_explicit_octave_up_policy():
    with pytest.raises(AppError) as excinfo:
        assign_fingering(_events([26]), max_fret=24)
    error = excinfo.value
    assert error.code == "OUT_OF_RANGE_NOTES"
    assert error.details["notes"][0]["midi"] == 26
    assert "D1" in error.message

    with pytest.raises(AppError) as too_high:
        assign_fingering(_events([68]), max_fret=24, out_of_range_policy="octave_up")
    assert too_high.value.code == "OUT_OF_RANGE_NOTES"
    assert too_high.value.details["policy"] == "octave_up"

    raised = assign_fingering(_events([26]), max_fret=24, out_of_range_policy="octave_up")
    note = raised["notes"][0]
    assert note["midi"] == 38 and note["original_midi"] == 26 and note["octave_up"] is True
    assert (note["string_index"], note["fret"]) == (2, 0)
    assert raised["warnings"][0]["code"] == "OCTAVE_UP_APPLIED"

    with pytest.raises(AppError) as limited:
        assign_fingering(_events([55]), max_fret=5)
    assert limited.value.code == "OUT_OF_RANGE_NOTES"
    assert limited.value.details["max_fret"] == 5


def test_quantization_rests_and_cross_bar_ties_keep_every_note():
    notes = [
        {"start_sec": 1.22, "end_sec": 3.05, "midi": 33, "velocity": 96, "confidence": 0.9, "source": "t"},
        {"start_sec": 3.6, "end_sec": 4.05, "midi": 36, "velocity": 90, "confidence": 0.9, "source": "t"},
        {"start_sec": 4.8, "end_sec": 5.1, "midi": 40, "velocity": 90, "confidence": 0.9, "source": "t"},
    ]
    score = build_score(
        notes, duration_sec=6.0, bpm=100, time_signature="4/4", mode="stems",
        title="T", subtitle="x", track_name="Bass",
    )
    assert score["note_count"] == 3
    assert score["logical_note_count"] == 3
    assert score["notated_segment_count"] >= 4  # cross-bar note is split and tied
    for bar in score["bars"]:
        assert bar["total_ticks"] == bar["length_ticks"] == 3840
        assert sum(e["duration_ticks"] for e in bar["events"]) == 3840
        assert any(e["kind"] == "rest" for e in bar["events"])
        assert [e["start_tick_in_bar"] for e in bar["events"]] == sorted(e["start_tick_in_bar"] for e in bar["events"])
    # Note 0 spans the first bar boundary (1.22..3.05 => ticks 1920..4800 in 2.4s bars).
    tied = [n for n in score["notes"] if n["note_index"] == 0]
    assert len(tied) == 2
    assert tied[0]["tie_from_prev"] is False and tied[0]["tie_to_next"] is True
    assert tied[1]["tie_from_prev"] is True and tied[1]["tie_to_next"] is False
    assert tied[0]["tie_group"] == tied[1]["tie_group"]
    assert sum(n["duration_ticks"] for n in tied) == tied[1]["end_tick"] - tied[0]["start_tick"]
    starts = [n["start_tick"] for n in score["notes"]]
    assert len(starts) == len(set(starts))
    # Every bar note segment is playable against score.json's tuning.
    for note in score["notes"]:
        assert score["open_midi"][note["string_index"]] + note["fret"] == note["midi"]
    beats = expand_score_to_alphatab_beats(score)
    assert sum(b["duration_ticks"] for b in beats) == score["total_ticks"]
    assert sum(1 for b in beats if not b["is_rest"]) >= 3
    assert sum(1 for b in beats if b["is_rest"]) >= 3


@pytest.mark.parametrize(
    "time_signature,bar_ticks,bar_count",
    [("4/4", 3840, 2), ("3/4", 2880, 2), ("2/4", 1920, 3), ("6/8", 2880, 2)],
)
def test_quantization_complete_bars_for_time_signatures(time_signature, bar_ticks, bar_count):
    notes = [
        {"start_sec": 0.0, "end_sec": 1.1, "midi": 28, "velocity": 96, "confidence": 0.8, "source": "t"},
        {"start_sec": 1.7, "end_sec": 2.05, "midi": 33, "velocity": 90, "confidence": 0.8, "source": "t"},
        {"start_sec": 2.4, "end_sec": 2.9, "midi": 38, "velocity": 88, "confidence": 0.8, "source": "t"},
    ]
    score = build_score(
        notes, duration_sec=3.0, bpm=120, time_signature=time_signature, mode="bass_remix",
        title="T", subtitle="x", track_name="Bass",
    )
    assert score["time_signature"] == time_signature
    assert score["bar_ticks"] == bar_ticks
    assert score["bar_count"] == bar_count
    assert score["logical_note_count"] == 3
    for i, bar in enumerate(score["bars"]):
        assert bar["index"] == i
        assert bar["total_ticks"] == bar_ticks
        assert sum(e["duration_ticks"] for e in bar["events"]) == bar_ticks
        previous_end = 0
        for event in bar["events"]:
            assert event["start_tick_in_bar"] == previous_end
            assert event["duration_ticks"] > 0 and event["duration_ticks"] % 240 == 0
            previous_end += event["duration_ticks"]
        assert previous_end == bar_ticks
    assert sum(1 for bar in score["bars"] for e in bar["events"] if e["kind"] == "note") >= 3


def test_quantization_collisions_are_reported_not_silent():
    notes = [
        {"start_sec": 0.241, "end_sec": 0.4, "midi": 36, "velocity": 90, "confidence": 0.4, "source": "t"},
        {"start_sec": 0.259, "end_sec": 0.6, "midi": 33, "velocity": 95, "confidence": 0.9, "source": "t"},
        {"start_sec": 0.70, "end_sec": 1.0, "midi": 40, "velocity": 90, "confidence": 0.8, "source": "t"},
        {"start_sec": 0.82, "end_sec": 1.15, "midi": 45, "velocity": 90, "confidence": 0.8, "source": "t"},
    ]
    quantized = quantize_notes(notes, duration_sec=1.2, bpm=120, time_signature="4/4")
    assert len(quantized["notes"]) == 3
    codes = [w["code"] for w in quantized["warnings"]]
    assert "QUANTIZATION_COLLISION_RESOLVED" in codes
    warning = next(w for w in quantized["warnings"] if w["code"] == "QUANTIZATION_COLLISION_RESOLVED")
    assert warning["details"]["dropped"][0]["midi"] in (36, 33)
    # Higher-confidence note is kept at the colliding grid tick.
    assert quantized["notes"][0]["midi"] == 33
    assert "QUANTIZED_OVERLAPS_TRIMMED" in codes
    trim_warning = next(w for w in quantized["warnings"] if w["code"] == "QUANTIZED_OVERLAPS_TRIMMED")
    assert trim_warning["details"]["trimmed_count"] == 1
    assert quantized["notes"][1]["end_tick"] == quantized["notes"][2]["start_tick"]
    assert all(n["end_tick"] > n["start_tick"] for n in quantized["notes"])


def test_invalid_bpm_and_time_signature_are_rejected():
    with pytest.raises(AppError) as bad_bpm:
        build_score([], duration_sec=1, bpm=93.75, time_signature="4/4", mode="stems", title="T", subtitle="s", track_name="B")
    assert bad_bpm.value.code == "INVALID_BPM"
    with pytest.raises(AppError) as bad_ts:
        build_score([], duration_sec=1, bpm=100, time_signature="5/7", mode="stems", title="T", subtitle="s", track_name="B")
    assert bad_ts.value.code == "INVALID_TIME_SIGNATURE"
