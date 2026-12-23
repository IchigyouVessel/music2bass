from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import traceback
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional

import numpy as np

from .audio import fit_length, peak, read_audio, rms, wav_info, write_wav_pcm16
from .bassline import DEFAULT_BASSLINE_CONFIG, BasslineGenerator
from .config import Settings
from .constants import (
    MODE_LABELS,
    STAGE_LABELS,
    STAGE_PROGRESS,
    STEM_LABELS,
    STEM_ORDER,
    mode_label,
)
from .database import (
    append_warnings,
    get_job,
    list_artifacts,
    now_iso,
    upsert_artifact,
    update_job,
)
from .errors import AppError
from .gp_export import export_and_validate_gp, inspect_gpif_container
from .harmony import DEFAULT_HARMONY_CONFIG, HarmonyAnalyzer
from .melody import DEFAULT_MELODY_CONFIG, arrange_melody_as_bass, transcribe_melody_sources
from .scoring import build_score, parse_time_signature
from .separator import separate_stems
from .synth import DEFAULT_SYNTH_CONFIG, mix_accompaniment_and_bass, render_bassline
from .transcription import transcribe_bass_stem


GROUP_LABELS = {
    "original": "原曲",
    "stems": "独立音轨",
    "remix": "Bass Version 与分轨试听",
    "score": "四线谱面",
    "data": "调试与校验数据",
}

GENERIC_STAGE_ERRORS = {
    "separating": ("SEPARATION_FAILED", "音轨分离阶段发生内部错误，任务未完成；未生成任何可下载产物。"),
    "transcribing": ("TRANSCRIPTION_FAILED", "贝斯转录阶段发生内部错误，任务未完成。"),
    "analyzing": ("HARMONY_ANALYSIS_FAILED", "节拍/和弦分析阶段发生内部错误，任务未完成。"),
    "generating_bass": ("BASS_GENERATION_FAILED", "规则型贝斯线生成阶段发生内部错误，任务未完成。"),
    "arranging": ("ARRANGEMENT_FAILED", "主旋律改编为贝斯阶段发生内部错误，任务未完成。"),
    "mixing": ("MIXING_FAILED", "合成或混音阶段发生内部错误，任务未完成。"),
    "scoring": ("SCORING_FAILED", "量化、指法或排谱阶段发生内部错误，任务未完成。"),
    "exporting": ("GP_EXPORT_FAILED", "谱面导出或校验阶段发生内部错误，任务未完成。"),
}


def write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _log(job_dir: Path, message: str) -> None:
    try:
        logs_dir = job_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        with (logs_dir / "job.log").open("a", encoding="utf-8") as handle:
            handle.write(f"{now_iso()} {message}\n")
    except Exception:
        pass


def _score_titles(mode: str, filename: str) -> tuple[str, str, str]:
    if mode == "stems":
        return (
            "Music2Bass · 原贝斯转录",
            filename,
            "四弦贝斯 · 原贝斯转录",
        )
    if mode == "melody_bass":
        return (
            "Music2Bass · 主旋律 Bass 改编",
            filename,
            "四弦贝斯 · 主旋律改编",
        )
    return (
        "Music2Bass · Bass Version 改写",
        filename,
        "四弦贝斯 · 新编配贝斯线",
    )


ARTIFACT_SPECS: dict[str, dict[str, str]] = {
    "original": {
        "label": "原曲",
        "type": "audio",
        "format": "wav",
        "group": "original",
        "content_type": "audio/wav",
        "relative_path": "original.wav",
        "filename": "original.wav",
        "description": "上传音频经 FFmpeg 完整解码后的 44.1 kHz 立体声 16-bit PCM 预览副本",
    },
    "stems_zip": {
        "label": "全部分轨包 (stems.zip)",
        "type": "archive",
        "format": "zip",
        "group": "stems",
        "content_type": "application/zip",
        "relative_path": "stems.zip",
        "filename": "stems.zip",
        "description": "全部独立音轨 WAV 的 ZIP 打包",
    },
    "bass_version": {
        "label": "Bass Version 改写版",
        "type": "audio",
        "format": "wav",
        "group": "remix",
        "content_type": "audio/wav",
        "relative_path": "bass_version.wav",
        "filename": "bass_version.wav",
        "description": "非贝斯原曲 stem 的原始相对增益混合 + 本地合成的新贝斯；不含原贝斯分轨",
    },
    "generated_bass": {
        "label": "单独的新贝斯",
        "type": "audio",
        "format": "wav",
        "group": "remix",
        "content_type": "audio/wav",
        "relative_path": "generated_bass.wav",
        "filename": "generated_bass.wav",
        "description": "由 notes.json 的生成事件直接经本地确定性合成器渲染的贝斯，不含原曲",
    },
    "accompaniment": {
        "label": "非贝斯伴奏",
        "type": "audio",
        "format": "wav",
        "group": "remix",
        "content_type": "audio/wav",
        "relative_path": "accompaniment.wav",
        "filename": "accompaniment.wav",
        "description": "全部非贝斯 stem 以原始相对增益相加（仅统一整体增益），用于核对人声、旋律、和弦伴奏与鼓被保留",
    },
    "bass_gp": {
        "label": "四线贝斯谱 (.gp)",
        "type": "score",
        "format": "gp",
        "group": "score",
        "content_type": "application/x-guitar-pro",
        "relative_path": "bass.gp",
        "filename": "bass.gp",
        "description": "由 alphaTab Gp7Exporter 写出的 GP8 容器（单轨四弦贝斯，标准定弦，含四线 Tab），已回读校验",
    },
    "notes_json": {
        "label": "目标贝斯事件 (notes.json)",
        "type": "data",
        "format": "json",
        "group": "data",
        "content_type": "application/json",
        "relative_path": "notes.json",
        "filename": "notes.json",
        "description": "当前模式的目标贝斯音符事件；重排谱面不会改写此文件",
    },
    "harmony_json": {
        "label": "节拍与和弦分析 (harmony.json)",
        "type": "data",
        "format": "json",
        "group": "data",
        "content_type": "application/json",
        "relative_path": "harmony.json",
        "filename": "harmony.json",
        "description": "BPM、拍点、下拍、拍号、调性估计、和弦分段、置信度与假设",
    },
    "score_json": {
        "label": "量化与指法数据 (score.json)",
        "type": "data",
        "format": "json",
        "group": "data",
        "content_type": "application/json",
        "relative_path": "score.json",
        "filename": "score.json",
        "description": "统一 tick 网格、小节、休止、延音、弦/品指法与警告",
    },
    "mix_report_json": {
        "label": "合成混音报告 (mix_report.json)",
        "type": "data",
        "format": "json",
        "group": "data",
        "content_type": "application/json",
        "relative_path": "mix_report.json",
        "filename": "mix_report.json",
        "description": "合成器参数、增益、峰值、相位相关、Bass 相对响度、事件起音校验",
    },
    "gp_validation_json": {
        "label": ".gp 导出回读报告 (gp_validation.json)",
        "type": "data",
        "format": "json",
        "group": "data",
        "content_type": "application/json",
        "relative_path": "gp_validation.json",
        "filename": "gp_validation.json",
        "description": "alphaTab 1.9.0 重新加载后的轨数、四弦定弦、Tab、节拍、逐音高/弦/品校验与 ZIP/GPIF 容器检查",
    },
    "melody_json": {
        "label": "主旋律提取 (melody.json)",
        "type": "data",
        "format": "json",
        "group": "data",
        "content_type": "application/json",
        "relative_path": "melody.json",
        "filename": "melody.json",
        "description": "各候选旋律音轨的 Basic Pitch 音符、加权区间 DP 选出的主旋律路径、来源与置信度",
    },
    "arrangement_json": {
        "label": "主旋律→贝斯改编报告 (arrangement.json)",
        "type": "data",
        "format": "json",
        "group": "data",
        "content_type": "application/json",
        "relative_path": "arrangement.json",
        "filename": "arrangement.json",
        "description": "主旋律来源选择、音区映射（全局八度移调/逐音折叠）、改编后贝斯事件与警告",
    },
}


