from __future__ import annotations

import math
import time
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any, Callable, Mapping, Optional, Sequence

import numpy as np

from .audio import read_audio, rms
from .config import Settings
from .constants import STEM_LABELS
from .errors import AppError


@dataclass(frozen=True)
class MelodyConfig:
    """Heuristics for lead-melody extraction and playable bass adaptation.

    Basic Pitch is polyphonic, so each melodic stem produces many accompaniment/harmonic
    candidates. The lead is chosen by a weighted-interval DP that rewards confidence,
    duration and upper-register notes while suppressing probable octave harmonics and
    large melodic leaps. This is a deterministic automatic draft, not a source separator.
    """

    source_stems: tuple[str, ...] = ("vocals", "piano", "guitar", "other")
    relative_rms_floor: float = 0.02
    absolute_rms_floor: float = 2e-4
    onset_threshold: float = 0.45
    frame_threshold: float = 0.28
    min_note_ms: float = 70.0
    min_duration_sec: float = 0.10
    min_confidence: float = 0.28
    min_velocity: int = 24
    min_midi: int = 55  # G3
    max_midi: int = 88  # E6
    min_frequency: float = 80.0
    max_frequency: float = 1800.0
    register_exponent: float = 1.5
    harmonic_penalty_midi: int = 81
    harmonic_penalty: float = 0.5
    continuity_base: float = 0.25
    continuity_step_cost: float = 0.025
    same_pitch_bonus: float = 0.15
    overlap_tolerance_sec: float = 0.04
    merge_gap_sec: float = 0.025
    merge_max_duration_sec: float = 1.4
    bass_low_midi: int = 28  # E1
    bass_high_midi: int = 55  # G3
    bass_center_midi: float = 40.0  # E2


DEFAULT_MELODY_CONFIG = MelodyConfig()


def _candidate_confidence(
    model_output: Mapping[str, Any],
    start: float,
    end: float,
    midi: int,
    amplitude: float,
    annotations_fps: float,
) -> float:
    note_activation = np.asarray(model_output.get("note", np.zeros((0, 88))), dtype=np.float64)
    onset_activation = np.asarray(model_output.get("onset", np.zeros((0, 88))), dtype=np.float64)
    index = int(midi) - 21
    if 0 <= index < note_activation.shape[1] and note_activation.size:
        f0 = max(0, int(math.floor(start * annotations_fps)))
        f1 = max(f0 + 1, min(note_activation.shape[0], int(math.ceil(end * annotations_fps))))
        note_mean = float(np.mean(note_activation[f0:f1, index])) if f1 > f0 else 0.0
        o0 = max(0, f0 - 1)
        o1 = max(o0 + 1, min(onset_activation.shape[0], f0 + 3))
        onset_peak = float(np.max(onset_activation[o0:o1, index])) if onset_activation.size else 0.0
        return float(np.clip(0.6 * note_mean + 0.4 * onset_peak, 0.0, 1.0))
    return float(np.clip(amplitude, 0.0, 1.0))


