from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np

from .audio import fit_length, peak, read_audio, rms, wav_info, write_wav_pcm16
from .config import Settings, find_demucs_weight
from .constants import STEM_ORDER
from .errors import AppError


def _set_demucs_cache_env(settings: Settings) -> None:
    os.environ["HF_HUB_CACHE"] = str(settings.demucs_cache_dir)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"


def separate_stems(
    settings: Settings,
    original_wav: Path,
    stems_dir: Path,
    *,
    progress_callback: Optional[Callable[[int], None]] = None,
) -> dict[str, Any]:
    """Run the real htdemucs_6s model and save all six gain-preserving PCM16 stems."""
    weight_path = find_demucs_weight(settings.demucs_cache_dir)
    if weight_path is None:
        raise AppError(
            "SEPARATION_MODEL_MISSING",
            "htdemucs_6s 模型权重缺失。请运行 scripts\\setup.ps1 下载模型到 models/demucs_hf 并重试。",
            details={"cache_dir": str(settings.demucs_cache_dir), "model": settings.demucs_model},
        )
    _set_demucs_cache_env(settings)
    try:
        import torch
        from demucs import api as demucs_api
        from demucs import __version__ as demucs_version
    except Exception as exc:
        raise AppError(
            "SEPARATION_DEPENDENCY_MISSING",
            "Demucs / PyTorch 音频分离依赖未安装完整，无法执行分轨。",
        ) from exc

    sr, audio = read_audio(original_wav)
    if sr != settings.sample_rate:
        raise AppError("SEPARATION_FAILED", "原曲预览 WAV 的采样率不是 44.1 kHz，无法分轨。")
    target_frames = int(audio.shape[0])
    warnings: list[dict[str, Any]] = []
    effective_shifts = max(1, int(settings.demucs_shifts))
    effective_overlap = min(0.9, max(0.0, float(settings.demucs_overlap)))
    device = settings.demucs_device
    if device.startswith("cuda") and not torch.cuda.is_available():
        warnings.append(
            {
                "code": "CPU_FALLBACK",
                "message": "未检测到可用的 CUDA 设备，已自动回退到 CPU 执行 htdemucs_6s；无 GPU 时处理较慢。",
                "details": {"requested_device": device, "actual_device": "cpu"},
            }
        )
        device = "cpu"

    def on_progress(info: dict[str, Any]) -> None:
        if not progress_callback:
            return
        try:
            audio_length = float(info.get("audio_length", 1.0)) or 1.0
            offset = float(info.get("segment_offset", 0.0))
            models = max(1, int(info.get("models", 1)))
            model_idx = int(info.get("model_idx_in_bag", 0))
            shift_idx = int(info.get("shift_idx", 0))
            shifts = effective_shifts
            fraction = (shift_idx * models + model_idx + min(1.0, offset / audio_length)) / (models * shifts)
            progress_callback(max(5, min(55, 5 + int(50 * fraction))))
        except Exception:
            pass

    started = time.perf_counter()
    try:
        # Keep the shift-ensemble reproducible across retries/runs.
        torch.manual_seed(0)
        separator = demucs_api.Separator(
            model=settings.demucs_model,
            device=device,
            shifts=effective_shifts,
            overlap=effective_overlap,
            split=True,
            jobs=0,
            progress=False,
            callback=on_progress,
        )
        wav = torch.from_numpy(np.ascontiguousarray(audio.T, dtype=np.float32))
        _original, separated = separator.separate_tensor(wav, sr=settings.sample_rate)
    except AppError:
        raise
    except Exception as exc:
        raise AppError(
            "SEPARATION_FAILED",
            "htdemucs_6s 音轨分离执行失败，未能生成有效的分轨文件。",
        ) from exc
    elapsed = time.perf_counter() - started
    if not separated:
        raise AppError("SEPARATION_FAILED", "分轨模型没有返回任何音轨。")
    missing = [name for name in STEM_ORDER if name not in separated]
    if missing:
        raise AppError(
            "SEPARATION_FAILED",
            f"分轨结果缺少必要音轨：{', '.join(missing)}。",
            details={"missing": missing, "returned": sorted(separated)},
        )

    stem_names = list(STEM_ORDER) + sorted(k for k in separated if k not in STEM_ORDER)
    raw_stems: dict[str, np.ndarray] = {}
    length_adjusted: dict[str, int] = {}
    for name in stem_names:
        tensor = separated[name].detach().cpu().float()
        if tensor.ndim != 2 or tensor.shape[0] != 2:
            raise AppError("SEPARATION_FAILED", f"音轨 {name} 的声道布局无效。")
        arr = tensor.transpose(0, 1).contiguous().numpy().astype(np.float32)
        if not np.all(np.isfinite(arr)):
            raise AppError("SEPARATION_FAILED", f"音轨 {name} 包含 NaN/Inf，分轨结果无效。")
        if arr.shape[0] != target_frames:
            difference = abs(arr.shape[0] - target_frames)
            if difference > int(0.05 * settings.sample_rate):
                raise AppError(
                    "STEM_ALIGNMENT_FAILED",
                    f"音轨 {name} 时长与原曲相差超过 50 ms，无法保证时间对齐。",
                    details={"stem": name, "stem_frames": arr.shape[0], "target_frames": target_frames},
                )
            arr = fit_length(arr, target_frames)
            length_adjusted[name] = int(separated[name].shape[-1])
        raw_stems[name] = arr

    max_peak = max(peak(arr) for arr in raw_stems.values())
    uniform_gain = 1.0
    if max_peak > 0.98:
        uniform_gain = 0.98 / max_peak
        warnings.append(
            {
                "code": "STEM_PEAK_NORMALIZED",
                "message": f"分轨峰值达到 {max_peak:.3f}，为避免写入 PCM16 时削波，对全部音轨统一乘以 {uniform_gain:.6f}（相对增益保持）。",
                "details": {"raw_max_peak": round(max_peak, 6), "uniform_stem_gain": round(uniform_gain, 8)},
            }
        )
    if length_adjusted:
        warnings.append(
            {
                "code": "STEM_LENGTH_ALIGNED",
                "message": "部分分轨输出比输入多/少若干采样，已在不改变音高与速度的前提下补齐/裁切到原曲采样长度。",
                "details": {"stems": length_adjusted, "target_frames": target_frames},
            }
        )

    stems_dir.mkdir(parents=True, exist_ok=True)
    stem_paths: dict[str, Path] = {}
    stem_reports: list[dict[str, Any]] = []
    silent_stems: list[str] = []
    for name in stem_names:
        arr = raw_stems[name] * uniform_gain
        out_path = stems_dir / f"{name}.wav"
        write_wav_pcm16(out_path, arr, sr=settings.sample_rate)
        info = wav_info(out_path)
        if info["subtype"] != "PCM_16" or info["samplerate"] != settings.sample_rate or info["channels"] != 2:
            raise AppError("STEM_ALIGNMENT_FAILED", f"音轨 {name} 写出后格式校验失败。")
        if info["frames"] != target_frames:
            raise AppError(
                "STEM_ALIGNMENT_FAILED",
                f"音轨 {name} 写出后采样长度与原曲不一致。",
                details={"stem": name, "frames": info["frames"], "target_frames": target_frames},
            )
        out_rms = rms(arr)
        if out_rms < 1e-5:
            silent_stems.append(name)
        stem_paths[name] = out_path
        stem_reports.append(
            {
                "name": name,
                "path": f"stems/{name}.wav",
                "frames": info["frames"],
                "duration_sec": round(info["duration"], 6),
                "samplerate": info["samplerate"],
                "channels": info["channels"],
                "subtype": info["subtype"],
                "peak": round(peak(arr), 6),
                "rms": round(out_rms, 6),
                "silent": out_rms < 1e-5,
            }
        )
    if silent_stems:
        warnings.append(
            {
                "code": "SILENT_STEMS",
                "message": "以下音轨在当前曲目中接近静音，属于模型真实输出，仍保留供试听/下载：" + "、".join(silent_stems),
                "details": {"stems": silent_stems},
            }
        )
    if progress_callback:
        progress_callback(56)
    info = {
        "separator": {
            "name": "Demucs",
            "model": settings.demucs_model,
            "demucs_version": str(demucs_version),
            "torch_version": str(torch.__version__),
            "device": device,
            "requested_device": settings.demucs_device,
            "cuda_available": bool(torch.cuda.is_available()),
            "shifts": effective_shifts,
            "overlap": effective_overlap,
            "quality_profile": "enhanced_shift_ensemble" if effective_shifts >= 2 else "standard_single_shift",
            "shift_ensemble_seed": 0,
            "inference_seconds": round(elapsed, 3),
            "target_frames": target_frames,
            "sample_rate": settings.sample_rate,
            "raw_max_peak": round(max_peak, 6),
            "uniform_stem_gain": round(uniform_gain, 8),
            "stems": stem_reports,
            "length_adjusted": length_adjusted,
        },
        "warnings": warnings,
        "stem_paths": {k: str(v) for k, v in stem_paths.items()},
    }
    return info
