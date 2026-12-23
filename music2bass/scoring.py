from __future__ import annotations

import copy
import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence

from .constants import (
    NOTE_NAMES,
    OPEN_MIDI,
    PPQ,
    STRING_NAMES,
    TICKS_PER_16TH,
    TUNING_NAME,
    note_name,
)
from .errors import AppError

BASE_DURATIONS = (3840, 1920, 960, 480, 240)  # whole .. sixteenth, at PPQ=960
MAX_FRET_ALLOWED = 24


@dataclass(frozen=True)
class FingeringConfig:
    """Central place for deterministic fingering DP costs."""

    fret_move_cost: float = 1.0
    string_change_cost: float = 3.0
    position_span_free: float = 4.0
    position_span_cost: float = 0.5
    high_fret_start: int = 5
    high_fret_cost: float = 0.25
    open_string_cost: float = -0.1
    default_max_fret: int = 24


DEFAULT_FINGERING_CONFIG = FingeringConfig()


def parse_time_signature(value: str) -> tuple[int, int, int]:
    try:
        left, right = str(value).strip().split("/", 1)
        numerator, denominator = int(left), int(right)
    except Exception as exc:
        raise AppError("INVALID_TIME_SIGNATURE", "拍号格式应为 4/4 这样的 分子/分母。") from exc
    if not (1 <= numerator <= 12) or denominator not in (2, 4, 8, 16):
        raise AppError("INVALID_TIME_SIGNATURE", "拍号超出支持范围（分子 1–12，分母 2/4/8/16）。")
    bar_ticks = PPQ * 4 * numerator // denominator
    if PPQ * 4 * numerator % denominator != 0 or bar_ticks % TICKS_PER_16TH != 0:
        raise AppError(
            "INVALID_TIME_SIGNATURE",
            "该拍号无法落在十六分音符网格上，请改用 2/4、3/4、4/4、6/8 等拍号。",
        )
    if bar_ticks < TICKS_PER_16TH:
        raise AppError("INVALID_TIME_SIGNATURE", "拍号过短，至少需要一个十六分音符。")
    return numerator, denominator, bar_ticks


def _validate_bpm(bpm: float) -> float:
    try:
        value = float(bpm)
    except (TypeError, ValueError) as exc:
        raise AppError("INVALID_BPM", "BPM 必须是数字。") from exc
    if (
        not math.isfinite(value)
        or not (30.0 <= value <= 300.0)
        or abs(value - round(value)) > 1e-9
    ):
        raise AppError(
            "INVALID_BPM",
            "BPM 需为 30–300 的整数：Guitar Pro 谱面速度不支持小数。",
        )
    return float(int(round(value)))


def _seconds_to_grid_tick(seconds: float, bpm: float) -> int:
    raw = max(0.0, float(seconds)) * bpm / 60.0 * PPQ
    return int(math.floor(raw / TICKS_PER_16TH + 0.5)) * TICKS_PER_16TH


def _grid_tick_ceil(seconds: float, bpm: float) -> int:
    raw = max(0.0, float(seconds)) * bpm / 60.0 * PPQ
    return int(math.ceil(raw / TICKS_PER_16TH - 1e-9)) * TICKS_PER_16TH


def candidates_for_midi(midi: int, max_fret: int = 24) -> list[tuple[int, int]]:
    """Return legal (string_index, fret) pairs. string_index 0 is E1."""
    result: list[tuple[int, int]] = []
    for string_index, open_midi in enumerate(OPEN_MIDI):
        fret = int(midi) - int(open_midi)
        if 0 <= fret <= max_fret:
            result.append((string_index, fret))
    return result