def transcribe_melody_stem(
    settings: Settings,
    stem_path: Path,
    *,
    stem_name: str,
    duration_sec: float,
    config: MelodyConfig = DEFAULT_MELODY_CONFIG,
    progress_callback: Optional[Callable[[int], None]] = None,
) -> dict[str, Any]:
    """Run Basic Pitch on one melodic stem and keep raw melody-register candidates."""
    model_path = settings.basic_pitch_model_path
    if not model_path.is_file():
        raise AppError(
            "TRANSCRIPTION_MODEL_MISSING",
            "Basic Pitch 模型权重缺失。请运行 scripts\\setup.ps1 下载 models/basic_pitch/nmp.onnx 后重试。",
            details={"path": str(model_path)},
        )
    try:
        from basic_pitch import constants as bp_constants
        from basic_pitch.inference import predict
    except Exception as exc:
        raise AppError(
            "TRANSCRIPTION_DEPENDENCY_MISSING",
            "Basic Pitch / ONNX Runtime 依赖未安装完整，无法转录主旋律。",
        ) from exc
    if progress_callback:
        progress_callback(30)
    started = time.perf_counter()
    try:
        model_output, _midi, note_events = predict(
            Path(stem_path),
            model_or_model_path=model_path,
            onset_threshold=config.onset_threshold,
            frame_threshold=config.frame_threshold,
            minimum_note_length=config.min_note_ms,
            minimum_frequency=config.min_frequency,
            maximum_frequency=config.max_frequency,
            melodia_trick=True,
        )
    except Exception as exc:
        raise AppError(
            "TRANSCRIPTION_FAILED",
            f"主旋律转录执行失败（来源音轨 {stem_name}），未能生成有效的音符候选。",
        ) from exc
    elapsed = time.perf_counter() - started
    if progress_callback:
        progress_callback(75)
    annotations_fps = float(bp_constants.ANNOTATIONS_FPS)
    candidates: list[dict[str, Any]] = []
    stats = {
        "raw_events": len(note_events),
        "removed_short": 0,
        "removed_range": 0,
        "removed_low_confidence": 0,
        "removed_low_velocity": 0,
        "candidates": 0,
    }
    for start, end, pitch, amplitude, _bends in note_events:
        start = max(0.0, float(start))
        end = min(float(duration_sec), float(end))
        midi = int(pitch)
        duration = end - start
        amp = float(np.clip(amplitude, 0.0, 1.0))
        confidence = _candidate_confidence(
            model_output, start, max(start, end), midi, amp, annotations_fps
        )
        velocity = int(np.clip(round(amp * 127.0), 1, 127))
        if duration < config.min_duration_sec - 1e-9:
            stats["removed_short"] += 1
            continue
        if not (config.min_midi <= midi <= config.max_midi):
            stats["removed_range"] += 1
            continue
        if confidence < config.min_confidence:
            stats["removed_low_confidence"] += 1
            continue
        if velocity < config.min_velocity:
            stats["removed_low_velocity"] += 1
            continue
        candidates.append(
            {
                "start_sec": round(start, 6),
                "end_sec": round(end, 6),
                "midi": midi,
                "velocity": velocity,
                "confidence": round(confidence, 6),
                "amplitude": round(amp, 6),
                "source": "basic_pitch_onnx",
                "source_stem": stem_name,
            }
        )
    stats["candidates"] = len(candidates)
    return {
        "stem": stem_name,
        "label": STEM_LABELS.get(stem_name, stem_name),
        "notes": candidates,
        "stats": stats,
        "meta": {
            "model": "Basic Pitch ONNX nmp.onnx (melody candidate extraction)",
            "stem": f"stems/{stem_name}.wav",
            "inference_seconds": round(elapsed, 3),
            "thresholds": {
                "onset": config.onset_threshold,
                "frame": config.frame_threshold,
                "min_note_ms": config.min_note_ms,
                "min_confidence": config.min_confidence,
                "min_velocity": config.min_velocity,
                "midi_range": [config.min_midi, config.max_midi],
            },
        },
    }