ARTIFACT_DOWNLOAD_SUFFIXES: dict[str, tuple[str, str]] = {
    "original": ("original", ".wav"),
    "stems_zip": ("stems", ".zip"),
    "bass_version": ("bass_version", ".wav"),
    "generated_bass": ("bass", ".wav"),
    "accompaniment": ("accompaniment", ".wav"),
    "bass_gp": ("bass", ".gp"),
    "notes_json": ("notes", ".json"),
    "harmony_json": ("harmony", ".json"),
    "score_json": ("score", ".json"),
    "mix_report_json": ("mix_report", ".json"),
    "gp_validation_json": ("gp_validation", ".json"),
    "melody_json": ("melody", ".json"),
    "arrangement_json": ("arrangement", ".json"),
}


def _safe_download_component(value: str, *, max_length: int = 120) -> str:
    """Keep Unicode words/spaces but remove path and Windows-reserved filename characters."""
    text = str(value or "").replace("\\", "/").split("/")[-1]
    text = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]+', "_", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if len(text) > max_length:
        text = text[:max_length].rstrip(" .")
    return text or "music2bass"


def upload_download_stem(original_filename: str) -> str:
    name = str(original_filename or "music2bass").replace("\\", "/").split("/")[-1]
    p = Path(name)
    stem = p.stem if p.suffix and p.stem else name
    return _safe_download_component(stem, max_length=110)


def artifact_download_filename(original_filename: str, artifact_name: str, fallback: str | None = None) -> str:
    """Download name = uploaded filename stem + instrument/role suffix.

    Examples: demo_band.wav -> demo_band_vocals.wav / demo_band_bass.gp / demo_band_bass.wav
    (the mode B generated bass uses suffix `bass`; mode A's original bass stem is also `_bass.wav`).
    """
    base = upload_download_stem(original_filename)
    if artifact_name.startswith("stem_"):
        suffix = _safe_download_component(artifact_name[len("stem_"):], max_length=40)
        ext = ".wav"
    elif artifact_name in ARTIFACT_DOWNLOAD_SUFFIXES:
        suffix, ext = ARTIFACT_DOWNLOAD_SUFFIXES[artifact_name]
    else:
        return fallback or _safe_download_component(artifact_name, max_length=160)
    return f"{base}_{suffix}{ext}"


def register_spec_artifact(settings: Settings, job_id: str, name: str, **overrides: str) -> dict[str, Any]:
    spec = dict(ARTIFACT_SPECS[name])
    spec.update(overrides)
    if "filename" not in overrides:
        job = get_job(settings, job_id)
        original_filename = job["original_filename"] if job else "music2bass"
        spec["filename"] = artifact_download_filename(original_filename, name, spec.get("filename"))
    return upsert_artifact(settings, job_id, name=name, **spec)


def register_stem_artifacts(settings: Settings, job_id: str, stem_names: list[str]) -> None:
    job = get_job(settings, job_id)
    original_filename = job["original_filename"] if job else "music2bass"
    for name in stem_names:
        label = f"{STEM_LABELS.get(name, name)} · {name} (WAV)"
        upsert_artifact(
            settings,
            job_id,
            name=f"stem_{name}",
            label=label,
            type="audio",
            format="wav",
            group="stems",
            content_type="audio/wav",
            relative_path=f"stems/{name}.wav",
            filename=artifact_download_filename(original_filename, f"stem_{name}", f"stem_{name}.wav"),
            description=f"htdemucs_6s 分离出的独立 {STEM_LABELS.get(name, name)} 音轨，PCM16 / 44.1 kHz / 立体声",
        )


