from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Optional, Sequence

import librosa
import numpy as np

from .constants import NOTE_NAMES
from .errors import AppError


@dataclass(frozen=True)
class HarmonyConfig:
    sample_rate: int = 22050
    hop_length: int = 512
    time_signature_numerator: int = 4
    time_signature_denominator: int = 4
    harmony_confidence_threshold: float = 0.5
    key_confidence_threshold: float = 0.45
    viterbi_stay_bonus: float = 0.085
    beat_start_bpm: float = 110.0


DEFAULT_HARMONY_CONFIG = HarmonyConfig()

MAJOR_PROFILE = np.array(
    [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88],
    dtype=np.float64,
)
MINOR_PROFILE = np.array(
    [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17],
    dtype=np.float64,
)


def _triad_template(root_pc: int, quality: str) -> np.ndarray:
    vector = np.zeros(12, dtype=np.float64)
    vector[root_pc % 12] = 1.0
    vector[(root_pc + (4 if quality == "major" else 3)) % 12] = 0.85
    vector[(root_pc + 7) % 12] = 0.9
    return vector / np.linalg.norm(vector)


CHORD_STATES: list[tuple[int, str]] = [
    (root, quality) for root in range(12) for quality in ("major", "minor")
]
CHORD_TEMPLATES = np.stack([_triad_template(root, quality) for root, quality in CHORD_STATES])


def _normalise(vector: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vector))
    if norm < 1e-12:
        return np.zeros(12, dtype=np.float64)
    return vector / norm


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(_normalise(a), _normalise(b)))


def _confidence_from_scores(best_cos: float, margin: float) -> float:
    core = max(0.0, min(1.0, (best_cos - 0.35) / 0.55))
    margin_factor = max(0.0, min(1.0, margin / 0.18))
    return round(max(0.0, min(1.0, 0.8 * core + 0.2 * margin_factor)), 6)


def estimate_key(chroma_mean: np.ndarray) -> dict[str, Any]:
    chroma = np.asarray(chroma_mean, dtype=np.float64)
    chroma = _normalise(chroma)
    candidates: list[dict[str, Any]] = []
    for tonic in range(12):
        rolled = np.roll(chroma, -tonic)
        for mode, profile in (("major", MAJOR_PROFILE), ("minor", MINOR_PROFILE)):
            corr = float(np.corrcoef(rolled, profile)[0, 1]) if np.std(rolled) > 1e-12 else 0.0
            if not math.isfinite(corr):
                corr = 0.0
            candidates.append({"tonic_pc": tonic, "mode": mode, "correlation": corr})
    candidates.sort(
        key=lambda c: (-c["correlation"], c["tonic_pc"], 0 if c["mode"] == "major" else 1)
    )
    best = candidates[0]
    second = candidates[1]
    confidence = max(0.0, min(1.0, (best["correlation"] - 0.20) / 0.65))
    margin = float(best["correlation"] - second["correlation"])
    tonic_name = NOTE_NAMES[best["tonic_pc"]]
    return {
        "tonic": tonic_name,
        "tonic_pc": int(best["tonic_pc"]),
        "mode": best["mode"],
        "label": f"{tonic_name} {best['mode']}",
        "confidence": round(confidence, 6),
        "profile_correlation": round(float(best["correlation"]), 6),
        "runner_up": {
            "label": f"{NOTE_NAMES[second['tonic_pc']]} {second['mode']}",
            "correlation": round(float(second["correlation"]), 6),
        },
        "margin": round(margin, 6),
    }


def _key_is_reliable(key: dict[str, Any], threshold: float) -> bool:
    return (
        float(key.get("confidence", 0.0)) >= threshold
        and float(key.get("profile_correlation", 0.0)) >= 0.45
        and float(key.get("margin", 0.0)) >= 0.015
    )


