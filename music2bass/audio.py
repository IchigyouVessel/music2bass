from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Sequence

import numpy as np
import soundfile as sf

from .config import DependencyError, Settings, resolve_ffmpeg


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def run_command(
    args: Sequence[str],
    *,
    timeout: float = 120.0,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run an external executable with an argument array (never a shell string)."""
    try:
        return subprocess.run(
            list(args),
            cwd=str(cwd) if cwd is not None else None,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=_creation_flags(),
        )
    except FileNotFoundError as exc:
        raise DependencyError(f"找不到外部程序：{args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"外部程序执行超时：{Path(str(args[0])).name}") from exc


def ffmpeg_version(settings: Settings) -> str:
    ffmpeg = resolve_ffmpeg(settings)
    result = run_command([ffmpeg, "-version"], timeout=15)
    if result.returncode != 0:
        raise DependencyError("FFmpeg 无法启动或版本检查失败。")
    first = (result.stdout or "").splitlines()
    return first[0].strip() if first else "ffmpeg (version unknown)"


def normalize_to_wav(settings: Settings, source: Path, destination: Path) -> None:
    """Fully decode the input with FFmpeg and write a 44.1 kHz stereo 16-bit WAV."""
    ffmpeg = resolve_ffmpeg(settings)
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_name(destination.stem + ".normalizing.wav")
    if tmp.exists():
        tmp.unlink()
    args = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-xerror",
        "-y",
        "-i",
        str(source),
        "-map",
        "0:a:0",
        "-vn",
        "-map_metadata",
        "-1",
        "-ar",
        str(settings.sample_rate),
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        str(tmp),
    ]
    try:
        result = run_command(args, timeout=120)
        if result.returncode != 0 or not tmp.is_file() or tmp.stat().st_size <= 44:
            raise ValueError((result.stderr or "FFmpeg 未能解码该文件").strip()[:500])
        info = wav_info(tmp)
        if info["frames"] <= 0:
            raise ValueError("解码后没有音频帧")
        os.replace(tmp, destination)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _to_stereo(audio: np.ndarray) -> np.ndarray:
    arr = np.asarray(audio, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr[:, None]
    if arr.ndim != 2:
        raise ValueError("仅支持一维或二维音频数组")
    if arr.shape[1] == 1:
        arr = np.repeat(arr, 2, axis=1)
    elif arr.shape[1] > 2:
        arr = arr[:, :2]
    return np.ascontiguousarray(arr, dtype=np.float32)


def read_audio(path: Path | str) -> tuple[int, np.ndarray]:
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    return int(sr), _to_stereo(data)


def write_wav_pcm16(path: Path | str, audio: np.ndarray, sr: int = 44100) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.clip(_to_stereo(audio), -1.0, 1.0)
    tmp = path.with_name(path.stem + ".writing.wav")
    try:
        sf.write(str(tmp), data, sr, subtype="PCM_16", format="WAV")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def wav_info(path: Path | str) -> dict[str, Any]:
    info = sf.info(str(path))
    return {
        "samplerate": int(info.samplerate),
        "channels": int(info.channels),
        "frames": int(info.frames),
        "duration": float(info.frames / info.samplerate) if info.samplerate else 0.0,
        "subtype": str(info.subtype),
        "format": str(info.format),
    }


def peak(audio: np.ndarray) -> float:
    if audio.size == 0:
        return 0.0
    return float(np.max(np.abs(audio)))


def rms(audio: np.ndarray) -> float:
    if audio.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(audio, dtype=np.float64))))


def db(value: float) -> float:
    return float(20.0 * np.log10(max(float(value), 1e-12)))


def fit_length(audio: np.ndarray, frames: int) -> np.ndarray:
    arr = _to_stereo(audio)
    if arr.shape[0] >= frames:
        return np.ascontiguousarray(arr[:frames])
    pad = np.zeros((frames - arr.shape[0], 2), dtype=np.float32)
    return np.ascontiguousarray(np.concatenate([arr, pad], axis=0))


def float_to_pcm16_roundtrip(audio: np.ndarray) -> np.ndarray:
    """Return the exact float32 values a PCM16 WAV round-trip would hold."""
    clipped = np.clip(_to_stereo(audio), -1.0, 1.0)
    return (np.round(clipped * 32767.0) / 32767.0).astype(np.float32)