def make_stems_zip(settings: Settings, job_id: str, stem_names: list[str]) -> Path:
    job_dir = settings.job_dir(job_id)
    zip_path = job_dir / "stems.zip"
    tmp = job_dir / "stems.zip.tmp"
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name in stem_names:
            source = job_dir / "stems" / f"{name}.wav"
            archive.write(source, arcname=f"stems/{name}.wav")
    os.replace(tmp, zip_path)
    return zip_path


def _register_success_artifacts(settings: Settings, job_id: str, mode: str, stem_names: list[str]) -> None:
    register_spec_artifact(settings, job_id, "original")
    if mode == "stems":
        register_stem_artifacts(settings, job_id, stem_names)
        register_spec_artifact(settings, job_id, "stems_zip")
        register_spec_artifact(settings, job_id, "bass_gp")
        register_spec_artifact(settings, job_id, "notes_json")
        register_spec_artifact(settings, job_id, "score_json")
        register_spec_artifact(settings, job_id, "gp_validation_json")
    elif mode == "bass_remix":
        for name in ("bass_version", "generated_bass", "accompaniment"):
            register_spec_artifact(settings, job_id, name)
        register_spec_artifact(settings, job_id, "bass_gp")
        for name in ("notes_json", "harmony_json", "score_json", "mix_report_json", "gp_validation_json"):
            register_spec_artifact(settings, job_id, name)
    elif mode == "melody_bass":
        for name in ("bass_version", "generated_bass", "accompaniment", "bass_gp"):
            register_spec_artifact(settings, job_id, name)
        for name in (
            "notes_json", "harmony_json", "melody_json", "arrangement_json",
            "score_json", "mix_report_json", "gp_validation_json",
        ):
            register_spec_artifact(settings, job_id, name)
    else:
        raise AppError("UNKNOWN_MODE", f"未知任务模式：{mode}")


def _fail_job(
    settings: Settings,
    job_id: str,
    *,
    stage: str,
    code: str,
    message: str,
    details: Any,
    meta: dict[str, Any],
) -> None:
    meta.setdefault("stage_history", []).append(
        {"stage": "failed", "failed_stage": stage, "at": now_iso()}
    )
    update_job(
        settings,
        job_id,
        status="failed",
        stage="failed",
        error_code=code,
        error_stage=stage,
        error_message=message,
        error_details=details,
        finished_at=now_iso(),
        meta=meta,
    )


