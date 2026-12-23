from __future__ import annotations

import importlib.util
import json
import logging
import mimetypes
import os
import re
import shutil
import sqlite3
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict

from .audio import ffmpeg_version, normalize_to_wav, run_command, wav_info
from .config import (
    DependencyError,
    Settings,
    find_demucs_weight,
    resolve_ffmpeg,
    resolve_node,
)
from .constants import (
    MODES,
    MODE_LABELS,
    OPEN_MIDI,
    STAGE_LABELS,
    STAGES_BY_MODE,
    STEM_LABELS,
    STRING_NAMES,
    TUNING_NAME,
    mode_label,
    note_name,
)
from .database import (
    create_job,
    get_artifact,
    get_job,
    init_db,
    list_artifacts,
    recover_interrupted_jobs,
)
from .errors import AppError
from .gp_export import check_gp_dependencies
from .pipeline import GROUP_LABELS, register_spec_artifact, rescore_job

logger = logging.getLogger("music2bass.api")

ARTIFACT_NAME_RE = re.compile(r"^[a-z0-9_]{1,64}$")
ALLOWED_EXTENSIONS = {"wav", "mp3", "flac", "m4a", "ogg"}
UPLOAD_CHUNK_BYTES = 1024 * 1024


class RescoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bpm: Any
    time_signature: Any = "4/4"
    max_fret: Any = 24
    octave_up: bool = False


def _safe_display_filename(raw: Optional[str]) -> str:
    name = (raw or "upload").replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ord(ch) >= 32 and ch != "\x7f").strip()
    if not name:
        name = "upload"
    if len(name) > 240:
        stem = Path(name).stem[:180]
        suffix = Path(name).suffix[:20]
        name = stem + suffix
    return name


def _dependency_status(settings: Settings) -> dict[str, Any]:
    deps: dict[str, Any] = {}
    try:
        ffmpeg = resolve_ffmpeg(settings)
        version_line = ffmpeg_version(settings)
        deps["ffmpeg"] = {"ok": True, "version": version_line, "path": ffmpeg}
    except Exception as exc:
        deps["ffmpeg"] = {"ok": False, "error": str(exc)}
    try:
        node = resolve_node(settings)
        result = run_command([node, "--version"], timeout=10)
        deps["node"] = {
            "ok": result.returncode == 0,
            "version": (result.stdout or "").strip(),
            "path": node,
        }
    except Exception as exc:
        deps["node"] = {"ok": False, "error": str(exc)}
    package_json = settings.node_modules_dir / "@coderline" / "alphatab" / "package.json"
    vendor_js = settings.frontend_dir / "vendor" / "alphatab" / "alphaTab.min.js"
    vendor_font = settings.frontend_dir / "vendor" / "alphatab" / "font" / "Bravura.woff2"
    alpha_version = None
    if package_json.is_file():
        try:
            alpha_version = json.loads(package_json.read_text(encoding="utf-8")).get("version")
        except Exception:
            alpha_version = None
    deps["alphatab"] = {
        "ok": bool(package_json.is_file() and vendor_js.is_file() and vendor_font.is_file() and alpha_version),
        "version": alpha_version,
        "package_present": package_json.is_file(),
        "browser_bundle_present": vendor_js.is_file(),
        "font_present": vendor_font.is_file(),
        "browser_bundle_path": "frontend/vendor/alphatab/alphaTab.min.js",
    }
    weight = find_demucs_weight(settings.demucs_cache_dir)
    demucs_pkg = importlib.util.find_spec("demucs") is not None
    torch_pkg = importlib.util.find_spec("torch") is not None
    deps["demucs"] = {
        "ok": bool(demucs_pkg and torch_pkg and weight is not None),
        "package_present": demucs_pkg,
        "torch_present": torch_pkg,
        "model": settings.demucs_model,
        "weights_present": weight is not None,
        "weights_path": str(weight) if weight else None,
        "cache_dir": str(settings.demucs_cache_dir),
        "device_configured": settings.demucs_device,
    }
    bp_model = settings.basic_pitch_model_path
    bp_pkg = importlib.util.find_spec("basic_pitch") is not None
    ort_pkg = importlib.util.find_spec("onnxruntime") is not None
    deps["basic_pitch"] = {
        "ok": bool(bp_pkg and ort_pkg and bp_model.is_file()),
        "package_present": bp_pkg,
        "onnxruntime_present": ort_pkg,
        "weights_present": bp_model.is_file(),
        "weights_path": "models/basic_pitch/nmp.onnx",
        "model_expected_sha256": "2c3c1d144bfa61ad236e92e169c13535c880469a12a047d4e73451f2c059a0ec",
        "threshold_policy": "onset 0.5 / frame 0.3 / min 60 ms (configurable by environment/settings)",
    }
    needed = ("librosa", "soundfile", "scipy", "numpy", "onnxruntime")
    present = {name: importlib.util.find_spec(name) is not None for name in needed}
    deps["audio_stack"] = {
        "ok": all(present[name] for name in ("librosa", "soundfile", "scipy", "numpy")),
        "packages": present,
        "harmony_engine": "librosa chroma_cqt + 24 triad templates + Viterbi",
        "synth_engine": "local deterministic additive oscillator / tanh drive / ADSR / lowpass",
    }
    try:
        conn = sqlite3.connect(str(settings.db_path))
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        deps["database"] = {
            "ok": True,
            "engine": "SQLite WAL",
            "path": str(settings.db_path),
        }
    except Exception as exc:
        deps["database"] = {"ok": False, "error": str(exc)}
    return deps


