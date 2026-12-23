#!/usr/bin/env python
"""Build checked-in example deliverables from a running local Music2Bass service.

Usage (with the service from scripts/start.ps1 running):
    .venv\\Scripts\\python.exe scripts\\build_examples.py --base-url http://127.0.0.1:8000
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
import zipfile
from pathlib import Path

import requests
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
MODES = {
    "stems": {
        "folder": "stems",
        "artifacts": {
            "stems_zip": "stems.zip",
            "bass_gp": "bass.gp",
            "notes_json": "notes.json",
            "score_json": "score.json",
            "gp_validation_json": "gp_validation.json",
        },
    },
    "bass_remix": {
        "folder": "bass_remix",
        "artifacts": {
            "bass_version": "bass_version.wav",
            "generated_bass": "generated_bass.wav",
            "accompaniment": "accompaniment.wav",
            "bass_gp": "bass.gp",
            "notes_json": "notes.json",
            "harmony_json": "harmony.json",
            "score_json": "score.json",
            "mix_report_json": "mix_report.json",
            "gp_validation_json": "gp_validation.json",
        },
    },
    "melody_bass": {
        "folder": "melody_bass",
        "artifacts": {
            "bass_version": "bass_version.wav",
            "generated_bass": "generated_bass.wav",
            "accompaniment": "accompaniment.wav",
            "bass_gp": "bass.gp",
            "notes_json": "notes.json",
            "harmony_json": "harmony.json",
            "melody_json": "melody.json",
            "arrangement_json": "arrangement.json",
            "score_json": "score.json",
            "mix_report_json": "mix_report.json",
            "gp_validation_json": "gp_validation.json",
        },
    },
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--sample", default="samples/demo_band.wav")
    parser.add_argument("--output", default="examples")
    args = parser.parse_args()
    base_url = args.base_url.rstrip("/")
    sample = (ROOT / args.sample).resolve()
    output = (ROOT / args.output).resolve()
    for mode_cfg in MODES.values():
        (output / mode_cfg["folder"]).mkdir(parents=True, exist_ok=True)
    health = requests.get(f"{base_url}/health", timeout=15)
    health.raise_for_status()
    summary: dict = {
        "generated_via": f"live service {base_url} (FastAPI + independent SQLite-queue worker)",
        "sample": args.sample,
        "sample_sha256": hashlib.sha256(sample.read_bytes()).hexdigest(),
        "health_status": health.json().get("status"),
        "modes": {},
    }
    for mode, cfg in MODES.items():
        started = time.perf_counter()
        with sample.open("rb") as handle:
            response = requests.post(
                f"{base_url}/api/jobs",
                data={"mode": mode},
                files={"file": (sample.name, handle, "audio/wav")},
                timeout=60,
            )
        response.raise_for_status()
        job = response.json()
        job_id = job["id"]
        print(f"[{mode}] submitted {job_id}", flush=True)
        seen: list[str] = []
        while True:
            status = requests.get(f"{base_url}/api/jobs/{job_id}", timeout=15).json()
            if not seen or seen[-1] != status["stage"]:
                seen.append(status["stage"])
                print(f"[{mode}] stage={status['stage']} progress={status['progress']}%", flush=True)
            if status["status"] in ("succeeded", "failed"):
                break
            time.sleep(0.7)
        if status["status"] != "succeeded":
            raise SystemExit(f"{mode} job failed: {status['error']}")
        result = requests.get(f"{base_url}/api/jobs/{job_id}/result", timeout=30).json()
        outdir = output / cfg["folder"]
        receipts: dict = {}
        remote_files = {item["key"]: item["filename"] for item in result["artifacts"]}
        for key, filename in cfg["artifacts"].items():
            downloaded = requests.get(
                f"{base_url}/api/jobs/{job_id}/artifacts/{key}?download=1", timeout=60
            )
            downloaded.raise_for_status()
            content = downloaded.content
            (outdir / filename).write_bytes(content)
            receipts[filename] = {
                "artifact_key": key,
                "download_filename": remote_files.get(key),
                "size_bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        proc = result["processing"]
        metadata = {
            "mode": mode,
            "job_id": job_id,
            "original_filename": result["original_filename"],
            "bpm": result["bpm"],
            "time_signature": result["time_signature"],
            "note_count": result["note_count"],
            "logical_note_count": result["logical_note_count"],
            "notated_segment_count": result["notated_segment_count"],
            "bar_count": result["bar_count"],
            "key_estimate": result.get("key_estimate"),
            "harmony_confidence": result.get("harmony_confidence"),
            "key_confidence": result.get("key_confidence"),
            "conservative_mode": result.get("conservative_mode"),
            "auto_arrangement_notice": result.get("auto_arrangement_notice"),
            "score_notice": result["score_notice"],
            "warnings": result["warnings"],
            "timings_sec": proc["timings_sec"],
            "stage_history": status["stage_history"],
            "separation": {
                k: proc["separation"][k]
                for k in (
                    "model", "device", "demucs_version", "torch_version", "shifts", "overlap",
                    "quality_profile", "inference_seconds", "uniform_stem_gain",
                )
            },
            "files": receipts,
        }
        if mode == "stems":
            metadata["transcription"] = {
                "model": proc["transcription"]["model"],
                "inference_seconds": proc["transcription"]["inference_seconds"],
                "filters": proc["transcription"]["filters"],
            }
            metadata["gp_export"] = proc["score"]["gp_export"]
        elif mode == "bass_remix":
            metadata["harmony"] = result["harmony"]
            metadata["generation"] = proc["generation"]
            metadata["synthesis"] = proc["synthesis"]
            metadata["mixing"] = proc["mixing"]
            metadata["gp_export"] = proc["score"]["gp_export"]
        else:
            metadata["harmony"] = result["harmony"]
            metadata["melody"] = proc["melody"]
            metadata["arrangement"] = proc["arrangement"]
            metadata["synthesis"] = proc["synthesis"]
            metadata["mixing"] = proc["mixing"]
            metadata["gp_export"] = proc["score"]["gp_export"]
        (outdir / "metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        summary["modes"][mode] = {
            "job_id": job_id,
            "folder": cfg["folder"],
            "bpm": result["bpm"],
            "time_signature": result["time_signature"],
            "note_count": result["note_count"],
            "timings_sec": proc["timings_sec"],
            "warnings": [w["code"] for w in result["warnings"]],
            "files": receipts,
        }
        print(f"[{mode}] done in {time.perf_counter() - started:.1f}s", flush=True)

    # Structural checks on the copied deliverables (full alphaTab validation is in gp_validation.json).
    with zipfile.ZipFile(output / "stems" / "stems.zip") as archive:
        assert archive.testzip() is None and len(archive.namelist()) == 6
    for mode in MODES:
        with zipfile.ZipFile(output / mode / "bass.gp") as archive:
            assert archive.testzip() is None and "Content/score.gpif" in archive.namelist()
        print(f"{mode}/bass.gp { (output / mode / 'bass.gp').stat().st_size } bytes")
    for filename in ("bass_version.wav", "generated_bass.wav", "accompaniment.wav"):
        info = sf.info(str(output / "bass_remix" / filename))
        print(filename, info.frames, info.samplerate, info.channels, info.subtype)
        info_melody = sf.info(str(output / "melody_bass" / filename))
        print("melody_bass/" + filename, info_melody.frames, info_melody.samplerate, info_melody.channels, info_melody.subtype)
    (output / "report.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("examples ready")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