def process_job(settings: Settings, job_id: str) -> bool:
    """Process one already-claimed job. All stage changes and warnings are persisted."""
    job = get_job(settings, job_id)
    if job is None:
        return False
    mode: str = job["mode"]
    job_dir = settings.job_dir(job_id)
    input_wav = job_dir / "original.wav"
    stems_dir = job_dir / "stems"
    notes_path = job_dir / "notes.json"
    harmony_path = job_dir / "harmony.json"
    melody_path = job_dir / "melody.json"
    arrangement_path = job_dir / "arrangement.json"
    score_path = job_dir / "score.json"
    gp_path = job_dir / "bass.gp"
    gp_report_path = job_dir / "gp_validation.json"
    mix_report_path = job_dir / "mix_report.json"
    meta: dict[str, Any] = dict(job.get("meta") or {})
    meta.setdefault("mode", mode)
    meta.setdefault("job_id", job_id)
    meta.setdefault("stage_history", [{"stage": "queued", "at": job["created_at"]}])
    timings: dict[str, float] = {}
    meta["timings_sec"] = timings
    meta["mode"] = mode
    total_started = time.perf_counter()
    current_stage = job["status"]
    ctx: dict[str, Any] = {"meta": meta, "warnings": list(job["warnings"])}
    log_path = job_dir / "logs" / "job.log"

    def persist_meta() -> None:
        update_job(settings, job_id, meta=meta)

    def add_warnings(items: list[dict[str, Any]]) -> None:
        if not items:
            return
        for item in items:
            if isinstance(item, dict) and "code" in item and "message" in item:
                # Deep-copy plain JSON details to guarantee serializability.
                ctx["warnings"].append(item)
        append_warnings(settings, job_id, items)

    def set_stage(stage: str, progress: int) -> None:
        nonlocal current_stage
        current_stage = stage
        meta["stage_history"].append({"stage": stage, "progress": int(progress), "at": now_iso()})
        update_job(settings, job_id, status=stage, stage=stage, progress=int(progress), meta=meta)
        _log(job_dir, f"stage={stage} progress={progress}")

    def set_progress(progress: int) -> None:
        update_job(settings, job_id, progress=int(progress))

    try:
        persist_meta()
        _log(job_dir, f"job start mode={mode} worker_pid={os.getpid()}")

        # ---------- shared separation (real htdemucs_6s) ----------
        if mode in ("stems", "bass_remix", "melody_bass"):
            set_stage("separating", max(5, int(job["progress"])))
        t = time.perf_counter()
        separation = separate_stems(
            settings,
            input_wav,
            stems_dir,
            progress_callback=lambda p: set_progress(max(5, min(56, int(p)))),
        )
        timings["separating"] = round(time.perf_counter() - t, 3)
        meta["separation"] = separation["separator"]
        add_warnings(separation["warnings"])
        stem_names = [item["name"] for item in separation["separator"]["stems"]]
        stem_paths = {name: job_dir / "stems" / f"{name}.wav" for name in stem_names}
        update_job(settings, job_id, stem_count=len(stem_names))
        persist_meta()

        sr, original_audio = read_audio(input_wav)
        frame_count = original_audio.shape[0]
        duration_sec = round(frame_count / float(sr), 6)
        notes_for_score: Optional[list[dict[str, Any]]] = None
        notes_source = ""
        notes_sha = ""
        bpm: Optional[int] = None
        time_signature: Optional[str] = None
        key_estimate: Optional[str] = None

        if mode == "stems":
            # ---------- Mode A: transcribe the separated bass stem ----------
            set_stage("transcribing", STAGE_PROGRESS["transcribing"])
            bass_stem_path = stem_paths["bass"]
            bass_sr, bass_audio = read_audio(bass_stem_path)
            if bass_sr != sr or rms(bass_audio) < 1e-5:
                empty_payload = {
                    "version": 1,
                    "format": "music2bass-notes-v1",
                    "mode": "stems",
                    "source": "basic_pitch_onnx",
                    "duration_sec": duration_sec,
                    "notes": [],
                    "filtering": {"notes_out": 0, "reason": "bass_stem_silent"},
                    "warnings": [],
                }
                write_json_atomic(notes_path, empty_payload)
                raise AppError(
                    "NO_BASS_DETECTED",
                    "未检测到可记谱的贝斯音符（NO_BASS_DETECTED）。分离后的 bass 轨接近静音，建议改用「主旋律改成贝斯」提取主旋律改编，或改用「改写为 Bass Version」生成新的贝斯线；本次任务不会输出空谱。",
                    stage="transcribing",
                    details={"filtering": empty_payload["filtering"], "stem_rms": round(rms(bass_audio), 8)},
                )
            t = time.perf_counter()
            try:
                transcription = transcribe_bass_stem(
                    settings,
                    bass_stem_path,
                    duration_sec=duration_sec,
                    progress_callback=lambda p: set_progress(max(60, min(76, int(p)))),
                )
            except AppError as exc:
                if exc.code == "NO_BASS_DETECTED":
                    write_json_atomic(
                        notes_path,
                        {
                            "version": 1,
                            "format": "music2bass-notes-v1",
                            "mode": "stems",
                            "source": "basic_pitch_onnx",
                            "duration_sec": duration_sec,
                            "notes": [],
                            "filtering": (exc.details or {}).get("filtering", {}),
                            "model": (exc.details or {}).get("model", {}),
                            "warnings": [],
                        },
                    )
                raise
            timings["transcribing"] = round(time.perf_counter() - t, 3)
            meta["transcription"] = transcription["meta"]
            add_warnings(transcription["warnings"])
            notes_payload = {
                "version": 1,
                "format": "music2bass-notes-v1",
                "mode": "stems",
                "source": "basic_pitch_onnx",
                "duration_sec": duration_sec,
                "notes": transcription["notes"],
                "filtering": transcription["filtering"],
                "model": transcription["meta"],
                "warnings": transcription["warnings"],
            }
            write_json_atomic(notes_path, notes_payload)
            notes_sha = sha256_file(notes_path)
            notes_for_score = transcription["notes"]
            notes_source = "原贝斯轨 Basic Pitch 转录"
            bpm = 100
            time_signature = "4/4"
            key_estimate = None
            meta["notes"] = {
                "path": "notes.json",
                "sha256": notes_sha,
                "note_count": len(notes_for_score),
                "source": "Basic Pitch ONNX transcription of stems/bass.wav",
            }
            add_warnings(
                [
                    {
                        "code": "RESCORE_DEFAULT_GRID",
                        "message": "模式 A 未做节拍/和弦分析：默认以 100 BPM、4/4 与 16 分网格对转录事件排谱；可在结果区仅重排谱面（不改动音频或 notes.json）。",
                        "details": {"default_bpm": 100, "default_time_signature": "4/4"},
                    }
                ]
            )
            persist_meta()
        else:
            # ---------- Mode B: harmony analysis on all non-bass stems ----------
            set_stage("analyzing", STAGE_PROGRESS["analyzing"])
            non_bass_names = [name for name in stem_names if name != "bass"]
            non_bass_audio: dict[str, np.ndarray] = {}
            for name in non_bass_names:
                stem_sr, stem_audio = read_audio(stem_paths[name])
                if stem_sr != sr or stem_audio.shape[0] != frame_count:
                    raise AppError("HARMONY_ANALYSIS_FAILED", f"非贝斯 stem {name} 与原曲时间长度不一致，无法分析。")
                non_bass_audio[name] = stem_audio
            # Chord/chroma analysis uses the non-bass harmonic stems (no old bass, no
            # drums); beat tracking still uses the complete original for a stable groove.
            harmonic_names = [name for name in non_bass_names if name != "drums"]
            if harmonic_names:
                harmonic_mix = np.zeros_like(non_bass_audio[harmonic_names[0]], dtype=np.float32)
                for name in harmonic_names:
                    harmonic_mix += non_bass_audio[name]
            else:
                harmonic_mix = original_audio
            harmony_config = replace(
                DEFAULT_HARMONY_CONFIG,
                sample_rate=settings.harmony_sr,
                # Melody adaptation only needs the beat grid; chord confidence must not
                # block an otherwise valid melody arrangement. It is used as context only.
                harmony_confidence_threshold=0.0 if mode == "melody_bass" else settings.harmony_confidence_threshold,
                key_confidence_threshold=0.0 if mode == "melody_bass" else settings.key_confidence_threshold,
            )
            t = time.perf_counter()
            try:
                # Harmony/beat analysis uses the full original preview (with clean phase and
                # complete chord/bass information). The mix/accompaniment below uses only the
                # separated non-bass stems; the original bass is never included there.
                harmony = HarmonyAnalyzer(harmony_config).analyze(
                    original_audio,
                    sample_rate=sr,
                    duration_sec=duration_sec,
                    chord_audio=harmonic_mix,
                    chord_sample_rate=sr,
                )
            except AppError as exc:
                write_json_atomic(
                    harmony_path,
                    {
                        "version": 1,
                        "format": "music2bass-harmony-v1",
                        "failed": True,
                        "error": {"code": exc.code, "message": exc.message, "details": exc.details},
                    },
                )
                raise
            timings["analyzing"] = round(time.perf_counter() - t, 3)
            write_json_atomic(harmony_path, harmony)
            add_warnings(harmony["warnings"])
            bpm = int(harmony["bpm"])
            time_signature = str(harmony["time_signature"])
            key_estimate = str(harmony["key_estimate"])
            meta["harmony"] = {
                "path": "harmony.json",
                "bpm": bpm,
                "bpm_raw_fit": harmony["bpm_raw_fit"],
                "time_signature": time_signature,
                "key_estimate": key_estimate,
                "harmony_confidence": harmony["harmony_confidence"],
                "key_confidence": harmony["key_confidence"],
                "conservative_mode": harmony["conservative_mode"],
                "chord_count": len(harmony["chords"]),
                "assumptions": harmony["assumptions"],
                "first_downbeat_sec": harmony["first_downbeat_sec"],
                "downbeat_phase": harmony["downbeat_phase"],
                "chroma_source": (harmony.get("analysis") or {}).get("chroma_source"),
            }
            update_job(settings, job_id, bpm=bpm, time_signature=time_signature, key_estimate=key_estimate)
            persist_meta()

            if mode == "bass_remix":
                # ---------- Mode B: deterministic bassline generation ----------
                set_stage("generating_bass", STAGE_PROGRESS["generating_bass"])
                t = time.perf_counter()
                generation = BasslineGenerator(DEFAULT_BASSLINE_CONFIG).generate(
                    beat_times_sec=harmony["beat_times_sec"],
                    downbeat_times_sec=harmony["downbeat_times_sec"],
                    time_signature=time_signature,
                    chords=harmony["chords"],
                    duration_sec=duration_sec,
                    key=harmony["key"],
                )
                timings["generating_bass"] = round(time.perf_counter() - t, 3)
                add_warnings(generation["warnings"])
                notes_for_score = generation["notes"]
                notes_payload = {
                    "version": 1,
                    "format": "music2bass-notes-v1",
                    "mode": "bass_remix",
                    "source": "BasslineGenerator",
                    "duration_sec": duration_sec,
                    "notes": notes_for_score,
                    "generation": generation["meta"],
                    "harmony_ref": "harmony.json",
                    "warnings": generation["warnings"],
                }
                write_json_atomic(notes_path, notes_payload)
                notes_sha = sha256_file(notes_path)
                notes_source = "BasslineGenerator 规则生成事件（直接用于合成与排谱）"
                meta["generation"] = generation["meta"]
                meta["notes"] = {
                    "path": "notes.json",
                    "sha256": notes_sha,
                    "note_count": len(notes_for_score),
                    "source": "BasslineGenerator rule-based events (same events feed synth and score)",
                }
                persist_meta()
            else:
                # ---------- Mode C: melody extraction -> bass adaptation ----------
                if float(harmony.get("harmony_confidence") or 0.0) < 0.5:
                    add_warnings(
                        [
                            {
                                "code": "MELODY_HARMONY_LOW_CONFIDENCE",
                                "message": "和弦/调性置信度较低：主旋律改编仍会继续，但和弦标签不附加到贝斯音符，BPM/拍号网格需试听核对。",
                                "details": {
                                    "harmony_confidence": harmony.get("harmony_confidence"),
                                    "key_estimate": harmony.get("key_estimate"),
                                },
                            }
                        ]
                    )
                set_stage("transcribing", STAGE_PROGRESS["transcribing"])
                t = time.perf_counter()
                melody_sources = transcribe_melody_sources(
                    settings,
                    {name: stem_paths[name] for name in stem_names if name in DEFAULT_MELODY_CONFIG.source_stems},
                    duration_sec=duration_sec,
                    config=DEFAULT_MELODY_CONFIG,
                    progress_callback=lambda p: set_progress(max(60, min(67, 60 + int(p * 0.07)))),
                    stem_rms={item["name"]: float(item["rms"]) for item in separation["separator"]["stems"]},
                )
                timings["transcribing"] = round(time.perf_counter() - t, 3)
                add_warnings(melody_sources["warnings"])
                persist_meta()

                set_stage("arranging", STAGE_PROGRESS["arranging"])
                t = time.perf_counter()
                arrangement = arrange_melody_as_bass(
                    melody_sources,
                    harmony=harmony,
                    duration_sec=duration_sec,
                    config=DEFAULT_MELODY_CONFIG,
                )
                timings["arranging"] = round(time.perf_counter() - t, 3)
                add_warnings(arrangement["warnings"])
                write_json_atomic(melody_path, arrangement["melody"])
                write_json_atomic(arrangement_path, arrangement["arrangement"])
                notes_for_score = arrangement["notes"]
                notes_payload = {
                    "version": 1,
                    "format": "music2bass-notes-v1",
                    "mode": "melody_bass",
                    "source": "MelodyBassArranger",
                    "duration_sec": duration_sec,
                    "notes": notes_for_score,
                    "generation": arrangement["meta"],
                    "melody_ref": "melody.json",
                    "arrangement_ref": "arrangement.json",
                    "harmony_ref": "harmony.json",
                    "warnings": arrangement["warnings"],
                }
                write_json_atomic(notes_path, notes_payload)
                notes_sha = sha256_file(notes_path)
                notes_source = "主旋律提取 → 上声部加权区间 DP → 贝斯音区折叠（直接用于合成与排谱）"
                meta["arrangement"] = arrangement["meta"]
                meta["melody"] = {
                    "path": "melody.json",
                    "source_stem": arrangement["meta"]["source_stem"],
                    "candidate_stems": [item["stem"] for item in arrangement["meta"]["candidate_scores"]],
                    "selected_melody_count": arrangement["meta"]["source_melody_count"],
                    "excluded": arrangement["melody"].get("excluded", {}),
                }
                meta["notes"] = {
                    "path": "notes.json",
                    "sha256": notes_sha,
                    "note_count": len(notes_for_score),
                    "source": "MelodyBassArranger: main-melody transcription -> octave adaptation (same events feed synth and score)",
                }
                persist_meta()

            # ---------- Mode B: synthesis + gain-safe mix ----------
            set_stage("mixing", STAGE_PROGRESS["mixing"])
            t = time.perf_counter()
            synth_config = replace(DEFAULT_SYNTH_CONFIG, sample_rate=settings.sample_rate)
            generated_bass, synth_meta = render_bassline(
                notes_for_score, duration_sec=duration_sec, config=synth_config
            )
            timings["synth_render"] = round(time.perf_counter() - t, 3)
            t = time.perf_counter()
            mix_result = mix_accompaniment_and_bass(
                non_bass_audio,
                generated_bass,
                events=notes_for_score,
                sample_rate=settings.sample_rate,
                peak_limit=settings.mix_peak_limit,
                bass_rms_ratio=settings.bass_rms_ratio,
                bass_peak_cap=settings.bass_peak_cap,
            )
            timings["mixing"] = round(time.perf_counter() - t, 3)
            add_warnings(mix_result["warnings"])
            write_wav_pcm16(job_dir / "generated_bass.wav", mix_result["generated_bass"], settings.sample_rate)
            write_wav_pcm16(job_dir / "accompaniment.wav", mix_result["accompaniment"], settings.sample_rate)
            write_wav_pcm16(job_dir / "bass_version.wav", mix_result["bass_version"], settings.sample_rate)

            # Verify the actual delivered PCM16 files (not just in-memory arrays).
            report = dict(mix_result["report"])
            file_validation: dict[str, Any] = {}
            for name in ("generated_bass", "accompaniment", "bass_version"):
                path = job_dir / f"{name}.wav"
                info = wav_info(path)
                if (
                    info["subtype"] != "PCM_16"
                    or info["samplerate"] != settings.sample_rate
                    or info["channels"] != 2
                    or info["frames"] != frame_count
                ):
                    raise AppError(
                        "MIX_VALIDATION_FAILED",
                        f"混音交付物 {name}.wav 的 PCM/采样率/声道/时长校验失败。",
                        details={"file": f"{name}.wav", "info": info},
                    )
                _, check_audio = read_audio(path)
                file_peak = peak(check_audio)
                file_rms = rms(check_audio)
                if not np.all(np.isfinite(check_audio)):
                    raise AppError("MIX_VALIDATION_FAILED", f"混音交付物 {name}.wav 含有非有限采样。")
                if file_peak >= 0.999 or file_rms < 1e-5:
                    raise AppError(
                        "MIX_VALIDATION_FAILED",
                        f"混音交付物 {name}.wav 非静音/无硬削波校验失败。",
                        details={"file": f"{name}.wav", "peak": file_peak, "rms": file_rms},
                    )
                file_validation[name] = {
                    "frames": info["frames"],
                    "duration_sec": round(info["duration"], 6),
                    "subtype": info["subtype"],
                    "channels": info["channels"],
                    "samplerate": info["samplerate"],
                    "peak": round(file_peak, 6),
                    "rms": round(file_rms, 6),
                    "hard_clipping": bool(file_peak >= 0.999),
                    "non_silent": bool(file_rms >= 1e-5),
                }
            _, acc_file = read_audio(job_dir / "accompaniment.wav")
            _, bass_file = read_audio(job_dir / "generated_bass.wav")
            _, mix_file = read_audio(job_dir / "bass_version.wav")
            identity_error = float(
                np.max(np.abs(mix_file.astype(np.float64) - (acc_file.astype(np.float64) + bass_file.astype(np.float64))))
            )
            if identity_error > 4.0 / 32768.0:
                raise AppError(
                    "MIX_VALIDATION_FAILED",
                    "bass_version.wav 与 accompaniment.wav + generated_bass.wav 的 PCM 恒等式校验失败。",
                    details={"max_abs_error": identity_error},
                )
            if file_validation["bass_version"]["peak"] > settings.mix_peak_limit + 2.0 / 32768.0:
                raise AppError("MIX_VALIDATION_FAILED", "bass_version.wav 峰值超过安全余量。")
            report["file_validation"] = file_validation
            report["pcm_identity_after_write_max_error"] = round(identity_error, 8)
            report["pcm_identity_after_write_threshold"] = round(4.0 / 32768.0, 8)
            report["non_bass_stems_used"] = non_bass_names
            report["original_bass_stem_excluded"] = "bass"
            report["all_non_bass_stems_present"] = set(non_bass_names) == set(stem_names) - {"bass"}
            write_json_atomic(mix_report_path, report)
            meta["synthesis"] = synth_meta
            meta["mixing"] = {k: v for k, v in report.items() if k != "file_validation"}
            meta["mixing"]["file_validation"] = file_validation
            persist_meta()

        # ---------- shared scoring + GP export + read-back validation ----------
        if notes_for_score is None or bpm is None or time_signature is None or not notes_sha:
            raise RuntimeError("pipeline reached scoring without target notes")
        set_stage("scoring", STAGE_PROGRESS["scoring"])
        t = time.perf_counter()
        title, subtitle, track_name = _score_titles(mode, job["original_filename"])
        score = build_score(
            notes_for_score,
            duration_sec=duration_sec,
            bpm=bpm,
            time_signature=time_signature,
            mode=mode,
            title=title,
            subtitle=subtitle,
            track_name=track_name,
            max_fret=24,
            out_of_range_policy="error",
            source_notes_sha256=notes_sha,
        )
        timings["scoring"] = round(time.perf_counter() - t, 3)
        add_warnings(score["warnings"])
        score["warnings"] = list(score["warnings"])
        write_json_atomic(score_path, score)
        persist_meta()

        set_stage("exporting", STAGE_PROGRESS["exporting"])
        t = time.perf_counter()
        validation = export_and_validate_gp(
            settings,
            score_path=score_path,
            output_gp=gp_path,
            report_path=gp_report_path,
        )
        timings["exporting"] = round(time.perf_counter() - t, 3)
        validation["checked_at"] = now_iso()
        write_json_atomic(gp_report_path, validation)
        node_report = validation["node"]
        container = validation["container"]
        meta["score"] = {
            "notes_file": "notes.json",
            "source_notes_sha256": notes_sha,
            "notes_source": notes_source,
            "bpm": bpm,
            "bpm_source": "user rescore/default grid" if mode == "stems" else "harmony analysis",
            "time_signature": time_signature,
            "max_fret": 24,
            "out_of_range_policy": "error",
            "bar_count": score["bar_count"],
            "logical_note_count": score["logical_note_count"],
            "notated_segment_count": score["notated_segment_count"],
            "notated_beat_count": node_report["notated_beat_count"],
            "note_attack_count": node_report["note_attack_count"],
            "score_sha256": sha256_file(score_path),
            "gp_sha256": sha256_file(gp_path),
            "gp_export": {
                "validated": True,
                "alphatab_version": node_report.get("alphatab_version"),
                "checks_count": node_report.get("checks_count"),
                "pitch_string_fret_checks": node_report.get("pitch_string_fret_checks"),
                "track_count": node_report.get("track_count"),
                "string_count": node_report.get("string_count"),
                "tuning_low_to_high": node_report.get("tuning_low_to_high"),
                "tuning_high_to_low": node_report.get("tuning_high_to_low"),
                "show_tablature": node_report.get("show_tablature"),
                "show_standard_notation": node_report.get("show_standard_notation"),
                "gp_version": container.get("gp_version"),
                "encoding": container.get("encoding"),
                "gpif_track_count": container.get("gpif_track_count"),
                "zip_readable": container.get("zip_readable"),
                "gpif_xml_valid": container.get("gpif_xml_valid"),
            },
        }
        meta["rescoring"] = {
            "revision": 1,
            "max_fret": 24,
            "out_of_range_policy": "error",
            "changed_audio": False,
        }
        if mode == "stems":
            make_stems_zip(settings, job_id, stem_names)
        _register_success_artifacts(settings, job_id, mode, stem_names)
        timings["total_before_terminal"] = round(time.perf_counter() - total_started, 3)
        meta["stage_history"].append({"stage": "succeeded", "progress": 100, "at": now_iso()})
        update_job(
            settings,
            job_id,
            status="succeeded",
            stage="succeeded",
            progress=100,
            error_code=None,
            error_stage=None,
            error_message=None,
            error_details=None,
            warnings=ctx["warnings"],
            bpm=bpm,
            time_signature=time_signature,
            key_estimate=key_estimate,
            note_count=score["note_count"],
            stem_count=len(stem_names),
            score_revision=1,
            finished_at=now_iso(),
            meta=meta,
        )
        write_json_atomic(job_dir / "processing.json", {"job_id": job_id, "mode": mode, "meta": meta, "warnings": ctx["warnings"]})
        _log(job_dir, "succeeded")
        return True
    except AppError as exc:
        stage = exc.stage or current_stage
        if exc.code == "NO_BASS_DETECTED" and not notes_path.exists():
            write_json_atomic(
                notes_path,
                {
                    "version": 1,
                    "format": "music2bass-notes-v1",
                    "mode": mode,
                    "notes": [],
                    "filtering": (exc.details or {}).get("filtering", {}),
                    "warnings": [],
                },
            )
        timings["total_before_terminal"] = round(time.perf_counter() - total_started, 3)
        _log(job_dir, f"FAILED stage={stage} code={exc.code} message={exc.message}")
        _log(job_dir, traceback.format_exc())
        _fail_job(
            settings,
            job_id,
            stage=stage,
            code=exc.code,
            message=exc.message,
            details=exc.details,
            meta=meta,
        )
        write_json_atomic(job_dir / "processing.json", {"job_id": job_id, "mode": mode, "failed": True, "error": {"code": exc.code, "stage": stage, "message": exc.message}, "meta": meta})
        return False
    except Exception:
        stage = current_stage
        code, message = GENERIC_STAGE_ERRORS.get(
            stage, ("PROCESSING_FAILED", "任务处理过程中发生内部错误，未能完成。")
        )
        timings["total_before_terminal"] = round(time.perf_counter() - total_started, 3)
        _log(job_dir, f"FAILED stage={stage} code={code} unexpected exception\n{traceback.format_exc()}")
        _fail_job(
            settings,
            job_id,
            stage=stage,
            code=code,
            message=message,
            details=None,
            meta=meta,
        )
        write_json_atomic(job_dir / "processing.json", {"job_id": job_id, "mode": mode, "failed": True, "error": {"code": code, "stage": stage, "message": message}, "meta": meta})
        return False