def _missing_for_mode(settings: Settings, mode: str) -> list[str]:
    deps = _dependency_status(settings)
    required = ["ffmpeg", "node", "alphatab", "demucs", "audio_stack", "database"]
    if mode in ("stems", "melody_bass"):
        required.append("basic_pitch")
    return [name for name in required if not deps.get(name, {}).get("ok")]


def _artifact_public(job_id: str, artifact: dict[str, Any], revision: int = 0) -> dict[str, Any]:
    url = f"/api/jobs/{job_id}/artifacts/{artifact['name']}"
    is_audio = artifact["type"] == "audio"
    return {
        "key": artifact["key"],
        "name": artifact["name"],
        "label": artifact["label"],
        "type": artifact["type"],
        "format": artifact["format"],
        "group": artifact["group"],
        "group_label": GROUP_LABELS.get(artifact["group"], artifact["group"]),
        "content_type": artifact["content_type"],
        "filename": artifact["filename"],
        "description": artifact["description"],
        "size_bytes": artifact["size_bytes"],
        "download_url": url,
        "preview_url": url if is_audio else None,
        "is_audio": is_audio,
        "revision": revision if artifact["name"] in {"bass_gp", "score_json", "gp_validation_json"} else 0,
    }


def public_job(settings: Settings, job: dict[str, Any]) -> dict[str, Any]:
    meta = job.get("meta") or {}
    history = meta.get("stage_history") or []
    stages = [
        {
            "key": key,
            "label": STAGE_LABELS[key],
            "progress": 100 if key == "succeeded" else None,
        }
        for key in STAGES_BY_MODE[job["mode"]]
    ]
    return {
        "id": job["id"],
        "mode": job["mode"],
        "mode_label": mode_label(job["mode"]),
        "status": job["status"],
        "stage": job["stage"],
        "current_stage": job["stage"],
        "stage_label": STAGE_LABELS.get(job["stage"], job["stage"]),
        "progress": job["progress"],
        "original_filename": job["original_filename"],
        "duration_sec": job["duration_sec"],
        "bpm": job["bpm"],
        "time_signature": job["time_signature"],
        "key_estimate": job["key_estimate"],
        "note_count": job["note_count"],
        "stem_count": job["stem_count"],
        "score_revision": job["score_revision"],
        "error": job["error"],
        "warnings": job["warnings"],
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
        "started_at": job["started_at"],
        "finished_at": job["finished_at"],
        "stages": stages,
        "stage_history": history,
        "result_url": f"/api/jobs/{job['id']}/result" if job["status"] == "succeeded" else None,
        "rescore_url": f"/api/jobs/{job['id']}/rescore" if job["status"] == "succeeded" else None,
    }