def transcribe_melody_sources(
    settings: Settings,
    stem_paths: Mapping[str, Path],
    *,
    duration_sec: float,
    config: MelodyConfig = DEFAULT_MELODY_CONFIG,
    progress_callback: Optional[Callable[[int], None]] = None,
    stem_rms: Optional[Mapping[str, float]] = None,
) -> dict[str, Any]:
    """Transcribe every reasonably audible melodic stem (bass/drums excluded)."""
    sources: list[dict[str, Any]] = []
    excluded: dict[str, str] = {}
    rms_values: dict[str, float] = {}
    for name in config.source_stems:
        if name not in stem_paths:
            excluded[name] = "stem_missing"
            continue
        if stem_rms is not None and name in stem_rms:
            value = float(stem_rms[name])
        else:
            try:
                stem_sr, stem_audio = read_audio(stem_paths[name])
                value = float(rms(stem_audio)) if stem_sr == settings.sample_rate else 0.0
            except Exception:
                excluded[name] = "stem_unreadable"
                continue
        rms_values[name] = value
    max_rms = max(rms_values.values(), default=0.0)
    floor = max(config.absolute_rms_floor, config.relative_rms_floor * max_rms)
    eligible = [name for name in rms_values if rms_values[name] >= floor]
    if not eligible and max_rms >= config.absolute_rms_floor:
        # All melodic stems are quiet but not silent: keep the strongest one so a genuine
        # soft lead can still be attempted, and record why others were skipped.
        eligible = [max(rms_values, key=rms_values.get)]
    for name in rms_values:
        if name not in eligible:
            excluded[name] = f"rms_below_floor:{rms_values[name]:.6g}<{floor:.6g}"
    if not eligible:
        return {
            "sources": [],
            "excluded": excluded,
            "rms": rms_values,
            "rms_floor": floor,
            "warnings": [
                {
                    "code": "MELODIC_STEMS_SILENT",
                    "message": "未找到可转录的旋律音轨（人声、钢琴、吉他、其他伴奏均接近静音）。",
                    "details": {"rms": rms_values, "floor": floor},
                }
            ],
        }

    warnings: list[dict[str, Any]] = []
    for index, name in enumerate(eligible):
        base_progress = int(100 * index / len(eligible))
        span = 100 / len(eligible)

        def on_stem_progress(percent: int, *, _base=base_progress, _span=span) -> None:
            if progress_callback:
                progress_callback(int(max(0, min(100, _base + _span * percent / 100.0))))

        try:
            result = transcribe_melody_stem(
                settings,
                stem_paths[name],
                stem_name=name,
                duration_sec=duration_sec,
                config=config,
                progress_callback=on_stem_progress,
            )
        except AppError as exc:
            excluded[name] = f"transcription_failed:{exc.code}"
            warnings.append(
                {
                    "code": "MELODY_STEM_TRANSCRIPTION_FAILED",
                    "message": f"主旋律候选音轨 {name} 转录失败，已跳过该音轨继续尝试其他来源。",
                    "details": {"stem": name, "error_code": exc.code, "message": exc.message},
                }
            )
            continue
        result["stem"] = name
        result["label"] = STEM_LABELS.get(name, name)
        result["rms"] = round(float(rms_values[name]), 8)
        result["eligible"] = True
        sources.append(result)
    if progress_callback:
        progress_callback(100)
    # Preserve a stable candidate order (vocals first) regardless of skip/error handling.
    order = {name: index for index, name in enumerate(config.source_stems)}
    sources.sort(key=lambda item: order.get(item["stem"], 999))
    return {
        "sources": sources,
        "excluded": excluded,
        "rms": {k: round(v, 8) for k, v in rms_values.items()},
        "rms_floor": round(float(floor), 8),
        "warnings": warnings,
    }


def _lead_base_score(note: Mapping[str, Any], config: MelodyConfig) -> float:
    midi = int(note["midi"])
    duration = max(0.0, float(note["end_sec"]) - float(note["start_sec"]))
    # Upper-register weight is deliberately superlinear: the melody is normally the
    # sustained upper voice, while chord pads/arpeggios occupy the lower register.
    register_weight = 2.0 ** (((midi - 60) / 12.0) * config.register_exponent)
    if midi >= config.harmonic_penalty_midi:
        register_weight *= config.harmonic_penalty
    confidence = max(0.0, float(note.get("confidence", 0.0)))
    return confidence * (min(duration, 1.2) ** 0.65) * register_weight


def _coalesce_same_pitch_candidates(
    notes: Sequence[Mapping[str, Any]], config: MelodyConfig
) -> list[dict[str, Any]]:
    """Join Basic Pitch fragments of one sustained pitch before scoring lead paths.

    Basic Pitch often re-triggers a continuous sustain into several adjacent fragments.
    Treating each fragment as an independent reward makes many short accompaniment notes
    outscore one long melody note, so coalesce contiguous same-pitch fragments first.
    """
    ordered = sorted(
        (dict(note) for note in notes),
        key=lambda n: (float(n["start_sec"]), -float(n["end_sec"]), int(n["midi"])),
    )
    output: list[dict[str, Any]] = []
    last_for_pitch: dict[int, dict[str, Any]] = {}
    for note in ordered:
        midi = int(note["midi"])
        previous = last_for_pitch.get(midi)
        if previous is not None:
            gap = float(note["start_sec"]) - float(previous["end_sec"])
            combined = float(note["end_sec"]) - float(previous["start_sec"])
            if (
                -0.06 <= gap <= max(config.merge_gap_sec, 0.04)
                and combined <= config.merge_max_duration_sec
            ):
                previous["end_sec"] = round(max(float(previous["end_sec"]), float(note["end_sec"])), 6)
                previous["confidence"] = round(
                    max(float(previous.get("confidence", 0.0)), float(note.get("confidence", 0.0))), 6
                )
                previous["velocity"] = int(max(previous.get("velocity", 1), note.get("velocity", 1)))
                continue
        output.append(note)
        last_for_pitch[midi] = note
    return output


