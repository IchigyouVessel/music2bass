from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional


class DependencyError(RuntimeError):
    """A required external runtime dependency is unavailable."""


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"环境变量 {name} 必须是数字，当前值：{raw!r}") from exc


def _env_int(name: str, default: int) -> int:
    return int(_env_float(name, float(default)))


@dataclass(frozen=True)
class Settings:
    root_dir: Path
    data_dir: Path
    model_dir: Path
    frontend_dir: Path
    node_modules_dir: Path
    scripts_dir: Path
    max_upload_mb: float = 50.0
    min_duration_sec: float = 1.0
    max_duration_sec: float = 300.0
    worker_poll_sec: float = 0.75
    demucs_model: str = "htdemucs_6s"
    demucs_device: str = "cpu"
    demucs_overlap: float = 0.25
    # Two random-shift passes are averaged by Demucs for cleaner separation. On the
    # synthetic demo's ground-truth benchmark this improved bass SI-SDR from 16.56 to
    # 16.88 dB while costing ~1.33x inference time; set M2B_DEMUCS_SHIFTS=1 for speed.
    demucs_shifts: int = 2
    transcription_onset_threshold: float = 0.5
    transcription_frame_threshold: float = 0.3
    transcription_min_note_ms: float = 60.0
    transcription_min_confidence: float = 0.2
    transcription_min_velocity: int = 12
    transcription_min_midi: int = 28
    transcription_max_midi: int = 67
    harmony_confidence_threshold: float = 0.5
    key_confidence_threshold: float = 0.45
    harmony_sr: int = 22050
    sample_rate: int = 44100
    mix_peak_limit: float = 0.94
    bass_rms_ratio: float = 0.32
    bass_peak_cap: float = 0.72
    ffmpeg_bin_override: Optional[str] = None
    node_bin_override: Optional[str] = None
    gp_export_timeout_sec: float = 90.0

    @property
    def jobs_dir(self) -> Path:
        return self.data_dir / "jobs"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "music2bass.sqlite3"

    @property
    def demucs_cache_dir(self) -> Path:
        return self.model_dir / "demucs_hf"

    @property
    def basic_pitch_model_path(self) -> Path:
        return self.model_dir / "basic_pitch" / "nmp.onnx"

    def job_dir(self, job_id: str) -> Path:
        return self.jobs_dir / job_id

    def with_data_dir(self, data_dir: Path) -> "Settings":
        return replace(self, data_dir=data_dir.resolve())

    @classmethod
    def from_env(
        cls,
        *,
        root_dir: Optional[Path] = None,
        data_dir: Optional[Path] = None,
        model_dir: Optional[Path] = None,
    ) -> "Settings":
        root = (
            Path(root_dir).resolve()
            if root_dir is not None
            else Path(__file__).resolve().parent.parent
        )
        env_data = os.environ.get("M2B_DATA_DIR")
        env_models = os.environ.get("M2B_MODEL_DIR")
        resolved_data = Path(data_dir or env_data or (root / "data"))
        if not resolved_data.is_absolute():
            resolved_data = root / resolved_data
        resolved_models = Path(model_dir or env_models or (root / "models"))
        if not resolved_models.is_absolute():
            resolved_models = root / resolved_models
        return cls(
            root_dir=root,
            data_dir=resolved_data.resolve(),
            model_dir=resolved_models.resolve(),
            frontend_dir=root / "frontend",
            node_modules_dir=root / "node_modules",
            scripts_dir=root / "scripts",
            max_upload_mb=_env_float("M2B_MAX_UPLOAD_MB", 50.0),
            min_duration_sec=_env_float("M2B_MIN_DURATION_SEC", 1.0),
            max_duration_sec=_env_float("M2B_MAX_DURATION_SEC", 300.0),
            worker_poll_sec=_env_float("M2B_WORKER_POLL_SEC", 0.75),
            demucs_model=os.environ.get("M2B_DEMUCS_MODEL", "htdemucs_6s"),
            demucs_device=os.environ.get("M2B_DEMUCS_DEVICE", "cpu"),
            demucs_overlap=_env_float("M2B_DEMUCS_OVERLAP", 0.25),
            demucs_shifts=_env_int("M2B_DEMUCS_SHIFTS", 2),
            transcription_onset_threshold=_env_float("M2B_TRANSCRIPTION_ONSET_THRESHOLD", 0.5),
            transcription_frame_threshold=_env_float("M2B_TRANSCRIPTION_FRAME_THRESHOLD", 0.3),
            transcription_min_note_ms=_env_float("M2B_TRANSCRIPTION_MIN_NOTE_MS", 60.0),
            transcription_min_confidence=_env_float("M2B_TRANSCRIPTION_MIN_CONFIDENCE", 0.2),
            transcription_min_velocity=_env_int("M2B_TRANSCRIPTION_MIN_VELOCITY", 12),
            harmony_confidence_threshold=_env_float("M2B_HARMONY_CONFIDENCE_THRESHOLD", 0.5),
            key_confidence_threshold=_env_float("M2B_KEY_CONFIDENCE_THRESHOLD", 0.45),
            mix_peak_limit=_env_float("M2B_MIX_PEAK_LIMIT", 0.94),
            bass_rms_ratio=_env_float("M2B_BASS_RMS_RATIO", 0.32),
            bass_peak_cap=_env_float("M2B_BASS_PEAK_CAP", 0.72),
            ffmpeg_bin_override=os.environ.get("M2B_FFMPEG") or None,
            node_bin_override=os.environ.get("M2B_NODE") or None,
        )


def resolve_ffmpeg(settings: Settings) -> str:
    candidates: list[str] = []
    if settings.ffmpeg_bin_override:
        candidates.append(settings.ffmpeg_bin_override)
    local = settings.root_dir / ".tools" / "ffmpeg" / "bin" / (
        "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    )
    candidates.append(str(local))
    on_path = shutil.which("ffmpeg")
    if on_path:
        candidates.append(on_path)
    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return str(path)
        found = shutil.which(candidate)
        if found:
            return found
    try:
        import imageio_ffmpeg

        bundled = Path(imageio_ffmpeg.get_ffmpeg_exe())
        if bundled.is_file():
            return str(bundled)
    except Exception:
        pass
    raise DependencyError(
        "FFmpeg 不可用。请重新运行 scripts\\setup.ps1 安装锁定依赖，或设置 M2B_FFMPEG 指向 ffmpeg 可执行文件。"
    )


def resolve_node(settings: Settings) -> str:
    candidates: list[str] = []
    if settings.node_bin_override:
        candidates.append(settings.node_bin_override)
    env_node = os.environ.get("M2B_NODE")
    if env_node:
        candidates.append(env_node)
    on_path = shutil.which("node")
    if on_path:
        candidates.append(on_path)
    if os.name == "nt":
        candidates.append(r"C:\Program Files\nodejs\node.exe")
    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return str(path)
        found = shutil.which(candidate)
        if found:
            return found
    raise DependencyError(
        "Node.js 不可用。请安装 Node.js 20+ 并运行 scripts\\setup.ps1，或设置 M2B_NODE 指向 node 可执行文件。"
    )


def find_demucs_weight(cache_dir: Path) -> Optional[Path]:
    if not cache_dir.is_dir():
        return None
    matches = sorted(cache_dir.glob("models--*HTDemucs-6s*/snapshots/*/5c90dfd2.safetensors"))
    for path in matches:
        if path.is_file() and path.stat().st_size > 1_000_000:
            return path
    return None


def reset_legacy_env() -> None:
    """No-op hook kept for symmetry with worker bootstrap."""