def build_result(settings: Settings, job: dict[str, Any]) -> dict[str, Any]:
    job_id = job["id"]
    artifacts = list_artifacts(settings, job_id)
    revision = int(job.get("score_revision") or 0)
    public_artifacts = [_artifact_public(job_id, item, revision) for item in artifacts]
    groups_order = ["original", "stems", "remix", "score", "data"]
    groups = []
    for key in groups_order:
        items = [item for item in public_artifacts if item["group"] == key]
        if items:
            groups.append(
                {"key": key, "label": GROUP_LABELS.get(key, key), "artifacts": items}
            )
    job_dir = settings.job_dir(job_id)
    score: dict[str, Any] = {}
    try:
        score_path = job_dir / "score.json"
        if score_path.is_file():
            score = json.loads(score_path.read_text(encoding="utf-8"))
    except Exception:
        score = {}
    harmony_summary: Optional[dict[str, Any]] = None
    if job["mode"] != "stems" and (job_dir / "harmony.json").is_file():
        try:
            harmony = json.loads((job_dir / "harmony.json").read_text(encoding="utf-8"))
            harmony_summary = {
                "bpm": harmony.get("bpm"),
                "bpm_raw_fit": harmony.get("bpm_raw_fit"),
                "time_signature": harmony.get("time_signature"),
                "key": harmony.get("key"),
                "key_estimate": harmony.get("key_estimate"),
                "harmony_confidence": harmony.get("harmony_confidence"),
                "key_confidence": harmony.get("key_confidence"),
                "conservative_mode": harmony.get("conservative_mode"),
                "low_confidence": harmony.get("low_confidence"),
                "chord_count": len(harmony.get("chords") or []),
                "chords": harmony.get("chords"),
                "assumptions": harmony.get("assumptions"),
                "bpm_source": harmony.get("bpm_source"),
                "first_beat_sec": harmony.get("first_beat_sec"),
                "first_downbeat_sec": harmony.get("first_downbeat_sec"),
                "downbeat_phase": harmony.get("downbeat_phase"),
            }
        except Exception:
            harmony_summary = None
    arrangement_summary: Optional[dict[str, Any]] = None
    if job["mode"] == "melody_bass" and (job_dir / "arrangement.json").is_file():
        try:
            arrangement = json.loads((job_dir / "arrangement.json").read_text(encoding="utf-8"))
            arrangement_summary = {
                "source_stem": arrangement.get("source_stem"),
                "source_label": arrangement.get("source_label"),
                "source_melody_count": arrangement.get("source_melody_count"),
                "output_note_count": arrangement.get("output_note_count"),
                "mapping": arrangement.get("mapping"),
                "candidate_scores": arrangement.get("candidate_scores"),
                "strategy": arrangement.get("strategy"),
            }
        except Exception:
            arrangement_summary = None
    meta = job.get("meta") or {}
    source_meta = dict(meta)
    source_meta.pop("stage_history", None)
    mode = job["mode"]
    bpm = int(score.get("bpm") or job.get("bpm") or 0) if (score or job.get("bpm")) else None
    time_signature = score.get("time_signature") or job.get("time_signature")
    note_count = job.get("note_count")
    if note_count is None:
        note_count = score.get("note_count")
    tuning = {
        "name": TUNING_NAME,
        "open_midi": list(OPEN_MIDI),
        "strings": [
            {"index": i, "name": STRING_NAMES[i], "midi": OPEN_MIDI[i]} for i in range(4)
        ],
        "display": "E1 A1 D2 G2（从低到高）",
    }
    audio_keys_expected = (
        ["original", "stem_vocals", "stem_drums", "stem_bass", "stem_guitar", "stem_piano", "stem_other"]
        if mode == "stems"
        else ["original", "bass_version", "generated_bass", "accompaniment"]
    )
    audio_keys_present = [a["key"] for a in public_artifacts if a["is_audio"]]
    return {
        "job_id": job_id,
        "mode": mode,
        "mode_label": mode_label(mode),
        "status": "succeeded",
        "original_filename": job["original_filename"],
        "duration_sec": job["duration_sec"],
        "bpm": bpm,
        "time_signature": time_signature,
        "tuning": tuning,
        "note_count": int(note_count) if note_count is not None else 0,
        "logical_note_count": score.get("logical_note_count", note_count),
        "notated_segment_count": score.get("notated_segment_count"),
        "bar_count": score.get("bar_count"),
        "note_source": (meta.get("score") or {}).get("notes_source"),
        "key": (harmony_summary or {}).get("key"),
        "key_estimate": (harmony_summary or {}).get("key_estimate") or job.get("key_estimate"),
        "harmony_confidence": (harmony_summary or {}).get("harmony_confidence"),
        "key_confidence": (harmony_summary or {}).get("key_confidence"),
        "conservative_mode": bool((harmony_summary or {}).get("conservative_mode", False)),
        "low_harmony_confidence": bool((harmony_summary or {}).get("low_confidence", False)),
        "harmony": harmony_summary,
        "arrangement": arrangement_summary,
        "auto_arrangement_notice": (
            "自动编配初稿，可试听后下载。这是规则型低音编配初稿，不是专业编曲或生成式音乐模型；"
            "仅自动改写低音层，保留原曲人声、主旋律、和弦伴奏与鼓，不保证达到人工成品品质。"
            if mode == "bass_remix"
            else (
                "主旋律自动改编初稿，可试听后下载。系统从分离出的旋律音轨中用 Basic Pitch 估计上声部主旋律，"
                "再折叠到四弦贝斯音区；不是人工扒谱，自动提取可能受和声、泛音、八度误判或分轨串扰影响，"
                "不保证每个音都与原曲主旋律一致。"
                if mode == "melody_bass"
                else None
            )
        ),
        "score_notice": (
            "本谱面基于 BasslineGenerator 新生成的贝斯线事件，不是原曲贝斯转录；事件直接用于合成与排谱。"
            if mode == "bass_remix"
            else (
                "本谱面由自动提取的主旋律候选经八度折叠改编为贝斯线，不是原曲贝斯转录；事件直接用于合成与排谱。"
                if mode == "melody_bass"
                else "本谱面基于分离出的原贝斯轨经 Basic Pitch 转录的目标事件。"
            )
        ),
        "warnings": job["warnings"],
        "artifacts": public_artifacts,
        "groups": groups,
        "preview_info": {
            "native_audio_elements": True,
            "ab_comparison": mode in ("bass_remix", "melody_bass"),
            "audio_keys_expected": audio_keys_expected,
            "audio_keys_present": audio_keys_present,
            "range_supported": True,
            "mode_notice": (
                "A = 原曲；B = Bass Version 改写版。切换时保持播放位置与播放状态。"
                if mode == "bass_remix"
                else (
                    "A = 原曲；B = 主旋律 Bass 改编版。切换时保持播放位置与播放状态。"
                    if mode == "melody_bass"
                    else "原曲与每个分离音轨均可独立试听和下载。"
                )
            ),
        },
        "score_revision": revision,
        "rescoring": meta.get("rescoring"),
        "processing": source_meta,
        "notes_sha256": (meta.get("notes") or {}).get("sha256"),
        "generated_at": job.get("finished_at"),
    }