def _lead_path(notes: Sequence[Mapping[str, Any]], config: MelodyConfig) -> list[dict[str, Any]]:
    """Weighted-interval DP: one non-overlapping lead note sequence with continuity."""
    candidates = sorted(
        _coalesce_same_pitch_candidates(notes, config),
        key=lambda n: (float(n["start_sec"]), int(n["midi"]), -float(n["end_sec"])),
    )
    count = len(candidates)
    if count == 0:
        return []
    scores = [0.0] * count
    previous = [-1] * count
    bases = [_lead_base_score(note, config) for note in candidates]
    for j, note in enumerate(candidates):
        start_j = float(note["start_sec"])
        best_link = 0.0
        best_prev = -1
        for i in range(j):
            if float(candidates[i]["end_sec"]) > start_j + config.overlap_tolerance_sec:
                continue
            difference = abs(int(candidates[i]["midi"]) - int(note["midi"]))
            continuity = config.continuity_base - config.continuity_step_cost * min(difference, 12)
            if difference == 0:
                continuity += config.same_pitch_bonus
            linked = scores[i] + continuity
            if linked > best_link:
                best_link = linked
                best_prev = i
        scores[j] = bases[j] + best_link
        previous[j] = best_prev
    index = max(range(count), key=lambda i: scores[i])
    path: list[dict[str, Any]] = []
    while index >= 0:
        path.append(candidates[index])
        index = previous[index]
    path.reverse()
    return path