def quantize_notes(
    notes: Sequence[dict[str, Any]],
    *,
    duration_sec: float,
    bpm: float,
    time_signature: str = "4/4",
) -> dict[str, Any]:
    """Quantize events to the nearest sixteenth and make them monophonic on the grid."""
    bpm_value = _validate_bpm(bpm)
    numerator, denominator, bar_ticks = parse_time_signature(time_signature)
    warnings: list[dict[str, Any]] = []
    working: list[dict[str, Any]] = []
    for index, source in enumerate(notes):
        item = dict(source)
        item["_index"] = index
        original_midi = int(item["midi"])
        item["original_midi"] = original_midi
        start_tick = _seconds_to_grid_tick(float(item["start_sec"]), bpm_value)
        end_tick = _seconds_to_grid_tick(float(item["end_sec"]), bpm_value)
        if end_tick <= start_tick:
            end_tick = start_tick + TICKS_PER_16TH
        item["start_tick"] = start_tick
        item["end_tick"] = end_tick
        working.append(item)

    working.sort(
        key=lambda n: (
            n["start_tick"],
            -float(n.get("confidence", 0.0)),
            -(n["end_tick"] - n["start_tick"]),
            int(n["midi"]),
            n["_index"],
        )
    )
    selected: list[dict[str, Any]] = []
    collisions: list[dict[str, Any]] = []
    trimmed = 0
    for item in working:
        if selected and selected[-1]["start_tick"] == item["start_tick"]:
            previous = selected[-1]
            prev_rank = (
                float(previous.get("confidence", 0.0)),
                previous["end_tick"] - previous["start_tick"],
                -int(previous["midi"]),
                -int(previous["_index"]),
            )
            new_rank = (
                float(item.get("confidence", 0.0)),
                item["end_tick"] - item["start_tick"],
                -int(item["midi"]),
                -int(item["_index"]),
            )
            if new_rank > prev_rank:
                loser = selected.pop()
            else:
                loser = item
            collisions.append(
                {
                    "start_sec": round(loser["start_tick"] / PPQ * 60.0 / bpm_value, 4),
                    "midi": int(loser["midi"]),
                    "note": note_name(int(loser["midi"])),
                    "original_index": int(loser["_index"]),
                }
            )
            if loser is item:
                continue
        if selected and item["start_tick"] < selected[-1]["end_tick"]:
            # Quantization rounded the next onset into the previous tail. Truncating the
            # previous tail keeps every distinct onset while preserving a monophonic line.
            selected[-1]["end_tick"] = item["start_tick"]
            trimmed += 1
        selected.append(item)

    if collisions:
        warnings.append(
            {
                "code": "QUANTIZATION_COLLISION_RESOLVED",
                "message": f"量化到十六分网格后有 {len(collisions)} 个同拍起始音，已按置信度与音区择优保留并记录被合并的音。",
                "details": {"dropped": collisions},
            }
        )
    if trimmed:
        warnings.append(
            {
                "code": "QUANTIZED_OVERLAPS_TRIMMED",
                "message": f"量化后有 {trimmed} 处前音尾与后音起音重叠，已把前音尾收短至后音起音以保持单音线条。",
                "details": {"trimmed_count": trimmed},
            }
        )

    last_end = max((n["end_tick"] for n in selected), default=0)
    duration_ticks = max(_grid_tick_ceil(duration_sec, bpm_value), last_end)
    bar_count = max(1, int(math.ceil(duration_ticks / bar_ticks)))
    total_ticks = bar_count * bar_ticks
    for item in selected:
        item.pop("_index", None)
    return {
        "bpm": bpm_value,
        "time_signature": f"{numerator}/{denominator}",
        "time_signature_numerator": numerator,
        "time_signature_denominator": denominator,
        "bar_ticks": bar_ticks,
        "bar_count": bar_count,
        "total_ticks": total_ticks,
        "notes": selected,
        "warnings": warnings,
    }


def _note_position_cost(fret: int, config: FingeringConfig) -> float:
    cost = 0.0
    if fret == 0:
        cost += config.open_string_cost
    if fret > config.high_fret_start:
        cost += (fret - config.high_fret_start) * config.high_fret_cost
    return cost