def _status_for_app_error(error: AppError) -> int:
    if error.code in {"JOB_NOT_FOUND", "ARTIFACT_NOT_FOUND"}:
        return 404
    if error.code in {"JOB_NOT_SUCCEEDED", "RESCORE_CONFLICT"}:
        return 409
    if error.code in {
        "INVALID_BPM",
        "INVALID_TIME_SIGNATURE",
        "INVALID_MAX_FRET",
        "INVALID_OUT_OF_RANGE_POLICY",
        "OUT_OF_RANGE_NOTES",
        "INVALID_OCTAVE_UP",
    }:
        return 422
    return 500


def _parse_range_header(header: str, size: int) -> tuple[int, int]:
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not match:
        raise ValueError("unsupported range syntax")
    left, right = match.group(1), match.group(2)
    if not left and not right:
        raise ValueError("empty range")
    if left:
        start = int(left)
        end = int(right) if right else size - 1
    else:
        suffix = int(right)
        if suffix <= 0:
            raise ValueError("invalid suffix range")
        start = max(0, size - suffix)
        end = size - 1
    if start >= size or end < start:
        raise ValueError("range not satisfiable")
    return start, min(end, size - 1)


def _content_disposition(disposition: str, artifact: dict[str, Any]) -> str:
    """RFC 6266/RFC 5987 header supporting both copied Unicode and ASCII-only filenames."""
    filename = str(artifact.get("filename") or artifact.get("name") or "download")
    ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "_", filename.encode("ascii", "ignore").decode("ascii")).strip("._")
    if not ascii_name:
        ascii_name = f"music2bass_{artifact.get('name', 'download')}.{artifact.get('format', 'bin')}"
    if ascii_name == filename:
        return f'{disposition}; filename="{ascii_name}"'
    return f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or Settings.from_env()
    init_db(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db(settings)
        recovered = recover_interrupted_jobs(settings)
        if recovered:
            logger.warning("Marked interrupted jobs as failed at API startup: %s", recovered)
        yield

    app = FastAPI(
        title="Music2Bass",
        version="0.1.2",
        description="Local dual-mode stem separation and rule-based Bass Version remix with four-string tab preview.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.recovered_on_startup = []

    @app.middleware("http")
    async def security_and_cache_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        path = request.url.path
        if path.startswith("/api/") and "/artifacts/" not in path:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError):
        return JSONResponse(
            status_code=_status_for_app_error(exc),
            content={"detail": exc.as_dict()},
        )

    @app.exception_handler(Exception)
    async def unexpected_error_handler(request: Request, exc: Exception):
        logger.exception("Unhandled API error on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={
                "detail": {
                    "code": "INTERNAL_ERROR",
                    "message": "服务器内部错误，未能完成请求。详细技术信息仅写入本机日志。",
                    "details": None,
                }
            },
        )

    @app.get("/", include_in_schema=False)
    async def index():
        index_path = settings.frontend_dir / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=503, detail="前端文件 frontend/index.html 缺失。")
        return FileResponse(index_path, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})

    if settings.frontend_dir.is_dir():
        app.mount(
            "/static",
            StaticFiles(directory=str(settings.frontend_dir), html=False),
            name="static",
        )
    else:
        settings.frontend_dir.mkdir(parents=True, exist_ok=True)
        app.mount("/static", StaticFiles(directory=str(settings.frontend_dir), html=False), name="static")

    @app.get("/health")
    def health():
        deps = _dependency_status(settings)
        core_ready = all(
            deps.get(k, {}).get("ok")
            for k in ("ffmpeg", "node", "alphatab", "demucs", "audio_stack", "database")
        )
        stems_ready = core_ready and deps.get("basic_pitch", {}).get("ok", False)
        return {
            "status": "ok" if (core_ready and stems_ready) else "degraded",
            "api": "ok",
            "service": "Music2Bass",
            "version": "0.2.0",
            "ready": {
                "core": core_ready,
                "stems": bool(stems_ready),
                "bass_remix": bool(core_ready),
                "melody_bass": bool(stems_ready),
            },
            "dependencies": deps,
            "limits": {
                "max_upload_mb": settings.max_upload_mb,
                "min_duration_sec": settings.min_duration_sec,
                "max_duration_sec": settings.max_duration_sec,
                "formats": sorted(ALLOWED_EXTENSIONS),
                "workers": 1,
            },
            "modes": {
                "stems": bool(stems_ready),
                "bass_remix": bool(core_ready),
                "melody_bass": bool(stems_ready),
            },
            "notes": "模型权重保存在本机 models/ 缓存中；首次运行耗时与离线运行方式见 README。",
        }

    @app.post("/api/jobs", status_code=202)
    async def create_job_endpoint(mode: str = Form(...), file: UploadFile = File(...)):
        if mode not in MODES:
            await file.close()
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "UNKNOWN_MODE",
                    "message": "未知模式；mode 只能是 stems、bass_remix 或 melody_bass。",
                    "details": {"mode": mode, "allowed": list(MODES)},
                },
            )
        missing = _missing_for_mode(settings, mode)
        if missing:
            await file.close()
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "DEPENDENCY_NOT_READY",
                    "message": f"运行依赖尚未就绪，无法提交任务：{', '.join(missing)}。请先运行 scripts\\setup.ps1 并检查 /health。",
                    "details": {"missing": missing},
                },
            )
        display_name = _safe_display_filename(file.filename)
        ext = Path(display_name).suffix.lower().lstrip(".")
        if ext not in ALLOWED_EXTENSIONS:
            await file.close()
            raise HTTPException(
                status_code=415,
                detail={
                    "code": "UNSUPPORTED_AUDIO_FORMAT",
                    "message": "仅支持 WAV、MP3、FLAC、M4A、OGG 音频文件。",
                    "details": {"extension": ext, "allowed": sorted(ALLOWED_EXTENSIONS)},
                },
            )
        max_bytes = int(settings.max_upload_mb * 1024 * 1024)
        if file.size is not None and file.size > max_bytes:
            await file.close()
            raise HTTPException(
                status_code=413,
                detail={
                    "code": "FILE_TOO_LARGE",
                    "message": f"文件超过大小上限 {settings.max_upload_mb:g} MB。",
                    "details": {"max_upload_mb": settings.max_upload_mb},
                },
            )
        job_id = str(uuid.uuid4())
        temp_dir = settings.tmp_dir / f"upload-{job_id}"
        final_dir = settings.job_dir(job_id)
        try:
            (temp_dir / "input").mkdir(parents=True, exist_ok=False)
            input_path = temp_dir / "input" / f"original.{ext}"
            total = 0
            too_large = False
            try:
                with input_path.open("wb") as target:
                    while True:
                        chunk = await file.read(UPLOAD_CHUNK_BYTES)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            too_large = True
                            break
                        target.write(chunk)
            finally:
                await file.close()
            if too_large:
                raise HTTPException(
                    status_code=413,
                    detail={
                        "code": "FILE_TOO_LARGE",
                        "message": f"文件超过大小上限 {settings.max_upload_mb:g} MB，已拒绝且未创建任务。",
                        "details": {"max_upload_mb": settings.max_upload_mb},
                    },
                )
            if total == 0:
                raise HTTPException(
                    status_code=422,
                    detail={"code": "EMPTY_FILE", "message": "上传文件为空，无法作为音频处理。", "details": None},
                )
            normalized_path = temp_dir / "original.wav"
            try:
                normalize_to_wav(settings, input_path, normalized_path)
            except DependencyError as exc:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "DEPENDENCY_NOT_READY",
                        "message": f"FFmpeg 解码依赖不可用：{exc}",
                        "details": None,
                    },
                ) from exc
            except Exception as exc:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "INVALID_AUDIO",
                        "message": "文件无法完整解码为有效音频；请确认它是未损坏的 WAV、MP3、FLAC、M4A 或 OGG，而不是仅修改了扩展名。",
                        "details": None,
                    },
                ) from exc
            info = wav_info(normalized_path)
            duration = float(info["duration"])
            if duration < settings.min_duration_sec:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "AUDIO_TOO_SHORT",
                        "message": f"音频时长 {duration:.2f} 秒，短于允许的最短时长 {settings.min_duration_sec:g} 秒。",
                        "details": {"duration_sec": round(duration, 4), "min_duration_sec": settings.min_duration_sec},
                    },
                )
            if duration > settings.max_duration_sec:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "AUDIO_TOO_LONG",
                        "message": f"音频时长 {duration:.2f} 秒，超过允许的最长时长 {settings.max_duration_sec:g} 秒。",
                        "details": {"duration_sec": round(duration, 4), "max_duration_sec": settings.max_duration_sec},
                    },
                )
            settings.jobs_dir.mkdir(parents=True, exist_ok=True)
            os.replace(temp_dir, final_dir)
            job = create_job(
                settings,
                job_id=job_id,
                mode=mode,
                original_filename=display_name,
                input_ext=ext,
                duration_sec=round(duration, 6),
            )
            register_spec_artifact(settings, job_id, "original")
            return JSONResponse(status_code=202, content=public_job(settings, job))
        finally:
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)

    @app.get("/api/jobs/{job_id}")
    def get_job_endpoint(job_id: str):
        job = get_job(settings, job_id)
        if job is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "JOB_NOT_FOUND", "message": "找不到该任务；任务 ID 可能无效或已被清理。", "details": None},
            )
        return public_job(settings, job)

    @app.get("/api/jobs/{job_id}/result")
    def get_result_endpoint(job_id: str):
        job = get_job(settings, job_id)
        if job is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "JOB_NOT_FOUND", "message": "找不到该任务。", "details": None},
            )
        if job["status"] != "succeeded":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "JOB_NOT_SUCCEEDED",
                    "message": f"任务尚未成功完成（当前状态：{job['status']}），没有可交付结果。",
                    "details": {"status": job["status"], "error": job["error"]},
                },
            )
        return build_result(settings, job)

    @app.post("/api/jobs/{job_id}/rescore")
    def rescore_endpoint(job_id: str, payload: RescoreRequest):
        job = get_job(settings, job_id)
        if job is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "JOB_NOT_FOUND", "message": "找不到该任务。", "details": None},
            )
        updated = rescore_job(
            settings,
            job_id,
            bpm=payload.bpm,
            time_signature=payload.time_signature,
            max_fret=payload.max_fret,
            octave_up=payload.octave_up,
        )
        result = build_result(settings, updated)
        result["rescore_notice"] = "仅重排谱面，不改变已生成音频；notes.json 未被改写。"
        return result

    @app.api_route("/api/jobs/{job_id}/artifacts/{name}", methods=["GET", "HEAD"])
    def artifact_endpoint(job_id: str, name: str, request: Request, download: int = 0):
        if not ARTIFACT_NAME_RE.fullmatch(name):
            raise HTTPException(
                status_code=404,
                detail={"code": "ARTIFACT_NOT_FOUND", "message": "该产物不在当前任务的下载白名单中。", "details": None},
            )
        job = get_job(settings, job_id)
        if job is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "ARTIFACT_NOT_FOUND", "message": "任务或产物不存在。", "details": None},
            )
        artifact = get_artifact(settings, job_id, name)
        if artifact is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "ARTIFACT_NOT_FOUND", "message": "该产物不在当前任务的下载白名单中。", "details": None},
            )
        job_dir = settings.job_dir(job_id).resolve()
        file_path = (job_dir / artifact["relative_path"]).resolve()
        try:
            within = os.path.commonpath([str(job_dir), str(file_path)]) == str(job_dir)
        except ValueError:
            within = False
        if not within or not file_path.is_file():
            raise HTTPException(
                status_code=404,
                detail={"code": "ARTIFACT_NOT_FOUND", "message": "产物文件不存在。", "details": None},
            )
        size = file_path.stat().st_size
        etag = f'"{job_id}-{name}-{size}-{job.get("score_revision", 0)}"'
        content_type = artifact["content_type"] or mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        is_audio = artifact["type"] == "audio"
        disposition_type = "inline" if (is_audio and not download) else "attachment"
        headers: dict[str, str] = {
            "Accept-Ranges": "bytes",
            "Content-Type": content_type,
            "Content-Disposition": _content_disposition(disposition_type, artifact),
            "Cache-Control": "private, max-age=0, must-revalidate",
            "ETag": etag,
        }
        range_header = request.headers.get("range")
        start, end = 0, size - 1
        status_code = 200
        if range_header:
            try:
                start, end = _parse_range_header(range_header, size)
                status_code = 206
                headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            except ValueError:
                headers["Content-Range"] = f"bytes */{size}"
                return Response(status_code=416, headers=headers, content=b"")
        length = max(0, end - start + 1)
        headers["Content-Length"] = str(length)
        if request.method == "HEAD":
            return Response(status_code=status_code, headers=headers, content=b"")

        def iter_file():
            remaining = length
            with file_path.open("rb") as handle:
                handle.seek(start)
                while remaining > 0:
                    chunk = handle.read(min(1024 * 256, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

        return StreamingResponse(iter_file(), status_code=status_code, headers=headers, media_type=content_type)

    return app


app = create_app()
