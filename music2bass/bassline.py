from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import median
from typing import Any, Optional, Sequence

from .constants import NOTE_NAMES, OPEN_MIDI
from .errors import AppError
from .scoring import parse_time_signature


@dataclass(frozen=True)
class BasslineConfig:
    """Deterministic rule-based bass arrangement parameters."""

    root_register_low: int = 28  # E1
    root_register_high: int = 39  # D#2, inclusive
    include_sustained_fifth: bool = True
    root_velocity: int = 100
    fifth_velocity: int = 86
    min_note_sec: float = 0.04
    quantize_overflow_policy: str = "error"


DEFAULT_BASSLINE_CONFIG = BasslineConfig()


def _pc_from_name(name: str) -> int:
    text = str(name).strip()
    aliases = {
        "Db": 1, "Eb": 3, "Gb": 6, "Ab": 8, "Bb": 10,
        "C#": 1, "D#": 3, "F#": 6, "G#": 8, "A#": 10,
    }
    if text in NOTE_NAMES:
        return NOTE_NAMES.index(text)
    if text in aliases:
        return aliases[text]
    raise ValueError(f"unknown root note name: {name!r}")


def _normalise_chords(chords: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for chord in sorted(chords, key=lambda c: (float(c["start_sec"]), float(c["end_sec"]))):
        root_pc = chord.get("root_pc")
        if root_pc is None:
            root_pc = _pc_from_name(chord.get("root", ""))
        quality = str(chord.get("quality", "")).lower()
        if quality not in ("major", "minor"):
            raise ValueError(f"unsupported chord quality: {quality!r}")
        start = float(chord["start_sec"])
        end = float(chord["end_sec"])
        if end <= start:
            continue
        symbol = chord.get("symbol") or (
            f"{NOTE_NAMES[int(root_pc) % 12]}{'m' if quality == 'minor' else ''}"
        )
        result.append(
            {
                "start_sec": start,
                "end_sec": end,
                "root_pc": int(root_pc) % 12,
                "root": NOTE_NAMES[int(root_pc) % 12],
                "quality": quality,
                "symbol": str(symbol),
                "confidence": float(chord.get("confidence", 1.0)),
            }
        )
    return result


class BasslineGenerator:
    """Generate a simple, chord-tone-only bassline from a beat grid and chord segments.

    The rule is deliberately small and deterministic:
      * the first beat of every bar gets the active chord root;
      * every chord change inside a bar gets the new chord root;
      * if the chord is sustained, the middle beat of the bar gets its fifth.
    """

    def __init__(self, config: BasslineConfig = DEFAULT_BASSLINE_CONFIG) -> None:
        self.config = config
        self._register_pcs = {
            pc: self._root_midi_for_pc(pc) for pc in range(12)
        }

    def _root_midi_for_pc(self, root_pc: int) -> int:
        low = self.config.root_register_low
        midi = low + ((int(root_pc) - (low % 12)) % 12)
        if not (low <= midi <= self.config.root_register_high):
            raise ValueError("configured root register is too narrow for all 12 pitch classes")
        return midi

    def root_midi(self, root_pc: int) -> int:
        return self._register_pcs[int(root_pc) % 12]

    def _active_chord(
        self, chords: Sequence[dict[str, Any]], at_sec: float
    ) -> Optional[dict[str, Any]]:
        for chord in chords:
            if chord["start_sec"] - 1e-6 <= at_sec < chord["end_sec"] - 1e-6:
                return chord
        return None

    def generate(
        self,
        *,
        beat_times_sec: Sequence[float],
        downbeat_times_sec: Sequence[float],
        time_signature: str,
        chords: Sequence[dict[str, Any]],
        duration_sec: float,
        key: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        numerator, denominator, _ = parse_time_signature(time_signature)
        beats = sorted({round(float(t), 6) for t in beat_times_sec if math.isfinite(float(t))})
        downbeats = sorted(
            {round(float(t), 6) for t in downbeat_times_sec if math.isfinite(float(t))}
        )
        duration = float(duration_sec)
        if not beats:
            raise AppError("NO_BEAT_GRID", "没有可用的节拍点，无法把新贝斯线对齐到原曲拍点。")
        if not downbeats:
            raise AppError("NO_DOWNBEATS", "没有可用的下拍信息，无法生成小节级贝斯线。")
        duration = max(duration, max(beats) + 1e-3)
        norm_chords = _normalise_chords(chords)
        if not norm_chords:
            raise AppError("NO_CHORDS", "没有和弦分段，无法生成和声正确的贝斯线。")

        beat_step = median([b - a for a, b in zip(beats, beats[1:]) if b > a]) if len(beats) >= 2 else 0.5
        bar_span = None
        if len(downbeats) >= 2:
            gaps = [b - a for a, b in zip(downbeats, downbeats[1:]) if b - a > 0.2]
            if gaps:
                bar_span = median(gaps)
        if bar_span is None:
            quarters_per_bar = numerator * 4.0 / denominator
            bar_span = beat_step * max(1.0, quarters_per_bar)

        warnings: list[dict[str, Any]] = []
        notes: list[dict[str, Any]] = []
        bars_generated = 0
        bar_index = 0
        uses = self.config

        for bar_start in downbeats:
            if bar_start >= duration - 1e-3:
                break
            bar_end = bar_start + bar_span
            effective_end = min(bar_end, duration)
            if effective_end - bar_start <= 0.02:
                continue
            chord_at_start = self._active_chord(norm_chords, bar_start + 1e-4)
            if chord_at_start is None:
                warnings.append(
                    {
                        "code": "CHORD_GAP_SKIPPED",
                        "message": f"第 {bar_index + 1} 小节强拍没有和弦覆盖，已跳过该小节以免生成无依据的低音。",
                        "details": {"bar_index": bar_index, "bar_start_sec": round(bar_start, 4)},
                    }
                )
                bar_index += 1
                continue

            bar_beats = [b for b in beats if bar_start - 1e-4 <= b < effective_end - 1e-4]
            if not bar_beats or bar_beats[0] > bar_start + 0.01:
                bar_beats = [bar_start] + [
                    b for b in bar_beats if b > bar_start + 0.01
                ]

            # anchor time -> role. Root anchors are written last so they win ties.
            anchors: dict[float, str] = {round(bar_start, 6): "root"}
            if uses.include_sustained_fifth and len(bar_beats) >= 3:
                middle_beat = bar_beats[len(bar_beats) // 2]
                chord_at_middle = self._active_chord(norm_chords, middle_beat + 1e-4)
                if (
                    chord_at_middle is not None
                    and chord_at_middle["root_pc"] == chord_at_start["root_pc"]
                    and chord_at_middle["quality"] == chord_at_start["quality"]
                    and not any(
                        bar_start + 1e-4 < chord["start_sec"] < middle_beat - 1e-4
                        for chord in norm_chords
                    )
                ):
                    anchors[round(middle_beat, 6)] = "fifth"

            for chord in norm_chords:
                change_time = max(chord["start_sec"], bar_start)
                if bar_start + 1e-4 < change_time < effective_end - 1e-4:
                    active = self._active_chord(norm_chords, change_time + 1e-4)
                    if active is not None:
                        anchors[round(change_time, 6)] = "root"

            ordered_times = sorted(anchors)
            emitted_in_bar = 0
            for pos, at_sec in enumerate(ordered_times):
                next_time = ordered_times[pos + 1] if pos + 1 < len(ordered_times) else effective_end
                note_duration = next_time - at_sec
                if note_duration <= uses.min_note_sec:
                    continue
                chord = self._active_chord(norm_chords, at_sec + 1e-4)
                if chord is None:
                    continue
                role = anchors[at_sec]
                root_midi = self.root_midi(chord["root_pc"])
                pitch = root_midi + 7 if role == "fifth" else root_midi
                if not (OPEN_MIDI[0] <= pitch <= OPEN_MIDI[-1] + 24):
                    pitch = root_midi
                    role = "root"
                rule = {
                    "root": "chord_change_or_bar_strong_beat_root",
                    "fifth": "sustained_chord_middle_beat_fifth",
                }[role]
                velocity = uses.root_velocity if role == "root" else uses.fifth_velocity
                notes.append(
                    {
                        "start_sec": round(at_sec, 6),
                        "end_sec": round(next_time, 6),
                        "midi": int(pitch),
                        "velocity": int(velocity),
                        "confidence": round(float(chord["confidence"]), 4),
                        "source": "BasslineGenerator",
                        "role": role,
                        "rule": rule,
                        "chord_symbol": chord["symbol"],
                        "chord_root": chord["root"],
                        "chord_quality": chord["quality"],
                        "bar_index": bar_index,
                        "chord_start_sec": round(chord["start_sec"], 6),
                        "chord_end_sec": round(chord["end_sec"], 6),
                    }
                )
                emitted_in_bar += 1
            if emitted_in_bar:
                bars_generated += 1
            bar_index += 1

        notes.sort(key=lambda n: (n["start_sec"], n["midi"]))
        # Remove exact duplicates defensively (e.g. overlapping downbeat inputs).
        deduped: list[dict[str, Any]] = []
        seen = set()
        for note in notes:
            dedupe_key = (note["start_sec"], note["end_sec"], note["midi"], note["role"])
            if dedupe_key not in seen:
                seen.add(dedupe_key)
                deduped.append(note)
        notes = deduped
        if not notes:
            raise AppError(
                "NO_GENERATED_NOTES",
                "未能根据当前拍点与和弦生成任何贝斯音符；请检查节拍/和弦分析或改用手动重排。",
            )
        return {
            "notes": notes,
            "warnings": warnings,
            "meta": {
                "generator": "BasslineGenerator",
                "generator_version": 1,
                "rule": "root_on_bar_strong_beat_and_chord_changes; fifth_on_sustained_middle_beat",
                "root_register_midi": [uses.root_register_low, uses.root_register_high],
                "root_register_names": ["E1", "D#2"],
                "bars_generated": bars_generated,
                "note_count": len(notes),
                "chord_tone_only": True,
                "randomness": "none; deterministic",
                "time_signature": f"{numerator}/{denominator}",
                "key": (key or {}).get("label") if key else None,
            },
        }
