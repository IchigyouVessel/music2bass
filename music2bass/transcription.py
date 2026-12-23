from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import numpy as np

from .config import Settings
from .constants import note_name
from .errors import AppError


def _bass_register_suitability(midi: int) -> int:
    if 28 <= midi <= 43:  # E1..G2: the low bass register
        return 2
    if 44 <= midi <= 55:
        return 1
    return 0


def _midi_histogram(midis: Sequence[int]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for midi in sorted(set(int(m) for m in midis)):
        counts[note_name(midi)] = sum(1 for m in midis if int(m) == midi)
    return counts


def _monophonize(
    events: list[dict[str, Any]],
    *,
    min_duration_sec: float,
    onset_cluster_sec: float = 0.045,
    overlap_tolerance_sec: float = 0.02,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    warnings: list[dict[str, Any]] = []
    stats: dict[str, Any] = {
        "polyphonic_clusters": 0,
        "removed_polyphonic": 0,
        "overlap_trimmed": 0,
        "removed_overlap": 0,
    }
    sorted_events = sorted(
        events,
        key=lambda e: (
            e["start_sec"],
            -_bass_register_suitability(int(e["midi"])),
            -float(e["confidence"]),
            -(e["end_sec"] - e["start_sec"]),
            int(e["midi"]),
        ),
    )
    clusters: list[list[dict[str, Any]]] = []
    for event in sorted_events:
        if clusters and event["start_sec"] - clusters[-1][0]["start_sec"] <= onset_cluster_sec:
            clusters[-1].append(event)
        else:
            clusters.append([event])
    selected: list[dict[str, Any]] = []
    discarded_poly: list[dict[str, Any]] = []
    for cluster in clusters:
        if len(cluster) == 1:
            selected.append(cluster[0])
            continue
        ranked = sorted(
            cluster,
            key=lambda e: (
                _bass_register_suitability(int(e["midi"])),
                float(e["confidence"]),
                e["end_sec"] - e["start_sec"],
                -int(e["midi"]),
            ),
            reverse=True,
        )
        winner = ranked[0]
        selected.append(winner)
        stats["polyphonic_clusters"] += 1
        for loser in ranked[1:]:
            stats["removed_polyphonic"] += 1
            discarded_poly.append(
                {
                    "start_sec": round(loser["start_sec"], 4),
                    "end_sec": round(loser["end_sec"], 4),
                    "midi": int(loser["midi"]),
                    "note": note_name(int(loser["midi"])),
                    "confidence": round(float(loser["confidence"]), 4),
                    "kept_note": note_name(int(winner["midi"])),
                }
            )
    selected.sort(key=lambda e: (e["start_sec"], int(e["midi"])))
    if discarded_poly:
        warnings.append(
            {
                "code": "POLYPHONIC_NOTES_REMOVED",
                "message": (
                    f"在 {stats['polyphonic_clusters']} 处同拍/近同拍检测到多音，共舍弃 {stats['removed_polyphonic']} 个事件；"
                    "每处只保留一个最适合低音线的事件（优先低音区、置信度、时值）。"
                ),
                "details": {"count": len(discarded_poly), "discarded": discarded_poly[:50]},
            }
        )
    # Resolve tails that overlap the following onset by trimming only the earlier tail.
    resolved: list[dict[str, Any]] = []
    trimmed_details: list[dict[str, Any]] = []
    removed_overlap_details: list[dict[str, Any]] = []
    for event in selected:
        item = dict(event)
        if resolved and item["start_sec"] < resolved[-1]["end_sec"] - overlap_tolerance_sec:
            previous = resolved[-1]
            new_end = item["start_sec"] - 0.005
            if new_end - previous["start_sec"] >= min_duration_sec - 1e-9:
                trimmed_details.append(
                    {
                        "start_sec": round(previous["start_sec"], 4),
                        "midi": int(previous["midi"]),
                        "old_end_sec": round(previous["end_sec"], 4),
                        "new_end_sec": round(new_end, 4),
                        "next_start_sec": round(item["start_sec"], 4),
                    }
                )
                previous["end_sec"] = new_end
                stats["overlap_trimmed"] += 1
            else:
                resolved.pop()
                stats["removed_overlap"] += 1
                removed_overlap_details.append(
                    {
                        "start_sec": round(previous["start_sec"], 4),
                        "midi": int(previous["midi"]),
                        "note": note_name(int(previous["midi"])),
                        "reason": "too_short_after_overlap_trim",
                    }
                )
        resolved.append(item)
    if trimmed_details or removed_overlap_details:
        warnings.append(
            {
                "code": "OVERLAPPING_NOTES_RESOLVED",
                "message": (
                    f"重叠检测：收短 {stats['overlap_trimmed']} 个前音尾，移除 {stats['removed_overlap']} 个收短后过短的音，"
                    "目标保持单音贝斯线；明细已记录。"
                ),
                "details": {
                    "trimmed": trimmed_details[:50],
                    "removed": removed_overlap_details[:50],
                },
            }
        )
    return resolved, stats, warnings


def transcribe_bass_stem(
    settings: Settings,
    stem_path: Path,
    *,
    duration_sec: float,
    progress_callback: Optional[Callable[[int], None]] = None,
) -> dict[str, Any]:
    """Run the real Basic Pitch ONNX model on stems/bass.wav and post-process to a monophonic line."""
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
            "Basic Pitch / ONNX Runtime 依赖未安装完整，无法转录贝斯音轨。",
        ) from exc
    if progress_callback:
        progress_callback(63)
    started = time.perf_counter()
    try:
        model_output, _midi, note_events = predict(
            Path(stem_path),
            model_or_model_path=model_path,
            onset_threshold=settings.transcription_onset_threshold,
            frame_threshold=settings.transcription_frame_threshold,
            minimum_note_length=1.0,
            minimum_frequency=30.0,
            maximum_frequency=1000.0,
            melodia_trick=True,
        )
    except Exception as exc:
        raise AppError(
            "TRANSCRIPTION_FAILED",
            "Basic Pitch 转录执行失败，未能生成有效的音符事件。",
        ) from exc
    elapsed = time.perf_counter() - started
    if progress_callback:
        progress_callback(71)

    min_duration_sec = float(settings.transcription_min_note_ms) / 1000.0
    min_midi = int(settings.transcription_min_midi)
    max_midi = int(settings.transcription_max_midi)
    note_activation = np.asarray(model_output.get("note", np.zeros((0, 88))), dtype=np.float64)
    onset_activation = np.asarray(model_output.get("onset", np.zeros((0, 88))), dtype=np.float64)
    annotations_fps = float(bp_constants.ANNOTATIONS_FPS)

    raw_count = len(note_events)
    pre_filter_count = 0
    raw_candidates: list[dict[str, Any]] = []
    removed_short: list[dict[str, Any]] = []
    removed_low_confidence: list[dict[str, Any]] = []
    removed_low_velocity: list[dict[str, Any]] = []
    removed_range: list[dict[str, Any]] = []
    for start, end, pitch, amplitude, _bends in note_events:
        start = max(0.0, float(start))
        end = min(float(duration_sec), float(end))
        midi = int(pitch)
        duration = end - start
        amp = float(np.clip(amplitude, 0.0, 1.0))
        index = midi - 21
        if 0 <= index < note_activation.shape[1] and note_activation.size:
            f0 = max(0, int(math.floor(start * annotations_fps)))
            f1 = max(f0 + 1, min(note_activation.shape[0], int(math.ceil(end * annotations_fps))))
            note_mean = float(np.mean(note_activation[f0:f1, index])) if f1 > f0 else 0.0
            o0 = max(0, f0 - 1)
            o1 = max(o0 + 1, min(onset_activation.shape[0], f0 + 3))
            onset_peak = float(np.max(onset_activation[o0:o1, index])) if onset_activation.size else 0.0
            confidence = float(np.clip(0.6 * note_mean + 0.4 * onset_peak, 0.0, 1.0))
        else:
            confidence = amp
        velocity = int(np.clip(round(amp * 127.0), 1, 127))
        item = {
            "start_sec": round(start, 6),
            "end_sec": round(end, 6),
            "midi": midi,
            "velocity": velocity,
            "confidence": round(confidence, 6),
            "source": "basic_pitch_onnx",
            "_amplitude": amp,
        }
        pre_filter_count += 1
        if not (min_midi <= midi <= max_midi):
            removed_range.append(
                {
                    "start_sec": round(start, 4),
                    "midi": midi,
                    "note": note_name(midi),
                    "confidence": round(confidence, 4),
                }
            )
            continue
        if confidence < settings.transcription_min_confidence:
            removed_low_confidence.append(
                {"start_sec": round(start, 4), "midi": midi, "confidence": round(confidence, 4)}
            )
            continue
        if velocity < settings.transcription_min_velocity:
            removed_low_velocity.append(
                {"start_sec": round(start, 4), "midi": midi, "velocity": velocity}
            )
            continue
        if duration < min_duration_sec - 1e-9:
            removed_short.append(
                {"start_sec": round(start, 4), "end_sec": round(end, 4), "midi": midi, "duration_sec": round(duration, 4)}
            )
            continue
        raw_candidates.append(item)

    resolved, mono_stats, mono_warnings = _monophonize(
        raw_candidates, min_duration_sec=min_duration_sec
    )
    notes: list[dict[str, Any]] = []
    for item in resolved:
        item = dict(item)
        item.pop("_amplitude", None)
        item["start_sec"] = round(float(item["start_sec"]), 6)
        item["end_sec"] = round(float(item["end_sec"]), 6)
        notes.append(item)

    warnings: list[dict[str, Any]] = []
    non_overlap_removed = (
        len(removed_short) + len(removed_low_confidence) + len(removed_low_velocity) + len(removed_range)
    )
    if non_overlap_removed:
        warnings.append(
            {
                "code": "TRANSCRIPTION_FILTERED",
                "message": (
                    f"转录过滤：极短/噪声触发 {len(removed_short)} 个、低置信 {len(removed_low_confidence)} 个、"
                    f"低力度 {len(removed_low_velocity)} 个、超四弦范围 {len(removed_range)} 个；各阈值可配置，明细已记录。"
                ),
                "details": {
                    "removed_short": len(removed_short),
                    "removed_low_confidence": len(removed_low_confidence),
                    "removed_low_velocity": len(removed_low_velocity),
                    "removed_out_of_range": len(removed_range),
                    "thresholds": {
                        "min_note_ms": settings.transcription_min_note_ms,
                        "min_confidence": settings.transcription_min_confidence,
                        "min_velocity": settings.transcription_min_velocity,
                        "midi_range": [min_midi, max_midi],
                    },
                },
            }
        )
    if removed_range:
        warnings.append(
            {
                "code": "OUT_OF_RANGE_TRANSCRIPTION_EVENTS",
                "message": (
                    f"Basic Pitch 检出 {len(removed_range)} 个超出四弦贝斯 E1–G4 范围的音，已从原贝斯目标事件中剔除；"
                    "这些音未计入谱面。"
                ),
                "details": {
                    "count": len(removed_range),
                    "note_counts": _midi_histogram([x["midi"] for x in removed_range]),
                    "examples": removed_range[:30],
                },
            }
        )
    warnings.extend(mono_warnings)
    filtering = {
        "raw_note_events": raw_count,
        "post_filter_candidates_before_monophony": pre_filter_count,
        "removed_short": len(removed_short),
        "removed_low_confidence": len(removed_low_confidence),
        "removed_low_velocity": len(removed_low_velocity),
        "removed_out_of_range": len(removed_range),
        **mono_stats,
        "notes_out": len(notes),
        "thresholds": {
            "onset_threshold": settings.transcription_onset_threshold,
            "frame_threshold": settings.transcription_frame_threshold,
            "min_note_ms": settings.transcription_min_note_ms,
            "min_confidence": settings.transcription_min_confidence,
            "min_velocity": settings.transcription_min_velocity,
            "min_midi": min_midi,
            "max_midi": max_midi,
            "onset_cluster_sec": 0.045,
            "overlap_tolerance_sec": 0.02,
        },
        "details": {
            "removed_short": removed_short[:50],
            "removed_low_confidence": removed_low_confidence[:50],
            "removed_low_velocity": removed_low_velocity[:50],
            "removed_out_of_range_examples": removed_range[:50],
        },
    }
    meta = {
        "model": "Basic Pitch (Spotify, ICASSP 2022 ONNX nmp.onnx)",
        "model_path": "models/basic_pitch/nmp.onnx",
        "runtime": "onnxruntime CPUExecutionProvider",
        "inference_seconds": round(elapsed, 3),
        "stem": "stems/bass.wav",
        "target_polyphony": "monophonic",
        "filters": filtering,
    }
    if not notes:
        raise AppError(
            "NO_BASS_DETECTED",
            "未检测到可记谱的贝斯音符（NO_BASS_DETECTED）。建议改用「主旋律改成贝斯」提取主旋律改编，或改用「改写为 Bass Version」模式生成新的贝斯线；"
            "本次任务不会输出空谱，也不会宣称成功。",
            details={"filtering": filtering, "model": meta},
        )
    return {
        "notes": notes,
        "warnings": warnings,
        "filtering": filtering,
        "meta": meta,
    }