def _slot_chord_scores(
    chroma: np.ndarray,
    frame_times: np.ndarray,
    start_sec: float,
    end_sec: float,
) -> tuple[np.ndarray, float, float]:
    frame_indices = np.where((frame_times >= start_sec) & (frame_times < end_sec))[0]
    if frame_indices.size == 0:
        # Nearest frame for ultra-short windows.
        index = int(np.argmin(np.abs(frame_times - 0.5 * (start_sec + end_sec))))
        frame_indices = np.array([index])
    mean_chroma = np.mean(chroma[:, frame_indices], axis=1).astype(np.float64)
    norm = float(np.linalg.norm(mean_chroma))
    if norm < 1e-8:
        scores = np.zeros(len(CHORD_STATES), dtype=np.float64)
        return scores, 0.0, 0.0
    scores = CHORD_TEMPLATES @ (mean_chroma / norm)
    order = np.argsort(-scores)
    best = float(scores[order[0]])
    second = float(scores[order[1]])
    return scores, best, best - second


def _viterbi_chords(emissions: np.ndarray, stay_bonus: float) -> list[int]:
    """Viterbi over triad states; emission is cosine similarity."""
    n_slots, n_states = emissions.shape
    dp = np.empty((n_slots, n_states), dtype=np.float64)
    back = np.zeros((n_slots, n_states), dtype=np.int32)
    dp[0] = emissions[0]
    for i in range(1, n_slots):
        for s in range(n_states):
            stay = dp[i - 1, s] + stay_bonus
            other = dp[i - 1].copy()
            other[s] = -np.inf
            other_best = int(np.argmax(other))
            if stay >= dp[i - 1, other_best]:
                dp[i, s] = stay + emissions[i, s]
                back[i, s] = s
            else:
                dp[i, s] = dp[i - 1, other_best] + emissions[i, s]
                back[i, s] = other_best
    state = int(np.argmax(dp[-1]))
    path = [state]
    for i in range(n_slots - 1, 0, -1):
        state = int(back[i, state])
        path.append(state)
    path.reverse()
    return path


def resolve_harmony_policy(
    *,
    raw_slots: Sequence[dict[str, Any]],
    chords: Sequence[dict[str, Any]],
    key: dict[str, Any],
    bar_ranges: Sequence[tuple[float, float]],
    first_downbeat_sec: float,
    duration_sec: float,
    harmony_threshold: float,
    key_threshold: float,
) -> dict[str, Any]:
    """Apply confidence policy: normal, conservative tonic fallback, or explicit failure."""
    total_duration = sum(max(0.0, s["end_sec"] - s["start_sec"]) for s in raw_slots)
    harmony_confidence = (
        sum(s["confidence"] * max(0.0, s["end_sec"] - s["start_sec"]) for s in raw_slots)
        / total_duration
        if total_duration > 0
        else 0.0
    )
    key_conf = float(key.get("confidence", 0.0))
    key_ok = _key_is_reliable(key, key_threshold)
    warnings: list[dict[str, Any]] = []
    low_confidence = harmony_confidence < harmony_threshold
    if not low_confidence:
        return {
            "chords": [dict(c) for c in chords],
            "harmony_confidence": round(harmony_confidence, 6),
            "key_confidence": round(key_conf, 6),
            "conservative_mode": False,
            "low_confidence": False,
            "warnings": warnings,
        }
    if not key_ok:
        raise AppError(
            "HARMONY_UNRELIABLE",
            "无法可靠识别和弦或调性，已停止生成，避免把无依据的低音线宣称为和声正确。"
            "可改用「分离音轨」模式，或换用伴奏与和声更清晰的音频。",
            details={
                "harmony_confidence": round(harmony_confidence, 6),
                "harmony_threshold": harmony_threshold,
                "key": key,
                "key_confidence_threshold": key_threshold,
            },
        )
    warnings.append(
        {
            "code": "LOW_HARMONY_CONFIDENCE",
            "message": (
                f"和弦模板平均置信度仅 {harmony_confidence:.2f}（阈值 {harmony_threshold:.2f}）。"
                f"已退化为保守路径：按调性中心 {key['label']} 的每小节主和弦根音/五度生成，"
                "不声称逐小节和弦识别准确。"
            ),
            "details": {
                "harmony_confidence": round(harmony_confidence, 6),
                "threshold": harmony_threshold,
                "key": key["label"],
            },
        }
    )
    symbol = f"{key['tonic']}{'m' if key['mode'] == 'minor' else ''}"
    conservative_chords: list[dict[str, Any]] = []
    for start, end in bar_ranges:
        clipped_start = max(0.0, float(start))
        clipped_end = min(float(duration_sec), float(end))
        if clipped_end - clipped_start <= 0.01:
            continue
        conservative_chords.append(
            {
                "start_sec": round(clipped_start, 6),
                "end_sec": round(clipped_end, 6),
                "root": key["tonic"],
                "root_pc": int(key["tonic_pc"]),
                "quality": key["mode"],
                "symbol": symbol,
                "confidence": round(key_conf, 6),
                "conservative": True,
                "template": "key_tonic_conservative_fallback",
            }
        )
    if not conservative_chords:
        raise AppError("HARMONY_UNRELIABLE", "没有可用于保守低音线的完整小节。")
    return {
        "chords": conservative_chords,
        "harmony_confidence": round(harmony_confidence, 6),
        "key_confidence": round(key_conf, 6),
        "conservative_mode": True,
        "low_confidence": True,
        "warnings": warnings,
    }