# ---------------- rescore (no separation, analysis, transcription, synth or mixing) ----------------
_RESCORE_LOCK_GUARD = threading.Lock()
_RESCORE_LOCKS: dict[str, threading.Lock] = {}


def _rescore_lock(job_id: str) -> threading.Lock:
    with _RESCORE_LOCK_GUARD:
        lock = _RESCORE_LOCKS.get(job_id)
        if lock is None:
            lock = threading.Lock()
            _RESCORE_LOCKS[job_id] = lock
        return lock


def rescore_job(
    settings: Settings,
    job_id: str,
    *,
    bpm: Any,
    time_signature: Any,
    max_fret: Any = 24,
    octave_up: bool = False,
) -> dict[str, Any]:
    """Re-quantize, re-finger and re-export from the existing notes.json only."""
    with _rescore_lock(job_id):
        job = get_job(settings, job_id)
        if job is None:
            raise AppError("JOB_NOT_FOUND", "找不到该任务。")
        if job["status"] != "succeeded":
            raise AppError(
                "JOB_NOT_SUCCEEDED",
                "只有已成功的任务才可重新排谱；失败或处理中任务没有可重排的谱面。",
                details={"status": job["status"]},
            )
        job_dir = settings.job_dir(job_id)
        notes_path = job_dir / "notes.json"
        if not notes_path.is_file():
            raise AppError("NOTES_MISSING", "任务的 notes.json 缺失，无法仅重排谱面。")
        notes_bytes_before = notes_path.read_bytes()
        notes_sha_before = hashlib.sha256(notes_bytes_before).hexdigest()
        notes_before_stat = notes_path.stat()
        try:
            notes_payload = json.loads(notes_bytes_before.decode("utf-8"))
            notes = notes_payload["notes"]
        except Exception as exc:
            raise AppError("NOTES_INVALID", "notes.json 无法解析，不能重排谱面。") from exc
        # Validate parameters before touching any files.
        try:
            max_fret_int = int(max_fret)
        except (TypeError, ValueError) as exc:
            raise AppError("INVALID_MAX_FRET", "最大品数需为 0–24 的整数。") from exc
        if isinstance(max_fret, bool) or float(max_fret) != float(max_fret_int) or not (0 <= max_fret_int <= 24):
            raise AppError("INVALID_MAX_FRET", "最大品数需为 0–24 的整数。")
        ts_text = str(time_signature).strip()
        parse_time_signature(ts_text)
        policy = "octave_up" if bool(octave_up) else "error"
        title, subtitle, track_name = _score_titles(job["mode"], job["original_filename"])
        old_meta = dict(job.get("meta") or {})
        old_revision = int(job.get("score_revision") or 0)
        new_revision = old_revision + 1
        rescore_info = {
            "revision": new_revision,
            "requested_bpm": bpm,
            "requested_time_signature": ts_text,
            "max_fret": max_fret_int,
            "octave_up": bool(octave_up),
            "out_of_range_policy": policy,
            "rescored_at": now_iso(),
            "changed_audio": False,
            "notes_sha256_before": notes_sha_before,
        }
        try:
            new_score = build_score(
                notes,
                duration_sec=float(job["duration_sec"]),
                bpm=bpm,
                time_signature=ts_text,
                mode=job["mode"],
                title=title,
                subtitle=subtitle,
                track_name=track_name,
                max_fret=max_fret_int,
                out_of_range_policy=policy,
                rescore=rescore_info,
                source_notes_sha256=notes_sha_before,
            )
        except AppError:
            raise
        suffix = f".rescore-{new_revision}"
        temp_score = job_dir / f"score{suffix}.json"
        temp_gp = job_dir / f"bass{suffix}.gp"
        temp_report = job_dir / f"gp_validation{suffix}.json"
        try:
            write_json_atomic(temp_score, new_score)
            validation = export_and_validate_gp(
                settings, score_path=temp_score, output_gp=temp_gp, report_path=temp_report
            )
            validation["checked_at"] = now_iso()
            write_json_atomic(temp_report, validation)
            # All validation passed: atomically replace public score artifacts.
            # notes.json and all audio files are never opened for writing here.
            os.replace(temp_score, job_dir / "score.json")
            os.replace(temp_gp, job_dir / "bass.gp")
            os.replace(temp_report, job_dir / "gp_validation.json")
        except AppError as exc:
            _log(job_dir, f"rescore FAILED code={exc.code} message={exc.message}")
            raise
        finally:
            for temp in (temp_score, temp_gp, temp_report, temp_report.with_name(temp_report.stem + ".node.json")):
                if temp.exists():
                    try:
                        temp.unlink()
                    except OSError:
                        pass

        # Refresh metadata + artifacts. Audio/notes artifacts are unchanged; GP/score/report sizes are refreshed.
        new_meta = dict(old_meta)
        node_report = validation["node"]
        container = validation["container"]
        new_meta["rescoring"] = rescore_info
        new_meta["score"] = {
            **(old_meta.get("score") or {}),
            "bpm": new_score["bpm"],
            "time_signature": new_score["time_signature"],
            "max_fret": max_fret_int,
            "out_of_range_policy": policy,
            "bar_count": new_score["bar_count"],
            "logical_note_count": new_score["logical_note_count"],
            "notated_segment_count": new_score["notated_segment_count"],
            "notated_beat_count": node_report["notated_beat_count"],
            "note_attack_count": node_report["note_attack_count"],
            "score_sha256": sha256_file(job_dir / "score.json"),
            "gp_sha256": sha256_file(job_dir / "bass.gp"),
            "gp_export": {
                "validated": True,
                "alphatab_version": node_report.get("alphatab_version"),
                "checks_count": node_report.get("checks_count"),
                "pitch_string_fret_checks": node_report.get("pitch_string_fret_checks"),
                "track_count": node_report.get("track_count"),
                "string_count": node_report.get("string_count"),
                "tuning_low_to_high": node_report.get("tuning_low_to_high"),
                "tuning_high_to_low": node_report.get("tuning_high_to_low"),
                "show_tablature": node_report.get("show_tablature"),
                "show_standard_notation": node_report.get("show_standard_notation"),
                "gp_version": container.get("gp_version"),
                "encoding": container.get("encoding"),
                "gpif_track_count": container.get("gpif_track_count"),
                "zip_readable": container.get("zip_readable"),
                "gpif_xml_valid": container.get("gpif_xml_valid"),
            },
        }
        update_job(
            settings,
            job_id,
            bpm=new_score["bpm"],
            time_signature=new_score["time_signature"],
            note_count=new_score["note_count"],
            score_revision=new_revision,
            meta=new_meta,
        )
        append_warnings(settings, job_id, new_score["warnings"])
        for name in ("bass_gp", "score_json", "gp_validation_json"):
            register_spec_artifact(settings, job_id, name)
        # Hard invariant: notes.json bytes/mtime must be untouched.
        notes_after = notes_path.read_bytes()
        notes_after_stat = notes_path.stat()
        if (
            hashlib.sha256(notes_after).hexdigest() != notes_sha_before
            or notes_after_stat.st_mtime_ns != notes_before_stat.st_mtime_ns
        ):
            raise AppError(
                "RESCORE_INVARIANT_FAILED",
                "重排后发现 notes.json 被改动，这违反“仅重排谱面”的约束；请检查磁盘与并发写入。",
            )
        _log(
            job_dir,
            f"rescore succeeded revision={new_revision} bpm={new_score['bpm']} ts={new_score['time_signature']} max_fret={max_fret_int}",
        )
        updated = get_job(settings, job_id)
        assert updated is not None
        return updated