def _merge_and_enforce_monophony(
    path: Sequence[Mapping[str, Any]], config: MelodyConfig
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for source in path:
        note = dict(source)
        if merged:
            previous = merged[-1]
            gap = float(note["start_sec"]) - float(previous["end_sec"])
            combined = float(note["end_sec"]) - float(previous["start_sec"])
            if (
                int(previous["midi"]) == int(note["midi"])
                and -1e-6 <= gap <= config.merge_gap_sec
                and combined <= config.merge_max_duration_sec
            ):
                previous["end_sec"] = round(float(note["end_sec"]), 6)
                previous["confidence"] = round(
                    max(float(previous.get("confidence", 0.0)), float(note.get("confidence", 0.0))), 6
                )
                previous["velocity"] = int(max(previous.get("velocity", 1), note.get("velocity", 1)))
                continue
            if float(note["start_sec"]) < float(previous["end_sec"]) - 1e-6:
                cut = float(note["start_sec"]) - 0.004
                if cut - float(previous["start_sec"]) >= config.min_duration_sec:
                    previous["end_sec"] = round(cut, 6)
                else:
                    merged.pop()
        merged.append(note)
    return merged


def _map_melody_to_bass(
    path: Sequence[Mapping[str, Any]], config: MelodyConfig
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    low, high = int(config.bass_low_midi), int(config.bass_high_midi)
    center = float(config.bass_center_midi)
    midis = [int(note["midi"]) for note in path]
    if not midis:
        return [], {}
    shifts = [k for k in range(-84, 85, 12) if low <= min(midis) + k and max(midis) + k <= high]
    output: list[dict[str, Any]] = []
    folded = 0
    if shifts:
        global_shift = min(
            shifts,
            key=lambda k: (abs(median(midis) + k - center), abs(k)),
        )
        mapping_mode = "global_octave_shift"
        mapped_midis = [midi + global_shift for midi in midis]
        shifts_used = [global_shift] * len(midis)
    else:
        global_shift = None
        mapping_mode = "per_note_octave_fold"
        shifts_used = []
        mapped_midis = []
        for midi in midis:
            choices = [k for k in range(-96, 97, 12) if low <= midi + k <= high]
            shift = min(choices, key=lambda k: (abs(midi + k - center), abs(k))) if choices else 0
            mapped = max(low, min(high, midi + shift))
            shifts_used.append(shift)
            mapped_midis.append(mapped)
            folded += 1
    for index, (source, mapped_midi, shift) in enumerate(zip(path, mapped_midis, shifts_used)):
        note = dict(source)
        note["melody_source_midi"] = int(source["midi"])
        note["melody_source_stem"] = str(source.get("source_stem", ""))
        note["midi"] = int(mapped_midi)
        note["source"] = "MelodyBassArranger"
        note["role"] = "melody"
        note["rule"] = "lead_melody_octave_adaptation"
        note["velocity"] = int(max(62, min(118, int(source.get("velocity", 96)))))
        note["confidence"] = round(float(source.get("confidence", 0.0)), 6)
        note["melody_octave_shift"] = int(shift)
        note["arrangement_index"] = index
        output.append(note)
    mapping = {
        "mode": mapping_mode,
        "global_octave_shift_semitones": global_shift,
        "per_note_octave_folded": folded,
        "source_midi_low_high": [min(midis), max(midis)],
        "bass_midi_low_high": [min(mapped_midis), max(mapped_midis)],
        "target_register_midi": [low, high],
        "target_center_midi": center,
    }
    return output, mapping


def _chord_at(chords: Sequence[Mapping[str, Any]], at_sec: float) -> Optional[Mapping[str, Any]]:
    for chord in chords:
        if float(chord["start_sec"]) - 1e-6 <= at_sec < float(chord["end_sec"]) - 1e-6:
            return chord
    return None


def arrange_melody_as_bass(
    transcription: Mapping[str, Any],
    *,
    harmony: Mapping[str, Any],
    duration_sec: float,
    config: MelodyConfig = DEFAULT_MELODY_CONFIG,
) -> dict[str, Any]:
    """Pick the strongest lead path among transcribable stems, fold it to bass, and report."""
    sources = list(transcription.get("sources") or [])
    if not sources:
        raise AppError(
            "NO_MELODY_DETECTED",
            "未检测到可转录的主旋律：人声、钢琴、吉他与其他伴奏均接近静音，或没有任何旋律候选音。",
            stage="transcribing",
            details={"excluded": transcription.get("excluded"), "rms": transcription.get("rms")},
        )
    candidates_summary: list[dict[str, Any]] = []
    best: Optional[dict[str, Any]] = None
    best_score = -1.0
    for source in sources:
        path = _lead_path(source.get("notes") or [], config)
        score = sum(_lead_base_score(note, config) for note in path)
        summary = {
            "stem": source["stem"],
            "label": source.get("label", STEM_LABELS.get(source["stem"], source["stem"])),
            "rms": source.get("rms"),
            "candidate_count": int(source.get("stats", {}).get("candidates", len(source.get("notes") or []))),
            "raw_events": int(source.get("stats", {}).get("raw_events", 0)),
            "lead_path_notes": len(path),
            "lead_score": round(score, 4),
            "lead_register": [min((int(n["midi"]) for n in path), default=None), max((int(n["midi"]) for n in path), default=None)],
            "selected": False,
        }
        candidates_summary.append(summary)
        if path and score > best_score:
            best_score = score
            best = {"source": source, "path": path, "summary": summary}
    if best is None:
        raise AppError(
            "NO_MELODY_DETECTED",
            "Basic Pitch 没有从可用旋律音轨中检出可用的主旋律音符，无法改编为贝斯谱；可改用「分离音轨」或「改写为 Bass Version」。",
            stage="transcribing",
            details={
                "candidate_scores": candidates_summary,
                "excluded": transcription.get("excluded"),
            },
        )
    best["summary"]["selected"] = True
    path = _merge_and_enforce_monophony(best["path"], config)
    if not path:
        raise AppError("NO_MELODY_DETECTED", "主旋律候选经过合并/单音化后为空，无法生成贝斯改编。", stage="transcribing")
    notes, mapping = _map_melody_to_bass(path, config)
    chords = list(harmony.get("chords") or [])
    chord_context_ok = float(harmony.get("harmony_confidence") or 0.0) >= 0.5 and not bool(harmony.get("low_confidence", False))
    if chord_context_ok:
        for note in notes:
            chord = _chord_at(chords, float(note["start_sec"]))
            if chord is not None:
                note["chord_symbol"] = chord.get("symbol")
                note["chord_root"] = chord.get("root")
                note["chord_quality"] = chord.get("quality")
                note["chord_confidence"] = chord.get("confidence")
    source_stem = best["source"]["stem"]
    source_label = best["source"].get("label", STEM_LABELS.get(source_stem, source_stem))
    warnings: list[dict[str, Any]] = []
    warnings.append(
        {
            "code": "MELODY_BASS_ARRANGED",
            "message": (
                f"已将主旋律来源「{source_label} · {source_stem}」自动改编为贝斯线："
                f"{len(path)} 个主旋律音符映射到 {len(notes)} 个贝斯音符，"
                f"音区 {mapping['bass_midi_low_high'][0]}–{mapping['bass_midi_low_high'][1]} MIDI；"
                "自动提取的主旋律为初稿，需试听核对。"
            ),
            "details": {"source_stem": source_stem, **mapping, "lead_score": round(best_score, 4)},
        }
    )
    if mapping["mode"] == "per_note_octave_fold":
        warnings.append(
            {
                "code": "MELODY_OCTAVE_FOLDED",
                "message": "主旋律原始音域超出单一八度移调的贝斯音区，部分音符采用逐音八度折叠以保持可演奏；可能出现较大的音区跳变。",
                "details": {**mapping, "warning": "octave_fold"},
            }
        )
    warnings.extend(list(transcription.get("warnings") or []))
    meta = {
        "generator": "MelodyBassArranger",
        "generator_version": 1,
        "strategy": "upper_voice_weighted_interval_dp_then_global_octave_shift",
        "source_stem": source_stem,
        "source_label": source_label,
        "lead_score": round(best_score, 4),
        "candidate_scores": candidates_summary,
        "mapping": mapping,
        "note_count": len(notes),
        "source_melody_count": len(path),
        "output_octave_shift": mapping.get("global_octave_shift_semitones"),
        "target_register": [config.bass_low_midi, config.bass_high_midi],
        "note_selection": "basic_pitch_melody_register_candidates + weighted_interval_dp",
        "randomness": "none; deterministic",
        "chord_context": "attached" if chord_context_ok else "not_attached_low_harmony_confidence",
        "assumption": "Main melody is approximated by the sustained, high-register lead inferred from Basic Pitch candidates; this is not a separator or human-verified melody.",
    }
    melody_payload = {
        "version": 1,
        "format": "music2bass-melody-v1",
        "mode": "melody_bass",
        "source_stem": source_stem,
        "source_label": source_label,
        "duration_sec": round(float(duration_sec), 6),
        "candidate_scores": candidates_summary,
        "selected_notes": [
            {
                "start_sec": round(float(note["start_sec"]), 6),
                "end_sec": round(float(note["end_sec"]), 6),
                "midi": int(note["midi"]),
                "confidence": round(float(note.get("confidence", 0.0)), 6),
                "velocity": int(note.get("velocity", 96)),
            }
            for note in path
        ],
        "candidate_stats": {source["stem"]: source.get("stats", {}) for source in sources},
        "excluded": transcription.get("excluded", {}),
        "rms": transcription.get("rms", {}),
        "warnings": transcription.get("warnings", []),
    }
    arrangement_report = {
        "version": 1,
        "format": "music2bass-melody-bass-arrangement-v1",
        "strategy": meta["strategy"],
        "source_stem": source_stem,
        "source_label": source_label,
        "source_melody_count": len(path),
        "output_note_count": len(notes),
        "mapping": mapping,
        "notes": [
            {
                "start_sec": round(float(note["start_sec"]), 6),
                "end_sec": round(float(note["end_sec"]), 6),
                "midi": int(note["midi"]),
                "melody_source_midi": int(note["melody_source_midi"]),
                "chord_symbol": note.get("chord_symbol"),
                "melody_octave_shift": note.get("melody_octave_shift"),
            }
            for note in notes
        ],
        "candidate_scores": candidates_summary,
        "warnings": warnings,
    }
    return {
        "notes": notes,
        "warnings": warnings,
        "meta": meta,
        "melody": melody_payload,
        "arrangement": arrangement_report,
    }