class HarmonyAnalyzer:
    def __init__(self, config: HarmonyConfig = DEFAULT_HARMONY_CONFIG) -> None:
        self.config = config

    def analyze(
        self,
        audio: np.ndarray,
        *,
        sample_rate: int,
        duration_sec: Optional[float] = None,
        chord_audio: Optional[np.ndarray] = None,
        chord_sample_rate: Optional[int] = None,
    ) -> dict[str, Any]:
        cfg = self.config
        sr = cfg.sample_rate
        arr = np.asarray(audio, dtype=np.float32)
        if arr.ndim == 2:
            y = arr.mean(axis=1)
        elif arr.ndim == 1:
            y = arr
        else:
            raise AppError("HARMONY_UNRELIABLE", "无法读取伴奏波形。")
        if int(sample_rate) != sr:
            y = librosa.resample(y, orig_sr=int(sample_rate), target_sr=sr, res_type="soxr_hq")
        y = np.ascontiguousarray(y, dtype=np.float32)
        duration = float(duration_sec) if duration_sec is not None else len(y) / sr
        duration = min(duration, len(y) / sr)
        if duration < 1.0 or float(np.sqrt(np.mean(np.square(y, dtype=np.float64)))) < 1e-5:
            raise AppError("HARMONY_UNRELIABLE", "伴奏过短或为静音，无法识别节拍、和弦与调性。")
        # Beat tracking uses the complete original mix (including drums/old bass), while
        # harmony chroma can come from the separated non-bass harmonic stems. Removing the
        # old bass and drums avoids biasing chord/quality estimates toward the bass line
        # that is about to be replaced.
        chroma_y = y
        chroma_source = "original_mix_fallback" if chord_audio is not None else "original_mix"
        if chord_audio is not None:
            try:
                chord_arr = np.asarray(chord_audio, dtype=np.float32)
                if chord_arr.ndim == 2:
                    chord_y = chord_arr.mean(axis=1)
                elif chord_arr.ndim == 1:
                    chord_y = chord_arr
                else:
                    raise ValueError("invalid chord audio dimensions")
                chord_y = np.ascontiguousarray(chord_y, dtype=np.float32)
                c_sr = int(chord_sample_rate or sample_rate)
                if c_sr != sr:
                    chord_y = librosa.resample(chord_y, orig_sr=c_sr, target_sr=sr, res_type="soxr_hq")
                chord_y = chord_y[: len(y)]
                if (
                    chord_y.size >= int(0.5 * sr)
                    and float(np.sqrt(np.mean(np.square(chord_y, dtype=np.float64)))) >= 1e-5
                ):
                    chroma_y = np.ascontiguousarray(chord_y, dtype=np.float32)
                    chroma_source = "non_bass_harmonic_stems"
            except Exception:
                chroma_y = y
                chroma_source = "original_mix_fallback"
        hop = cfg.hop_length
        warnings: list[dict[str, Any]] = []
        assumptions = [
            "采用单一恒定整数 BPM 与单一 4/4 拍号；不处理变速、变拍或自由速度。",
            "BPM 来自 librosa.beat.beat_track 跟踪后的线性回归，并四舍五入为整数以匹配 Guitar Pro 速度。",
            "首拍来自拍点回归线截距；下拍相位由 onset 强拍重音与拍同步 chroma 和声变化联合评分决定。",
            "和弦由 librosa chroma_cqt、24 个大/小三和弦模板、半小节（2 拍）时窗与 Viterbi 平滑识别。",
            "低置信度时仅当调性中心可靠才退化为调性主和弦的保守根音/五度；否则任务失败。",
        ]
        if chroma_source == "non_bass_harmonic_stems":
            assumptions.append(
                "和弦/调性色度来自分离后的非贝斯、非鼓谐波 stem 混合；节拍与下拍重音仍来自完整原曲混音。"
            )
        try:
            chroma = librosa.feature.chroma_cqt(y=chroma_y, sr=sr, hop_length=hop)
            chroma = np.asarray(chroma, dtype=np.float64)
            frame_times = librosa.frames_to_time(np.arange(chroma.shape[1]), sr=sr, hop_length=hop)
            chroma_mean = np.mean(chroma[:, frame_times < duration], axis=1)
        except Exception as exc:
            raise AppError("HARMONY_UNRELIABLE", "色度特征提取失败，无法进行和声分析。") from exc
        key = estimate_key(chroma_mean)

        try:
            onset_env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
            tempo_raw, beat_frames = librosa.beat.beat_track(
                onset_envelope=onset_env,
                sr=sr,
                hop_length=hop,
                start_bpm=cfg.beat_start_bpm,
                trim=False,
                units="frames",
            )
            beat_frames = np.asarray(beat_frames, dtype=int)
            beat_times_tracked = librosa.frames_to_time(beat_frames, sr=sr, hop_length=hop)
        except Exception as exc:
            raise AppError("HARMONY_UNRELIABLE", "节拍跟踪失败，无法确定原曲拍点。") from exc
        beat_times_tracked = beat_times_tracked[beat_times_tracked < duration - 0.02]
        if len(beat_times_tracked) < 4:
            raise AppError(
                "HARMONY_UNRELIABLE",
                "可用的节拍点太少，无法可靠确定恒定 BPM、下拍与和弦时值。",
                details={"beat_count": int(len(beat_times_tracked))},
            )
        indices = np.arange(len(beat_times_tracked), dtype=np.float64)
        slope, intercept = np.polyfit(indices, beat_times_tracked, 1)
        if not math.isfinite(slope) or slope <= 0:
            raise AppError("HARMONY_UNRELIABLE", "节拍间隔无效，无法拟合恒定速度网格。")
        bpm_raw = 60.0 / float(slope)
        if not (45.0 <= bpm_raw <= 220.0):
            raise AppError(
                "HARMONY_UNRELIABLE",
                f"检测到的速度约 {bpm_raw:.1f} BPM，超出可可靠排谱的 45–220 BPM 范围。",
                details={"bpm_raw_fit": round(bpm_raw, 4)},
            )
        bpm = int(round(bpm_raw))
        period = 60.0 / bpm
        fit_start = max(0.0, float(intercept))
        # Align the fitted grid to the first tracked beat if rounding puts it slightly off.
        if beat_times_tracked[0] - fit_start > 1.5 * period:
            fit_start = float(beat_times_tracked[0])
        onset_times = librosa.frames_to_time(np.arange(len(onset_env)), sr=sr, hop_length=hop)
        num = cfg.time_signature_numerator
        bar_period = period * num
        beat_count_fit = int(math.floor((duration - fit_start) / period + 1e-9)) + 1
        fitted_beat_times = fit_start + np.arange(max(1, beat_count_fit)) * period
        fitted_beat_times = fitted_beat_times[fitted_beat_times < duration]
        # Inter-beat segment chroma (not centered windows): comparing the segment after a
        # beat with the segment before it sharpens true chord-boundary changes and avoids
        # mistaking "chroma became purer within the same chord" for a downbeat.
        sync_chroma: list[np.ndarray] = []
        segment_bounds: list[tuple[float, float]] = [
            (max(0.0, fit_start - period), fit_start)
        ]
        for k in range(len(fitted_beat_times)):
            left = float(fitted_beat_times[k])
            right = float(fitted_beat_times[k + 1]) if k + 1 < len(fitted_beat_times) else min(duration, left + period)
            segment_bounds.append((left, right))
        for left, right in segment_bounds:
            center = 0.5 * (left + right)
            if right <= left + 1e-6:
                right = min(duration, left + 0.1)
            frame_idx = np.where((frame_times >= left) & (frame_times < right))[0]
            if frame_idx.size == 0:
                frame_idx = np.array([int(np.argmin(np.abs(frame_times - center)))])
            sync_chroma.append(_normalise(np.mean(chroma[:, frame_idx], axis=1)))
        beat_accents = np.interp(fitted_beat_times, onset_times, onset_env)
        phase_raw_scores: list[float] = []
        phase_details: list[dict[str, float]] = []
        for phase in range(num):
            down_idx = np.arange(phase, len(fitted_beat_times), num)
            if down_idx.size == 0:
                phase_raw_scores.append(-1e9)
                phase_details.append({})
                continue
            accent_score = float(np.mean(beat_accents[down_idx]))
            changes = []
            for beat_idx in down_idx:
                current = sync_chroma[int(beat_idx) + 1]
                previous = sync_chroma[int(beat_idx)]
                if np.linalg.norm(current) < 1e-9 or np.linalg.norm(previous) < 1e-9:
                    changes.append(0.0)
                else:
                    changes.append(1.0 - float(np.dot(current, previous)))
            harmonic_score = float(np.mean(changes)) if changes else 0.0
            phase_raw_scores.append(accent_score + 5.0 * harmonic_score)
            phase_details.append(
                {
                    "onset_accent_mean": round(accent_score, 6),
                    "chroma_change_mean": round(harmonic_score, 6),
                    "combined": round(accent_score + 5.0 * harmonic_score, 6),
                }
            )
        phase = int(np.argmax(phase_raw_scores))
        grid_start = fit_start + phase * period
        phase_scores = [
            round(float(value), 6) if value > -1e8 else -1e9 for value in phase_raw_scores
        ]
        beat_count = int(math.floor((duration - grid_start) / period + 1e-9)) + 1
        beat_times = [round(grid_start + i * period, 6) for i in range(max(0, beat_count))]
        beat_times = [t for t in beat_times if 0.0 <= t < duration]
        if len(beat_times) < 4:
            raise AppError("HARMONY_UNRELIABLE", "恒定速度网格中的拍点不足。")
        downbeats = [beat_times[i] for i in range(0, len(beat_times), num)]
        if not downbeats:
            raise AppError("HARMONY_UNRELIABLE", "无法确定下拍。")
        bar_ranges: list[tuple[float, float]] = []
        for i, bar_start in enumerate(downbeats):
            next_start = downbeats[i + 1] if i + 1 < len(downbeats) else bar_start + bar_period
            bar_ranges.append((bar_start, next_start))

        # Chord slots: half-bars for even 4/4-like bars, whole bars otherwise; include pre-roll.
        slots: list[tuple[float, float]] = []
        first_downbeat = downbeats[0]
        if first_downbeat > 0.02:
            slots.append((0.0, min(first_downbeat, duration)))
        for bar_start, bar_end in bar_ranges:
            clipped_start = max(0.0, bar_start)
            clipped_end = min(duration, bar_end)
            if clipped_end - clipped_start <= 0.02:
                continue
            if num >= 4 and num % 2 == 0:
                mid = bar_start + (bar_end - bar_start) / 2.0
                if clipped_start < mid < clipped_end:
                    slots.append((clipped_start, mid))
                    slots.append((mid, clipped_end))
                else:
                    slots.append((clipped_start, clipped_end))
            else:
                slots.append((clipped_start, clipped_end))
        if not slots:
            raise AppError("HARMONY_UNRELIABLE", "没有可用于和弦识别的音频时窗。")

        emissions = np.zeros((len(slots), len(CHORD_STATES)), dtype=np.float64)
        slot_scores: list[tuple[float, float]] = []
        slot_confidences: list[float] = []
        for i, (start, end) in enumerate(slots):
            scores, best, margin = _slot_chord_scores(chroma, frame_times, start, end)
            emissions[i] = scores
            slot_scores.append((best, margin))
            slot_confidences.append(_confidence_from_scores(best, margin))
        # Gentle key-aware prior: favour triads whose root/third/fifth belong to the
        # estimated key, weighted by key confidence. This reduces spurious out-of-key
        # chord switches in noisy mixes without forcing every bar to the tonic.
        key_scale_steps = (0, 2, 4, 5, 7, 9, 11) if key["mode"] == "major" else (0, 2, 3, 5, 7, 8, 10)
        key_pcs = {(int(key["tonic_pc"]) + step) % 12 for step in key_scale_steps}
        key_strength = max(0.0, min(1.0, float(key.get("confidence", 0.0))))
        key_prior = np.zeros(len(CHORD_STATES), dtype=np.float64)
        for state_index, (state_root, state_quality) in enumerate(CHORD_STATES):
            third = (state_root + (4 if state_quality == "major" else 3)) % 12
            fifth = (state_root + 7) % 12
            diatonic = (
                0.035 * float(state_root in key_pcs)
                + 0.015 * float(third in key_pcs)
                + 0.015 * float(fifth in key_pcs)
            )
            key_prior[state_index] = diatonic * key_strength
        if key_strength > 0.0:
            emissions = emissions + key_prior[None, :]
        path = _viterbi_chords(emissions, cfg.viterbi_stay_bonus)

        merged: list[dict[str, Any]] = []
        for i, (start, end) in enumerate(slots):
            root_pc, quality = CHORD_STATES[path[i]]
            root = NOTE_NAMES[root_pc]
            symbol = f"{root}{'m' if quality == 'minor' else ''}"
            conf = slot_confidences[i]
            if (
                merged
                and merged[-1]["root_pc"] == root_pc
                and merged[-1]["quality"] == quality
                and abs(merged[-1]["end_sec"] - start) < 1e-4
            ):
                previous = merged[-1]
                old_dur = previous["end_sec"] - previous["start_sec"]
                new_dur = end - start
                previous["confidence"] = round(
                    (previous["confidence"] * old_dur + conf * new_dur) / (old_dur + new_dur), 6
                )
                previous["end_sec"] = round(end, 6)
            else:
                merged.append(
                    {
                        "start_sec": round(start, 6),
                        "end_sec": round(end, 6),
                        "root": root,
                        "root_pc": int(root_pc),
                        "quality": quality,
                        "symbol": symbol,
                        "confidence": round(conf, 6),
                        "conservative": False,
                        "template": f"{quality}_triad",
                    }
                )
        raw_slots = [
            {"start_sec": start, "end_sec": end, "confidence": slot_confidences[i]}
            for i, (start, end) in enumerate(slots)
        ]
        policy = resolve_harmony_policy(
            raw_slots=raw_slots,
            chords=merged,
            key=key,
            bar_ranges=bar_ranges,
            first_downbeat_sec=first_downbeat,
            duration_sec=duration,
            harmony_threshold=cfg.harmony_confidence_threshold,
            key_threshold=cfg.key_confidence_threshold,
        )
        warnings.extend(policy["warnings"])
        warnings.append(
            {
                "code": "CONSTANT_TEMPO_TIME_ASSUMED",
                "message": "自动和声分析假设全曲为单一恒定 BPM 与单一 4/4 拍号，未检测变速或变拍；如分析不准，可仅重新排谱或换用更清晰的伴奏。",
                "details": {
                    "bpm": bpm,
                    "bpm_raw_fit": round(bpm_raw, 4),
                    "time_signature": f"{num}/{cfg.time_signature_denominator}",
                },
            }
        )
        if abs(bpm_raw - bpm) >= 0.08:
            warnings.append(
                {
                    "code": "BPM_ROUNDED_TO_INTEGER",
                    "message": f"节拍回归估计为 {bpm_raw:.2f} BPM，已取整为 {bpm} BPM 以保持 Guitar Pro 谱面速度一致；长曲可能产生轻微网格漂移。",
                    "details": {"bpm_raw_fit": round(bpm_raw, 4), "bpm": bpm},
                }
            )
        return {
            "version": 1,
            "format": "music2bass-harmony-v1",
            "bpm": int(bpm),
            "bpm_raw_fit": round(float(bpm_raw), 4),
            "bpm_source": "librosa.beat.beat_track + least-squares beat fit; rounded to integer",
            "beat_period_sec": round(period, 6),
            "first_beat_sec": round(grid_start, 6),
            "first_downbeat_sec": round(first_downbeat, 6),
            "downbeat_phase": phase,
            "downbeat_phase_scores": [round(v, 4) for v in phase_scores],
            "downbeat_phase_details": phase_details,
            "time_signature": f"{num}/{cfg.time_signature_denominator}",
            "time_signature_numerator": num,
            "time_signature_denominator": cfg.time_signature_denominator,
            "beat_times_sec": beat_times,
            "downbeat_times_sec": [round(t, 6) for t in downbeats],
            "bar_ranges_sec": [[round(a, 6), round(b, 6)] for a, b in bar_ranges],
            "key": key,
            "key_estimate": key["label"],
            "chords": policy["chords"],
            "harmony_confidence": policy["harmony_confidence"],
            "key_confidence": policy["key_confidence"],
            "conservative_mode": policy["conservative_mode"],
            "low_confidence": policy["low_confidence"],
            "thresholds": {
                "harmony_confidence": cfg.harmony_confidence_threshold,
                "key_confidence": cfg.key_confidence_threshold,
            },
            "assumptions": assumptions,
            "analysis": {
                "chroma": "librosa.feature.chroma_cqt",
                "chroma_source": chroma_source,
                "chroma_source_fallback": "original_mix" if chroma_source == "original_mix_fallback" else None,
                "chord_templates": "24 major/minor triads, weights root=1.0 third=0.85 fifth=0.9",
                "key_prior": "diatonic triad root/third/fifth prior weighted by key confidence",
                "slot_granularity": "half-bar for even >=4 numerator, otherwise whole bar; plus leading pre-roll",
                "smoothing": f"Viterbi, stay bonus {cfg.viterbi_stay_bonus}",
                "bpm_estimator_tempo": float(np.atleast_1d(tempo_raw)[0]),
                "sampled_slots": len(slots),
            },
            "warnings": warnings,
        }
