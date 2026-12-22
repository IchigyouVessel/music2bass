from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np
from scipy import signal

from .audio import peak, rms, _to_stereo
from .errors import AppError


@dataclass(frozen=True)
class SynthConfig:
    sample_rate: int = 44100
    attack_sec: float = 0.008
    decay_sec: float = 0.09
    sustain_level: float = 0.66
    release_sec: float = 0.055
    harmonic_weights: tuple[float, ...] = (1.0, 0.34, 0.17, 0.08)
    drive: float = 1.7
    lowpass_hz: float = 1700.0
    normalize_peak: float = 0.65
    velocity_curve: float = 1.15


DEFAULT_SYNTH_CONFIG = SynthConfig()


def _midi_hz(midi: int) -> float:
    return 440.0 * (2.0 ** ((float(midi) - 69.0) / 12.0))


def render_bassline(
    events: Sequence[dict[str, Any]],
    duration_sec: float,
    config: SynthConfig = DEFAULT_SYNTH_CONFIG,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Render note events with a deterministic additive/local synthesizer.

    Signal chain: reset-phase additive oscillator -> soft tanh drive -> ADSR
    envelope -> global low-pass -> peak normalisation. No samples, randomness,
    external models, or wall-clock dependent parameters are used.
    """
    if not events:
        raise AppError("NO_GENERATED_NOTES", "没有贝斯音符事件可供合成。")
    sr = config.sample_rate
    frames = int(round(float(duration_sec) * sr))
    if frames <= 0:
        raise AppError("SYNTHESIS_FAILED", "音频时长无效，无法合成贝斯。")
    mono = np.zeros(frames, dtype=np.float64)
    supported_events = 0
    for event in events:
        start = max(0, int(round(float(event["start_sec"]) * sr)))
        end = min(frames, int(round(float(event["end_sec"]) * sr)))
        if end <= start:
            continue
        hold = end - start
        attack = max(1, int(round(config.attack_sec * sr)))
        decay = max(1, int(round(config.decay_sec * sr)))
        release = max(1, int(round(config.release_sec * sr)))
        total = hold + release
        t = np.arange(total, dtype=np.float64) / sr
        f0 = _midi_hz(int(event["midi"]))
        phase = 2.0 * np.pi * f0 * t
        oscillator = np.zeros(total, dtype=np.float64)
        for harmonic, weight in enumerate(config.harmonic_weights, start=1):
            if f0 * harmonic > 0.42 * sr:
                break
            oscillator += float(weight) * np.sin(float(harmonic) * phase)
        driven = np.tanh(config.drive * oscillator) / np.tanh(config.drive)
        env = np.empty(total, dtype=np.float64)
        idx = np.arange(total)
        attack_mask = idx < attack
        decay_mask = (idx >= attack) & (idx < attack + decay)
        sustain_mask = (idx >= attack + decay) & (idx < hold)
        release_mask = idx >= hold
        env[attack_mask] = idx[attack_mask] / float(attack)
        if np.any(decay_mask):
            p = (idx[decay_mask] - attack) / float(decay)
            env[decay_mask] = 1.0 - (1.0 - config.sustain_level) * p
        if np.any(sustain_mask):
            env[sustain_mask] = config.sustain_level
        if np.any(release_mask):
            p = (idx[release_mask] - hold) / float(release)
            last_sustain = config.sustain_level if hold >= attack + decay else (
                env[hold - 1] if hold > 0 else config.sustain_level
            )
            env[release_mask] = last_sustain * np.exp(-5.0 * p)
        velocity = float(np.clip(float(event.get("velocity", 96)) / 127.0, 0.05, 1.0))
        amplitude = 0.42 * (velocity ** config.velocity_curve)
        note = driven * env * amplitude
        write_len = min(total, frames - start)
        mono[start : start + write_len] += note[:write_len]
        supported_events += 1
    if supported_events == 0:
        raise AppError("SYNTHESIS_FAILED", "没有音符落在音频时长内，合成失败。")
    sos = signal.butter(2, config.lowpass_hz, btype="low", fs=sr, output="sos")
    mono = signal.sosfilt(sos, mono)
    peak_value = float(np.max(np.abs(mono))) if mono.size else 0.0
    if not math.isfinite(peak_value) or peak_value < 1e-7:
        raise AppError("SYNTHESIS_FAILED", "本地合成器输出为静音或无效信号。")
    mono = mono * (config.normalize_peak / peak_value)
    stereo = np.repeat(mono.astype(np.float32)[:, None], 2, axis=1)
    meta = {
        "synth": "deterministic additive tanh-ADSR local synthesizer",
        "sample_rate": sr,
        "frames": frames,
        "events_rendered": supported_events,
        "peak": peak(mono),
        "rms": rms(mono),
        "config": {
            "attack_sec": config.attack_sec,
            "decay_sec": config.decay_sec,
            "sustain_level": config.sustain_level,
            "release_sec": config.release_sec,
            "harmonic_weights": list(config.harmonic_weights),
            "drive": config.drive,
            "lowpass_hz": config.lowpass_hz,
            "normalize_peak": config.normalize_peak,
        },
    }
    return stereo, meta


def _correlation(a: np.ndarray, b: np.ndarray) -> float:
    x = np.asarray(a, dtype=np.float64).reshape(-1)
    y = np.asarray(b, dtype=np.float64).reshape(-1)
    if x.size == 0 or y.size == 0:
        return 0.0
    x = x - x.mean()
    y = y - y.mean()
    denom = float(np.sqrt(np.sum(x * x) * np.sum(y * y)))
    if denom < 1e-12:
        return 0.0
    return float(np.sum(x * y) / denom)


def _event_onset_support(generated: np.ndarray, events: Sequence[dict[str, Any]], sr: int) -> dict[str, Any]:
    mono = generated.mean(axis=1)
    checked = 0
    missing: list[int] = []
    ratios: list[float] = []
    for index, event in enumerate(events):
        start = max(0, int(round(float(event["start_sec"]) * sr)))
        end = min(len(mono), max(start + 1, int(round(float(event["end_sec"]) * sr))))
        if end - start < 8:
            continue
        probe_end = min(end, start + max(8, int(0.035 * sr)))
        onset_window = mono[start:probe_end]
        onset_rms = float(np.sqrt(np.mean(np.square(onset_window, dtype=np.float64))))
        quiet_before = mono[max(0, start - int(0.03 * sr)) : start]
        before_rms = float(np.sqrt(np.mean(np.square(quiet_before, dtype=np.float64)))) if quiet_before.size else 0.0
        checked += 1
        ratios.append(onset_rms / (before_rms + 1e-6))
        if onset_rms < 0.002:
            missing.append(index)
    return {
        "events_checked": checked,
        "missing_event_onsets": missing,
        "min_onset_rms_to_prior_rms": round(min(ratios), 4) if ratios else 0.0,
        "all_events_have_onset_energy": len(missing) == 0,
    }


def mix_accompaniment_and_bass(
    non_bass_stems: dict[str, np.ndarray],
    generated_bass: np.ndarray,
    *,
    events: Sequence[dict[str, Any]],
    sample_rate: int = 44100,
    peak_limit: float = 0.94,
    bass_rms_ratio: float = 0.32,
    bass_peak_cap: float = 0.72,
) -> dict[str, Any]:
    """Create accompaniment + new bass with only unity stem addition and global gains."""
    if not non_bass_stems:
        raise AppError("MIXING_FAILED", "没有可用的非贝斯音轨，无法生成完整的 Bass Version。")
    arrays = {name: _to_stereo(audio) for name, audio in non_bass_stems.items()}
    frame_count = max(a.shape[0] for a in arrays.values())
    bass = _to_stereo(generated_bass)
    if bass.shape[0] != frame_count or any(a.shape[0] != frame_count for a in arrays.values()):
        raise AppError("MIXING_FAILED", "混音输入的时间长度不一致。")
    warnings: list[dict[str, Any]] = []
    accomp_raw = np.zeros((frame_count, 2), dtype=np.float64)
    for name in sorted(arrays):
        accomp_raw += arrays[name].astype(np.float64)  # original relative gain, unity per stem
    accomp_raw = accomp_raw.astype(np.float32)
    accomp_rms_raw = rms(accomp_raw)
    if accomp_rms_raw < 1e-5:
        raise AppError("MIXING_FAILED", "所有非贝斯 stem 相加后为静音，无法生成保留原曲内容的 Bass Version。")
    synth = bass.astype(np.float32)
    synth_peak = peak(synth)
    synth_rms = rms(synth)
    if synth_rms < 1e-6:
        raise AppError("SYNTHESIS_FAILED", "新贝斯信号为静音，混音已中止。")
    target_gain = bass_rms_ratio * accomp_rms_raw / synth_rms
    peak_cap_gain = bass_peak_cap / max(synth_peak, 1e-9)
    bass_gain = float(min(target_gain, peak_cap_gain))
    peak_cap_appled = target_gain > peak_cap_gain

    corr_before = _correlation(accomp_raw.mean(axis=1), synth.mean(axis=1))
    polarity = 1.0
    if corr_before < -0.35:
        polarity = -1.0
        synth = -synth
        warnings.append(
            {
                "code": "BASS_POLARITY_INVERTED",
                "message": "混音前检测到新贝斯与伴奏低频相位相关性偏低，已整体反转新贝斯极性（不改变音高、时长或其他 stem）。",
                "details": {"correlation_before": round(corr_before, 6)},
            }
        )
    corr_after = _correlation(accomp_raw.mean(axis=1), synth.mean(axis=1))
    bass_scaled = (synth.astype(np.float64) * bass_gain).astype(np.float32)
    raw_mix = (accomp_raw.astype(np.float64) + bass_scaled.astype(np.float64)).astype(np.float32)
    raw_mix_peak = peak(raw_mix)
    mix_gain = float(min(1.0, peak_limit / max(raw_mix_peak, 1e-9)))
    if mix_gain < 0.999999:
        warnings.append(
            {
                "code": "MIX_HEADROOM_GAIN",
                "message": f"为避免削波，对伴奏与新贝斯同时施加整体增益 {20 * math.log10(max(mix_gain, 1e-9)):.2f} dB（相对增益保持不变）。",
                "details": {"overall_mix_gain": round(mix_gain, 8), "mix_peak_before_gain": round(raw_mix_peak, 6)},
            }
        )
    if peak_cap_appled:
        warnings.append(
            {
                "code": "BASS_LEVEL_CAPPED",
                "message": "新贝斯按伴奏能量设定的增益触及峰值上限，实际混音比自动目标略低，以避免新贝斯过响。",
                "details": {"target_gain": round(target_gain, 6), "capped_gain": round(bass_gain, 6)},
            }
        )
    accompaniment = (accomp_raw.astype(np.float64) * mix_gain).astype(np.float32)
    bass_out = (synth.astype(np.float64) * bass_gain * mix_gain).astype(np.float32)
    mix_out = (accomp_raw.astype(np.float64) * mix_gain + synth.astype(np.float64) * bass_gain * mix_gain).astype(np.float32)
    residual = float(np.max(np.abs(mix_out.astype(np.float64) - (accompaniment.astype(np.float64) + bass_out.astype(np.float64)))))
    mix_peak = peak(mix_out)
    if mix_peak >= 0.999 or mix_peak > peak_limit + 2e-5:
        raise AppError("MIX_VALIDATION_FAILED", "混音峰值超过安全余量，已中止以避免硬削波。")
    support = _event_onset_support(bass_out, events, sample_rate)
    if support["events_checked"] == 0 or not support["all_events_have_onset_energy"]:
        raise AppError(
            "MIX_VALIDATION_FAILED",
            "单独生成的贝斯音频中未能确认全部事件的起音能量，合成校验失败。",
            details=support,
        )
    report = {
        "sample_rate": sample_rate,
        "frames": frame_count,
        "duration_sec": round(frame_count / sample_rate, 6),
        "non_bass_stems": sorted(arrays),
        "accompaniment_raw_peak": round(peak(accomp_raw), 6),
        "accompaniment_raw_rms": round(accomp_rms_raw, 6),
        "synth_normalized_peak": round(synth_peak, 6),
        "synth_normalized_rms": round(synth_rms, 6),
        "bass_rms_ratio_target": bass_rms_ratio,
        "bass_gain_before_master": round(bass_gain, 6),
        "bass_peak_cap_applied": peak_cap_appled,
        "overall_mix_gain": round(mix_gain, 8),
        "bass_gain_final": round(bass_gain * mix_gain, 8),
        "phase_correlation_before": round(corr_before, 6),
        "phase_correlation_after": round(corr_after, 6),
        "phase_polarity_inverted": polarity < 0,
        "mix_peak_before_master_gain": round(raw_mix_peak, 6),
        "bass_version_peak": round(mix_peak, 6),
        "bass_version_peak_dbfs": round(20 * math.log10(max(mix_peak, 1e-9)), 3),
        "peak_limit": peak_limit,
        "headroom_db": round(-20 * math.log10(max(mix_peak, 1e-9)), 3),
        "accompaniment_rms": round(rms(accompaniment), 6),
        "generated_bass_rms": round(rms(bass_out), 6),
        "bass_version_rms": round(rms(mix_out), 6),
        "bass_to_accompaniment_rms_ratio": round(rms(bass_out) / max(rms(accompaniment), 1e-9), 6),
        "bass_to_accompaniment_db": round(20 * math.log10(max(rms(bass_out), 1e-9) / max(rms(accompaniment), 1e-9)), 3),
        "mix_equals_accompaniment_plus_generated_bass_max_error": residual,
        "original_bass_included": False,
        "all_non_bass_stems_present": True,
        "stem_relative_gain_policy": "unity gain for every non-bass Demucs stem; only uniform master gain applied",
        "event_onset_support": support,
        "generated_bass_sample_rate": sample_rate,
        "accompaniment_is_stereo": True,
        "bass_version_is_stereo": True,
    }
    return {
        "accompaniment": accompaniment,
        "generated_bass": bass_out,
        "bass_version": mix_out,
        "report": report,
        "warnings": warnings,
    }