def _transition_cost(
    first: tuple[int, int],
    second: tuple[int, int],
    config: FingeringConfig,
) -> float:
    s1, f1 = first
    s2, f2 = second
    fret_move = abs(f2 - f1)
    position_span_excess = max(0.0, float(fret_move) - config.position_span_free)
    return (
        config.fret_move_cost * fret_move
        + config.string_change_cost * (1.0 if s1 != s2 else 0.0)
        + config.position_span_cost * position_span_excess
    )


def assign_fingering(
    notes: Sequence[dict[str, Any]],
    *,
    max_fret: int = 24,
    out_of_range_policy: str = "error",
    config: FingeringConfig = DEFAULT_FINGERING_CONFIG,
) -> dict[str, Any]:
    """Assign (string_index, fret) to the entire sequence with a deterministic DP."""
    if not isinstance(max_fret, int) or isinstance(max_fret, bool) or not (0 <= max_fret <= MAX_FRET_ALLOWED):
        raise AppError("INVALID_MAX_FRET", "最大品数需为 0–24 的整数。")
    if out_of_range_policy not in ("error", "octave_up"):
        raise AppError("INVALID_OUT_OF_RANGE_POLICY", "out_of_range_policy 仅支持 error 或 octave_up。")
    if not notes:
        return {
            "notes": [],
            "warnings": [],
            "total_cost": 0.0,
            "octave_up_notes": [],
            "max_fret": max_fret,
            "policy": out_of_range_policy,
        }

    prepared: list[dict[str, Any]] = [dict(note) for note in notes]
    warnings: list[dict[str, Any]] = []
    out: list[dict[str, Any]] = []
    for index, item in enumerate(prepared):
        midi = int(item["midi"])
        cands = candidates_for_midi(midi, max_fret)
        if not cands:
            out.append(
                {
                    "index": index,
                    "start_sec": item.get("start_sec"),
                    "midi": midi,
                    "note": note_name(midi),
                }
            )
    octave_up_applied: list[dict[str, Any]] = []
    if out:
        if out_of_range_policy == "octave_up":
            remaining: list[dict[str, Any]] = []
            for bad in out:
                item = prepared[bad["index"]]
                raised_midi = int(item["midi"]) + 12
                if candidates_for_midi(raised_midi, max_fret):
                    item["original_midi"] = int(item.get("original_midi", item["midi"]))
                    item["midi"] = raised_midi
                    item["octave_up"] = True
                    octave_up_applied.append(
                        {
                            "index": bad["index"],
                            "original_midi": int(bad["midi"]),
                            "original_note": bad["note"],
                            "new_midi": raised_midi,
                            "new_note": note_name(raised_midi),
                        }
                    )
                else:
                    remaining.append({**bad, "tried_octave_up_midi": raised_midi})
            if remaining:
                raise AppError(
                    "OUT_OF_RANGE_NOTES",
                    f"有 {len(remaining)} 个音符即使升八度也超出四弦贝斯范围（max_fret={max_fret}）："
                    + "、".join(f"{n['note']}(MIDI {n['midi']})" for n in remaining[:8]),
                    details={"notes": remaining, "max_fret": max_fret, "policy": "octave_up"},
                )
            warnings.append(
                {
                    "code": "OCTAVE_UP_APPLIED",
                    "message": f"按要求对 {len(octave_up_applied)} 个超范围音应用了显式 octave_up 策略；notes.json 未被改写。",
                    "details": {"notes": octave_up_applied},
                }
            )
        else:
            raise AppError(
                "OUT_OF_RANGE_NOTES",
                f"有 {len(out)} 个音符超出四弦贝斯可演奏范围（max_fret={max_fret}）："
                + "、".join(f"{n['note']}(MIDI {n['midi']})" for n in out[:8])
                + "。未静默变调；可提高最大品数，或显式选择 octave_up。",
                details={"notes": out, "max_fret": max_fret, "policy": "error"},
            )

    all_candidates: list[list[tuple[int, int]]] = []
    for item in prepared:
        cands = candidates_for_midi(int(item["midi"]), max_fret)
        if not cands:
            raise AppError("OUT_OF_RANGE_NOTES", "音符超出四弦贝斯范围。")
        all_candidates.append(cands)

    costs = [_note_position_cost(fret, config) for _, fret in all_candidates[0]]
    backpointers: list[list[int]] = [[-1] * len(all_candidates[0])]
    for i in range(1, len(all_candidates)):
        prev_candidates = all_candidates[i - 1]
        current_candidates = all_candidates[i]
        current_costs: list[float] = []
        current_back: list[int] = []
        for s2, f2 in current_candidates:
            best_cost = float("inf")
            best_prev = 0
            note_cost = _note_position_cost(f2, config)
            for j, (s1, f1) in enumerate(prev_candidates):
                value = costs[j] + _transition_cost((s1, f1), (s2, f2), config) + note_cost
                if value < best_cost - 1e-12:
                    best_cost = value
                    best_prev = j
            current_costs.append(best_cost)
            current_back.append(best_prev)
        costs = current_costs
        backpointers.append(current_back)

    choice = min(range(len(costs)), key=lambda idx: (costs[idx], idx))
    chosen_indices = [0] * len(all_candidates)
    chosen_indices[-1] = choice
    for i in range(len(all_candidates) - 1, 0, -1):
        chosen_indices[i - 1] = backpointers[i][chosen_indices[i]]

    result_notes: list[dict[str, Any]] = []
    for i, (item, candidates) in enumerate(zip(prepared, all_candidates)):
        s, fret = candidates[chosen_indices[i]]
        assigned = dict(item)
        assigned["string_index"] = s
        assigned["string_name"] = STRING_NAMES[s]
        assigned["open_midi"] = OPEN_MIDI[s]
        assigned["fret"] = fret
        assigned["fingering_verified"] = OPEN_MIDI[s] + fret == int(assigned["midi"])
        result_notes.append(assigned)

    return {
        "notes": result_notes,
        "warnings": warnings,
        "total_cost": round(float(costs[chosen_indices[-1]]), 6),
        "octave_up_notes": octave_up_applied,
        "max_fret": max_fret,
        "policy": out_of_range_policy,
    }


def _split_duration(ticks: int) -> list[int]:
    remaining = int(ticks)
    pieces: list[int] = []
    for base in BASE_DURATIONS:
        while remaining >= base:
            pieces.append(base)
            remaining -= base
    if remaining != 0:
        raise ValueError(f"tick duration {ticks} is not on the sixteenth-note grid")
    return pieces


def _extra_note_fields(source: dict[str, Any]) -> dict[str, Any]:
    extras: dict[str, Any] = {}
    for key in (
        "role", "rule", "chord_symbol", "chord_root", "chord_quality", "chord_confidence",
        "melody_source_stem", "melody_source_midi", "melody_octave_shift", "arrangement_index",
    ):
        if key in source:
            extras[key] = source[key]
    return extras


def build_score(
    notes: Sequence[dict[str, Any]],
    *,
    duration_sec: float,
    bpm: float,
    time_signature: str,
    mode: str,
    title: str,
    subtitle: str,
    track_name: str,
    max_fret: int = 24,
    out_of_range_policy: str = "error",
    rescore: Optional[dict[str, Any]] = None,
    source_notes_sha256: Optional[str] = None,
) -> dict[str, Any]:
    bpm_value = _validate_bpm(bpm)
    quantized = quantize_notes(
        notes, duration_sec=duration_sec, bpm=bpm_value, time_signature=time_signature
    )
    fingered = assign_fingering(
        quantized["notes"],
        max_fret=max_fret,
        out_of_range_policy=out_of_range_policy,
    )
    bar_ticks: int = quantized["bar_ticks"]
    bar_count: int = quantized["bar_count"]
    total_ticks: int = quantized["total_ticks"]
    assigned: list[dict[str, Any]] = fingered["notes"]
    warnings = list(quantized["warnings"]) + list(fingered["warnings"])

    # Make sure the tail of any explicit octave-up note is inside the bar grid.
    last_end = max((int(n["end_tick"]) for n in assigned), default=0)
    if last_end > total_ticks:
        bar_count = int(math.ceil(last_end / bar_ticks))
        total_ticks = bar_count * bar_ticks

    segments_by_bar: dict[int, list[dict[str, Any]]] = {b: [] for b in range(bar_count)}
    for note_index, note in enumerate(assigned):
        start = int(note["start_tick"])
        end = int(note["end_tick"])
        first_bar = start // bar_ticks
        last_bar = (end - 1) // bar_ticks
        segment_count = last_bar - first_bar + 1
        for seg_index, bar_index in enumerate(range(first_bar, last_bar + 1)):
            bar_start = bar_index * bar_ticks
            bar_end = bar_start + bar_ticks
            seg_start = max(start, bar_start)
            seg_end = min(end, bar_end)
            segment = {
                "kind": "note",
                "bar_index": bar_index,
                "note_index": note_index,
                "segment_index": seg_index,
                "segment_count": segment_count,
                "tie_group": f"note-{note_index}",
                "tie_from_prev": seg_index > 0,
                "tie_to_next": seg_index < segment_count - 1,
                "start_tick": seg_start,
                "end_tick": seg_end,
                "start_tick_in_bar": seg_start - bar_start,
                "duration_ticks": seg_end - seg_start,
                "start_beat": round((seg_start - bar_start) / PPQ, 6),
                "duration_beats": round((seg_end - seg_start) / PPQ, 6),
                "midi": int(note["midi"]),
                "original_midi": int(note.get("original_midi", note["midi"])),
                "velocity": int(note.get("velocity", 96)),
                "confidence": float(note.get("confidence", 1.0)),
                "source": str(note.get("source", "unknown")),
                "string_index": int(note["string_index"]),
                "string_name": STRING_NAMES[int(note["string_index"])],
                "open_midi": int(OPEN_MIDI[int(note["string_index"])]),
                "fret": int(note["fret"]),
                "octave_up": bool(note.get("octave_up", False)),
            }
            segment.update(_extra_note_fields(note))
            segments_by_bar[bar_index].append(segment)

    bars: list[dict[str, Any]] = []
    all_note_segments: list[dict[str, Any]] = []
    for bar_index in range(bar_count):
        bar_start = bar_index * bar_ticks
        bar_end = bar_start + bar_ticks
        cursor = bar_start
        events: list[dict[str, Any]] = []
        bar_notes = sorted(
            segments_by_bar[bar_index], key=lambda x: (x["start_tick"], x["note_index"])
        )
        for note in bar_notes:
            if note["start_tick"] > cursor:
                gap = note["start_tick"] - cursor
                events.append(
                    {
                        "kind": "rest",
                        "bar_index": bar_index,
                        "start_tick": cursor,
                        "end_tick": note["start_tick"],
                        "start_tick_in_bar": cursor - bar_start,
                        "duration_ticks": gap,
                        "start_beat": round((cursor - bar_start) / PPQ, 6),
                        "duration_beats": round(gap / PPQ, 6),
                    }
                )
            events.append(note)
            all_note_segments.append(note)
            cursor = note["end_tick"]
        if cursor < bar_end:
            events.append(
                {
                    "kind": "rest",
                    "bar_index": bar_index,
                    "start_tick": cursor,
                    "end_tick": bar_end,
                    "start_tick_in_bar": cursor - bar_start,
                    "duration_ticks": bar_end - cursor,
                    "start_beat": round((cursor - bar_start) / PPQ, 6),
                    "duration_beats": round((bar_end - cursor) / PPQ, 6),
                }
            )
        total = sum(int(e["duration_ticks"]) for e in events)
        if total != bar_ticks:
            raise AssertionError(f"bar {bar_index} duration sum {total} != {bar_ticks}")
        for event in events:
            event["_split_durations"] = _split_duration(int(event["duration_ticks"]))
        bars.append(
            {
                "index": bar_index,
                "number": bar_index + 1,
                "start_tick": bar_start,
                "length_ticks": bar_ticks,
                "time_signature": quantized["time_signature"],
                "events": events,
                "note_segment_count": len(bar_notes),
                "total_ticks": total,
            }
        )

    for event in all_note_segments:
        event.pop("_split_durations", None)
    for bar in bars:
        for event in bar["events"]:
            event.pop("_split_durations", None)

    score: dict[str, Any] = {
        "version": 1,
        "format": "music2bass-score-v1",
        "mode": mode,
        "title": title,
        "subtitle": subtitle,
        "track_name": track_name,
        "bpm": bpm_value,
        "time_signature": quantized["time_signature"],
        "time_signature_numerator": quantized["time_signature_numerator"],
        "time_signature_denominator": quantized["time_signature_denominator"],
        "ppq": PPQ,
        "ticks_per_16th": TICKS_PER_16TH,
        "bar_ticks": bar_ticks,
        "bar_count": bar_count,
        "total_ticks": total_ticks,
        "audio_duration_sec": round(float(duration_sec), 6),
        "max_fret": int(max_fret),
        "out_of_range_policy": out_of_range_policy,
        "tuning": {
            "name": TUNING_NAME,
            "strings": [
                {"index": i, "name": STRING_NAMES[i], "midi": OPEN_MIDI[i]}
                for i in range(4)
            ],
            "midi_low_to_high": list(OPEN_MIDI),
        },
        "open_midi": list(OPEN_MIDI),
        "string_names_low_to_high": list(STRING_NAMES),
        "logical_note_count": len(assigned),
        "note_count": len(assigned),
        "source_note_count": len(notes),
        "notated_segment_count": len(all_note_segments),
        "fingering_total_cost": fingered["total_cost"],
        "fingering_config": {
            "fret_move_cost": DEFAULT_FINGERING_CONFIG.fret_move_cost,
            "string_change_cost": DEFAULT_FINGERING_CONFIG.string_change_cost,
            "position_span_free": DEFAULT_FINGERING_CONFIG.position_span_free,
            "position_span_cost": DEFAULT_FINGERING_CONFIG.position_span_cost,
            "high_fret_start": DEFAULT_FINGERING_CONFIG.high_fret_start,
            "high_fret_cost": DEFAULT_FINGERING_CONFIG.high_fret_cost,
            "open_string_cost": DEFAULT_FINGERING_CONFIG.open_string_cost,
        },
        "bars": bars,
        "notes": all_note_segments,
        "warnings": warnings,
        "rescore": rescore,
        "source_notes_sha256": source_notes_sha256,
    }
    return score


def expand_score_to_alphatab_beats(score: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand score.json bar events into the exact beats emitted to alphaTex/GP7."""
    beats: list[dict[str, Any]] = []
    for bar in score["bars"]:
        for event in bar["events"]:
            pieces = _split_duration(int(event["duration_ticks"]))
            if event["kind"] == "rest":
                for duration in pieces:
                    beats.append(
                        {
                            "bar_index": bar["index"],
                            "duration_ticks": duration,
                            "is_rest": True,
                            "fret": None,
                            "string_index": None,
                            "midi": None,
                            "tie_destination": False,
                        }
                    )
            else:
                for piece_index, duration in enumerate(pieces):
                    beats.append(
                        {
                            "bar_index": bar["index"],
                            "duration_ticks": duration,
                            "is_rest": False,
                            "fret": int(event["fret"]),
                            "string_index": int(event["string_index"]),
                            "midi": int(event["midi"]),
                            "tie_destination": bool(
                                event["tie_from_prev"] or piece_index > 0
                            ),
                        }
                    )
    return beats


def score_sha256(score: dict[str, Any]) -> str:
    payload = json.dumps(score, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
