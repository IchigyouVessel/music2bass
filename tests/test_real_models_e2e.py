from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from music2bass.api import create_app
from music2bass.config import Settings
from music2bass.constants import STEM_ORDER
from music2bass.gp_export import inspect_gpif_container

pytestmark = pytest.mark.slow


def _sf_info_from_bytes(content: bytes) -> tuple[sf._SoundFileInfo, np.ndarray]:
    info = sf.info(io.BytesIO(content))
    audio, _sr = sf.read(io.BytesIO(content), dtype="float32", always_2d=True)
    return info, audio


def _upload(client: TestClient, sample: Path, mode: str):
    with sample.open("rb") as handle:
        return client.post(
            "/api/jobs",
            data={"mode": mode},
            files={"file": (sample.name, handle, "audio/wav")},
        )


def _run_real_worker_once(root: Path, settings: Settings, timeout: float = 420.0) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["M2B_DATA_DIR"] = str(settings.data_dir)
    env["PYTHONUTF8"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "music2bass.worker", "--once", "--poll", "0.2"],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _fetch_audio(client: TestClient, job_id: str, artifact_key: str):
    response = client.get(f"/api/jobs/{job_id}/artifacts/{artifact_key}")
    assert response.status_code == 200, (artifact_key, response.text[:300])
    assert response.headers["content-type"].startswith("audio/wav")
    return response.content


@pytest.mark.timeout(900)
def test_real_models_complete_all_modes_through_api_and_separate_worker_persistent_queue(tmp_path, workspace_root):
    sample = workspace_root / "samples" / "demo_band.wav"
    assert sample.is_file() and sample.stat().st_size > 1_000_000
    settings = Settings.from_env(data_dir=tmp_path / "real-data")
    wall_started = time.perf_counter()
    report: dict = {
        "started_at_unix": time.time(),
        "sample": "samples/demo_band.wav",
        "python": sys.version,
        "platform": sys.platform,
        "data_dir": str(settings.data_dir),
        "modes": {},
    }
    with TestClient(create_app(settings)) as client:
        health = client.get("/health").json()
        assert health["status"] == "ok", health
        report["health"] = {
            "status": health["status"],
            "dependencies": {
                name: {k: value.get(k) for k in ("ok", "version", "model", "weights_present") if k in value}
                for name, value in health["dependencies"].items()
            },
        }

        # ---------------- Mode A: real htdemucs_6s -> Basic Pitch -> score -> GP export/readback ----------------
        upload_a = _upload(client, sample, "stems")
        assert upload_a.status_code == 202
        job_a = upload_a.json()
        assert job_a["status"] == "queued" and job_a["mode"] == "stems"
        worker_a = _run_real_worker_once(workspace_root, settings)
        assert worker_a.returncode == 0, worker_a.stderr[-2000:]
        final_a = client.get(f"/api/jobs/{job_a['id']}").json()
        assert final_a["status"] == "succeeded", (final_a.get("error"), final_a.get("stage_history"))
        assert final_a["error"] is None and final_a["progress"] == 100
        assert [h["stage"] for h in final_a["stage_history"]] == [
            "queued", "separating", "transcribing", "scoring", "exporting", "succeeded"
        ]
        assert final_a["note_count"] > 0
        result_a_resp = client.get(f"/api/jobs/{job_a['id']}/result")
        assert result_a_resp.status_code == 200
        result_a = result_a_resp.json()
        assert result_a["mode"] == "stems" and result_a["mode_label"] == "分离音轨"
        assert result_a["bpm"] == 100 and result_a["time_signature"] == "4/4"
        assert result_a["tuning"]["display"] == "E1 A1 D2 G2（从低到高）"
        assert [g["key"] for g in result_a["groups"]] == ["original", "stems", "score", "data"]
        assert result_a["preview_info"]["audio_keys_present"] == [
            "original", "stem_vocals", "stem_drums", "stem_bass", "stem_guitar", "stem_piano", "stem_other"
        ]
        art_a = {a["key"]: a for a in result_a["artifacts"]}
        assert art_a["original"]["filename"] == "demo_band_original.wav"
        for stem in STEM_ORDER:
            assert art_a[f"stem_{stem}"]["filename"] == f"demo_band_{stem}.wav"
        assert art_a["stems_zip"]["filename"] == "demo_band_stems.zip"
        assert art_a["bass_gp"]["filename"] == "demo_band_bass.gp"
        assert art_a["notes_json"]["filename"] == "demo_band_notes.json"
        for key in ("stem_vocals", "stem_drums", "stem_bass", "stem_guitar", "stem_piano", "stem_other"):
            content = _fetch_audio(client, job_a["id"], key)
            info, audio = _sf_info_from_bytes(content)
            assert info.subtype == "PCM_16" and info.samplerate == 44100 and info.channels == 2
            assert info.frames == int(round(final_a["duration_sec"] * 44100))
            rms_val = float(np.sqrt(np.mean(audio.astype(np.float64) ** 2)))
            assert rms_val > 1e-4, (key, rms_val)
            assert float(np.max(np.abs(audio))) < 0.999
        orig_info, _orig_audio = _sf_info_from_bytes(_fetch_audio(client, job_a["id"], "original"))
        sample_info = sf.info(str(sample))
        assert orig_info.samplerate == 44100 and orig_info.channels == 2 and orig_info.subtype == "PCM_16"
        assert abs(orig_info.frames - sample_info.frames) <= 4096
        zip_resp = client.get(f"/api/jobs/{job_a['id']}/artifacts/stems_zip")
        assert zip_resp.status_code == 200 and zip_resp.content[:2] == b"PK"
        with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as archive:
            assert sorted(archive.namelist()) == sorted(f"stems/{name}.wav" for name in STEM_ORDER)
            assert archive.testzip() is None
        gp_a = client.get(f"/api/jobs/{job_a['id']}/artifacts/bass_gp")
        assert gp_a.status_code == 200 and gp_a.content[:2] == b"PK"
        gp_path_a = settings.job_dir(job_a["id"]) / "bass.gp"
        assert gp_a.content == gp_path_a.read_bytes()
        container_a = inspect_gpif_container(gp_path_a)
        assert container_a["gp_version"].startswith("8.") and container_a["gpif_track_count"] == 1
        assert container_a["gpif_tuning_low_to_high"] == [28, 33, 38, 43]
        validation_a = json.loads((settings.job_dir(job_a["id"]) / "gp_validation.json").read_text(encoding="utf-8"))
        assert validation_a["validated"] is True
        assert validation_a["node"]["tuning_high_to_low"] == [43, 38, 33, 28]
        assert validation_a["node"]["tuning_low_to_high"] == [28, 33, 38, 43]
        assert validation_a["node"]["show_tablature"] is True and validation_a["node"]["track_count"] == 1
        assert validation_a["node"]["note_attack_count"] == result_a["note_count"]
        notes_a = json.loads((settings.job_dir(job_a["id"]) / "notes.json").read_text(encoding="utf-8"))
        assert notes_a["source"] == "basic_pitch_onnx"
        assert len(notes_a["notes"]) >= result_a["note_count"]
        if len(notes_a["notes"]) != result_a["note_count"]:
            assert "QUANTIZATION_COLLISION_RESOLVED" in [w["code"] for w in result_a["warnings"]]
        assert all(28 <= n["midi"] <= 67 for n in notes_a["notes"])
        assert all(n["end_sec"] > n["start_sec"] for n in notes_a["notes"])
        for first, second in zip(notes_a["notes"], notes_a["notes"][1:]):
            assert second["start_sec"] >= first["start_sec"]
        proc_a = result_a["processing"]
        assert proc_a["separation"]["model"] == "htdemucs_6s"
        assert proc_a["separation"]["shifts"] == 2 and proc_a["separation"]["overlap"] == 0.25
        assert proc_a["separation"]["quality_profile"] == "enhanced_shift_ensemble"
        assert proc_a["separation"]["shift_ensemble_seed"] == 0
        assert proc_a["separation"]["inference_seconds"] > 0
        assert "Basic Pitch" in proc_a["transcription"]["model"]
        assert proc_a["transcription"]["filters"]["raw_note_events"] > len(notes_a["notes"])
        assert proc_a["transcription"]["filters"]["notes_out"] >= 1
        assert "TRANSCRIPTION_FILTERED" in [w["code"] for w in result_a["warnings"]]
        report["modes"]["stems"] = {
            "job_id": job_a["id"],
            "result_status": result_a["status"],
            "stage_history": [h["stage"] for h in final_a["stage_history"]],
            "timings_sec": proc_a["timings_sec"],
            "bpm": result_a["bpm"],
            "time_signature": result_a["time_signature"],
            "note_count": result_a["note_count"],
            "source_notes_count": len(notes_a["notes"]),
            "logical_note_count": result_a["logical_note_count"],
            "notated_segment_count": result_a["notated_segment_count"],
            "warnings": [w["code"] for w in result_a["warnings"]],
            "separation": {
                "model": proc_a["separation"]["model"],
                "device": proc_a["separation"]["device"],
                "shifts": proc_a["separation"]["shifts"],
                "overlap": proc_a["separation"]["overlap"],
                "quality_profile": proc_a["separation"]["quality_profile"],
                "inference_seconds": proc_a["separation"]["inference_seconds"],
                "stems": {s["name"]: {"rms": s["rms"], "peak": s["peak"], "silent": s["silent"]} for s in proc_a["separation"]["stems"]},
            },
            "transcription": {
                "model": proc_a["transcription"]["model"],
                "inference_seconds": proc_a["transcription"]["inference_seconds"],
                "filters": {k: v for k, v in proc_a["transcription"]["filters"].items() if isinstance(v, (int, float))},
            },
            "gp": {
                "checks_count": validation_a["node"]["checks_count"],
                "gp_version": container_a["gp_version"],
                "tuning_high_to_low": validation_a["node"]["tuning_high_to_low"],
                "tuning_low_to_high": validation_a["node"]["tuning_low_to_high"],
                "note_attack_count": validation_a["node"]["note_attack_count"],
            },
            "artifact_files": {
                k: {"size_bytes": art_a[k]["size_bytes"], "filename": art_a[k]["filename"]}
                for k in art_a
            },
        }

        # ---------------- Mode B: real separation -> harmony -> rule bass -> synth/mix -> GP ----------------
        upload_b = _upload(client, sample, "bass_remix")
        assert upload_b.status_code == 202
        job_b = upload_b.json()
        assert job_b["status"] == "queued" and job_b["mode"] == "bass_remix"
        worker_b = _run_real_worker_once(workspace_root, settings)
        assert worker_b.returncode == 0, worker_b.stderr[-2000:]
        final_b = client.get(f"/api/jobs/{job_b['id']}").json()
        assert final_b["status"] == "succeeded", (final_b.get("error"), final_b.get("stage_history"))
        assert final_b["error"] is None and final_b["progress"] == 100
        assert [h["stage"] for h in final_b["stage_history"]] == [
            "queued", "separating", "analyzing", "generating_bass", "mixing", "scoring", "exporting", "succeeded"
        ]
        result_b_resp = client.get(f"/api/jobs/{job_b['id']}/result")
        assert result_b_resp.status_code == 200
        result_b = result_b_resp.json()
        assert result_b["mode"] == "bass_remix"
        assert result_b["bpm"] == 100 and result_b["time_signature"] == "4/4"
        assert result_b["key_estimate"] == "C major" and result_b["key"]["tonic"] == "C" and result_b["key"]["mode"] == "major"
        assert result_b["conservative_mode"] is False and result_b["low_harmony_confidence"] is False
        assert result_b["harmony_confidence"] >= 0.5
        assert "自动编配初稿，可试听后下载" in result_b["auto_arrangement_notice"]
        assert "不是原曲贝斯转录" in result_b["score_notice"]
        assert [g["key"] for g in result_b["groups"]] == ["original", "remix", "score", "data"]
        assert result_b["preview_info"]["audio_keys_present"] == ["original", "bass_version", "generated_bass", "accompaniment"]
        assert result_b["note_count"] == 17
        assert [c["symbol"] for c in result_b["harmony"]["chords"][:8]] == ["C", "Am", "F", "G", "C", "Am", "F", "G"]
        assert all(c["quality"] in ("major", "minor") for c in result_b["harmony"]["chords"])
        art_b = {a["key"]: a for a in result_b["artifacts"]}
        assert art_b["original"]["filename"] == "demo_band_original.wav"
        assert art_b["bass_version"]["filename"] == "demo_band_bass_version.wav"
        assert art_b["generated_bass"]["filename"] == "demo_band_bass.wav"
        assert art_b["accompaniment"]["filename"] == "demo_band_accompaniment.wav"
        assert art_b["bass_gp"]["filename"] == "demo_band_bass.gp"
        wav_infos = {}
        wav_arrays = {}
        for key in ("bass_version", "generated_bass", "accompaniment"):
            content = _fetch_audio(client, job_b["id"], key)
            info, audio = _sf_info_from_bytes(content)
            assert info.subtype == "PCM_16" and info.samplerate == 44100 and info.channels == 2
            assert info.frames == int(round(final_b["duration_sec"] * 44100))
            peak = float(np.max(np.abs(audio)))
            rms_val = float(np.sqrt(np.mean(audio.astype(np.float64) ** 2)))
            assert peak < 0.999 and rms_val > 0.01
            wav_infos[key] = {
                "frames": info.frames, "samplerate": info.samplerate, "channels": info.channels,
                "subtype": info.subtype, "peak": round(peak, 6), "rms": round(rms_val, 6),
            }
            wav_arrays[key] = audio
        assert wav_infos["bass_version"]["peak"] <= 0.94 + 2 / 32768
        identity_error = float(np.max(np.abs(
            wav_arrays["bass_version"].astype(np.float64)
            - (wav_arrays["accompaniment"].astype(np.float64) + wav_arrays["generated_bass"].astype(np.float64))
        )))
        assert identity_error < 4.0 / 32768.0, identity_error
        mix_report = json.loads((settings.job_dir(job_b["id"]) / "mix_report.json").read_text(encoding="utf-8"))
        assert mix_report["event_onset_support"]["all_events_have_onset_energy"] is True
        assert mix_report["event_onset_support"]["events_checked"] == 17
        assert mix_report["original_bass_included"] is False
        assert mix_report["non_bass_stems_used"] == ["vocals", "drums", "guitar", "piano", "other"]
        assert mix_report["all_non_bass_stems_present"] is True
        assert "bass" not in mix_report["non_bass_stems"]
        assert mix_report["pcm_identity_after_write_max_error"] < mix_report["pcm_identity_after_write_threshold"]
        assert mix_report["file_validation"]["bass_version"]["hard_clipping"] is False
        harmony_b = json.loads((settings.job_dir(job_b["id"]) / "harmony.json").read_text(encoding="utf-8"))
        assert harmony_b["bpm"] == 100 and harmony_b["time_signature"] == "4/4"
        assert harmony_b["key"]["label"] == "C major"
        assert any(w["code"] == "CONSTANT_TEMPO_TIME_ASSUMED" for w in harmony_b["warnings"])
        assert harmony_b["downbeat_phase"] in range(4)
        assert 0.0 < harmony_b["first_downbeat_sec"] < 2.4
        assert harmony_b["beat_times_sec"] and harmony_b["downbeat_times_sec"]
        assert harmony_b["assumptions"]
        notes_b = json.loads((settings.job_dir(job_b["id"]) / "notes.json").read_text(encoding="utf-8"))
        assert len(notes_b["notes"]) == 17
        assert all(n["source"] == "BasslineGenerator" for n in notes_b["notes"])
        for note in notes_b["notes"]:
            assert 28 <= note["midi"] <= 67
            assert note["end_sec"] > note["start_sec"]
            match = next(
                (c for c in harmony_b["chords"] if c["start_sec"] - 1e-5 <= note["start_sec"] < c["end_sec"] - 1e-5),
                None,
            )
            assert match is not None
            assert (note["midi"] - match["root_pc"]) % 12 in (0, 7)
            if note["role"] == "fifth":
                assert (note["midi"] - match["root_pc"]) % 12 == 7
        for bar_start in harmony_b["downbeat_times_sec"]:
            chord = next(
                (c for c in harmony_b["chords"] if c["start_sec"] - 1e-5 <= bar_start < c["end_sec"] - 1e-5),
                None,
            )
            if chord is None or float(final_b["duration_sec"]) - bar_start < 0.4:
                continue
            at_bar = [n for n in notes_b["notes"] if abs(n["start_sec"] - bar_start) < 1e-5]
            assert at_bar, f"missing strong-beat root at {bar_start}"
            assert at_bar[0]["role"] == "root" and at_bar[0]["midi"] % 12 == chord["root_pc"]
        gp_b_path = settings.job_dir(job_b["id"]) / "bass.gp"
        container_b = inspect_gpif_container(gp_b_path)
        assert container_b["gp_version"].startswith("8.") and container_b["gpif_track_count"] == 1
        assert container_b["gpif_tuning_low_to_high"] == [28, 33, 38, 43]
        validation_b = json.loads((settings.job_dir(job_b["id"]) / "gp_validation.json").read_text(encoding="utf-8"))
        assert validation_b["validated"] is True
        assert validation_b["node"]["tuning_high_to_low"] == [43, 38, 33, 28]
        assert validation_b["node"]["tuning_low_to_high"] == [28, 33, 38, 43]
        assert validation_b["node"]["note_attack_count"] == 17
        assert validation_b["node"]["logical_note_count"] == 17
        assert validation_b["node"]["show_tablature"] is True and validation_b["node"]["track_count"] == 1
        score_b = json.loads((settings.job_dir(job_b["id"]) / "score.json").read_text(encoding="utf-8"))
        assert score_b["mode"] == "bass_remix" and score_b["logical_note_count"] == 17
        assert score_b["source_notes_sha256"] == result_b["notes_sha256"]
        for bar in score_b["bars"]:
            assert bar["total_ticks"] == bar["length_ticks"]
            assert sum(e["duration_ticks"] for e in bar["events"]) == bar["length_ticks"]
        proc_b = result_b["processing"]
        assert proc_b["separation"]["model"] == "htdemucs_6s"
        assert proc_b["separation"]["shifts"] == 2 and proc_b["separation"]["quality_profile"] == "enhanced_shift_ensemble"
        assert proc_b["harmony"]["key_estimate"] == "C major"
        assert proc_b["harmony"]["conservative_mode"] is False
        assert proc_b["harmony"]["chroma_source"] == "non_bass_harmonic_stems"
        assert "BasslineGenerator" in proc_b["generation"]["generator"]
        assert "deterministic" in proc_b["generation"]["randomness"]
        assert "additive" in proc_b["synthesis"]["synth"]
        report["modes"]["bass_remix"] = {
            "job_id": job_b["id"],
            "result_status": result_b["status"],
            "stage_history": [h["stage"] for h in final_b["stage_history"]],
            "timings_sec": proc_b["timings_sec"],
            "bpm": result_b["bpm"],
            "time_signature": result_b["time_signature"],
            "key_estimate": result_b["key_estimate"],
            "harmony_confidence": result_b["harmony_confidence"],
            "key_confidence": result_b["key_confidence"],
            "harmony_chroma_source": proc_b["harmony"]["chroma_source"],
            "conservative_mode": result_b["conservative_mode"],
            "chords": [
                {"symbol": c["symbol"], "start_sec": c["start_sec"], "end_sec": c["end_sec"], "confidence": c["confidence"]}
                for c in result_b["harmony"]["chords"]
            ],
            "note_count": result_b["note_count"],
            "note_roles": {
                "root": sum(1 for n in notes_b["notes"] if n["role"] == "root"),
                "fifth": sum(1 for n in notes_b["notes"] if n["role"] == "fifth"),
            },
            "warnings": [w["code"] for w in result_b["warnings"]],
            "mixing": {
                "bass_version_peak": mix_report["bass_version_peak"],
                "overall_mix_gain": mix_report["overall_mix_gain"],
                "bass_gain_final": mix_report["bass_gain_final"],
                "bass_to_accompaniment_db": mix_report["bass_to_accompaniment_db"],
                "phase_correlation_before": mix_report["phase_correlation_before"],
                "phase_polarity_inverted": mix_report["phase_polarity_inverted"],
                "non_bass_stems": mix_report["non_bass_stems"],
                "pcm_identity_after_write_max_error": mix_report["pcm_identity_after_write_max_error"],
                "bass_peak_cap_applied": mix_report["bass_peak_cap_applied"],
            },
            "wav_files": wav_infos,
            "gp": {
                "checks_count": validation_b["node"]["checks_count"],
                "gp_version": container_b["gp_version"],
                "tuning_high_to_low": validation_b["node"]["tuning_high_to_low"],
                "tuning_low_to_high": validation_b["node"]["tuning_low_to_high"],
                "note_attack_count": validation_b["node"]["note_attack_count"],
                "notated_beat_count": validation_b["node"]["notated_beat_count"],
            },
            "artifact_files": {
                k: {"size_bytes": art_b[k]["size_bytes"], "filename": art_b[k]["filename"]}
                for k in art_b
            },
        }
        assert result_b["processing"].get("transcription") is None

        # ---------------- Mode C: real separation -> melody candidates -> bass arrangement -> mix -> GP ----------------
        upload_c = _upload(client, sample, "melody_bass")
        assert upload_c.status_code == 202
        job_c = upload_c.json()
        assert job_c["status"] == "queued" and job_c["mode"] == "melody_bass"
        worker_c = _run_real_worker_once(workspace_root, settings)
        assert worker_c.returncode == 0, worker_c.stderr[-2000:]
        final_c = client.get(f"/api/jobs/{job_c['id']}").json()
        assert final_c["status"] == "succeeded", (final_c.get("error"), final_c.get("stage_history"))
        assert final_c["error"] is None and final_c["progress"] == 100
        assert [h["stage"] for h in final_c["stage_history"]] == [
            "queued", "separating", "analyzing", "transcribing", "arranging",
            "mixing", "scoring", "exporting", "succeeded",
        ]
        result_c_resp = client.get(f"/api/jobs/{job_c['id']}/result")
        assert result_c_resp.status_code == 200
        result_c = result_c_resp.json()
        assert result_c["mode"] == "melody_bass" and result_c["mode_label"] == "主旋律改成贝斯"
        assert result_c["bpm"] == 100 and result_c["time_signature"] == "4/4"
        assert result_c["key_estimate"] == "C major" and result_c["harmony_confidence"] >= 0.5
        assert "主旋律自动改编初稿，可试听后下载" in result_c["auto_arrangement_notice"]
        assert "不是原曲贝斯转录" in result_c["score_notice"]
        assert [g["key"] for g in result_c["groups"]] == ["original", "remix", "score", "data"]
        assert result_c["preview_info"]["audio_keys_present"] == ["original", "bass_version", "generated_bass", "accompaniment"]
        assert result_c["preview_info"]["ab_comparison"] is True
        art_c = {a["key"]: a for a in result_c["artifacts"]}
        assert art_c["original"]["filename"] == "demo_band_original.wav"
        assert art_c["bass_version"]["filename"] == "demo_band_bass_version.wav"
        assert art_c["generated_bass"]["filename"] == "demo_band_bass.wav"
        assert art_c["accompaniment"]["filename"] == "demo_band_accompaniment.wav"
        assert art_c["bass_gp"]["filename"] == "demo_band_bass.gp"
        assert art_c["melody_json"]["filename"] == "demo_band_melody.json"
        assert art_c["arrangement_json"]["filename"] == "demo_band_arrangement.json"
        melody_c = json.loads((settings.job_dir(job_c["id"]) / "melody.json").read_text(encoding="utf-8"))
        arrangement_c = json.loads((settings.job_dir(job_c["id"]) / "arrangement.json").read_text(encoding="utf-8"))
        notes_c = json.loads((settings.job_dir(job_c["id"]) / "notes.json").read_text(encoding="utf-8"))
        score_c = json.loads((settings.job_dir(job_c["id"]) / "score.json").read_text(encoding="utf-8"))
        proc_c = result_c["processing"]
        assert proc_c["separation"]["shifts"] == 2 and proc_c["separation"]["quality_profile"] == "enhanced_shift_ensemble"
        assert proc_c["harmony"]["chroma_source"] == "non_bass_harmonic_stems"
        assert melody_c["source_stem"] in ("vocals", "piano", "guitar", "other")
        assert result_c["arrangement"]["source_stem"] == arrangement_c["source_stem"] == melody_c["source_stem"]
        assert len(melody_c["selected_notes"]) == arrangement_c["source_melody_count"] >= 1
        assert result_c["note_count"] == score_c["logical_note_count"] == len(notes_c["notes"]) == arrangement_c["output_note_count"]
        assert all(n["role"] == "melody" and n["source"] == "MelodyBassArranger" for n in notes_c["notes"])
        assert all(28 <= int(n["midi"]) <= 55 for n in notes_c["notes"])
        mapping_c = arrangement_c["mapping"]
        if mapping_c["global_octave_shift_semitones"] is not None:
            shift_c = int(mapping_c["global_octave_shift_semitones"])
            assert all(int(n["midi"]) == int(n["melody_source_midi"]) + shift_c for n in notes_c["notes"])
        else:
            assert mapping_c["per_note_octave_folded"] == len(notes_c["notes"])
        assert all(seg.get("role") == "melody" for seg in score_c["notes"])
        assert any(w["code"] == "MELODY_BASS_ARRANGED" for w in result_c["warnings"])
        for key in ("bass_version", "generated_bass", "accompaniment"):
            content = _fetch_audio(client, job_c["id"], key)
            info, audio = _sf_info_from_bytes(content)
            assert info.subtype == "PCM_16" and info.samplerate == 44100 and info.channels == 2
            assert info.frames == int(round(final_c["duration_sec"] * 44100))
            assert float(np.max(np.abs(audio))) < 0.999 and float(np.sqrt(np.mean(audio.astype(np.float64) ** 2))) > 0.01
        mix_report_c = json.loads((settings.job_dir(job_c["id"]) / "mix_report.json").read_text(encoding="utf-8"))
        assert mix_report_c["original_bass_included"] is False
        assert mix_report_c["non_bass_stems_used"] == ["vocals", "drums", "guitar", "piano", "other"]
        assert mix_report_c["all_non_bass_stems_present"] is True
        gp_c_path = settings.job_dir(job_c["id"]) / "bass.gp"
        container_c = inspect_gpif_container(gp_c_path)
        assert container_c["gp_version"].startswith("8.") and container_c["gpif_track_count"] == 1
        assert container_c["gpif_tuning_low_to_high"] == [28, 33, 38, 43]
        validation_c = json.loads((settings.job_dir(job_c["id"]) / "gp_validation.json").read_text(encoding="utf-8"))
        assert validation_c["validated"] is True
        assert validation_c["node"]["note_attack_count"] == len(notes_c["notes"])
        assert validation_c["node"]["tuning_low_to_high"] == [28, 33, 38, 43]
        assert validation_c["node"]["show_tablature"] is True and validation_c["node"]["track_count"] == 1
        report["modes"]["melody_bass"] = {
            "job_id": job_c["id"],
            "result_status": result_c["status"],
            "stage_history": [h["stage"] for h in final_c["stage_history"]],
            "timings_sec": proc_c["timings_sec"],
            "bpm": result_c["bpm"],
            "time_signature": result_c["time_signature"],
            "key_estimate": result_c["key_estimate"],
            "harmony_confidence": result_c["harmony_confidence"],
            "harmony_chroma_source": proc_c["harmony"]["chroma_source"],
            "note_count": result_c["note_count"],
            "source_stem": melody_c["source_stem"],
            "source_melody_count": arrangement_c["source_melody_count"],
            "source_midi_low_high": mapping_c["source_midi_low_high"],
            "bass_midi_low_high": mapping_c["bass_midi_low_high"],
            "mapping": mapping_c,
            "candidate_scores": arrangement_c["candidate_scores"],
            "selected_melody_notes": melody_c["selected_notes"],
            "arranged_bass_notes": arrangement_c["notes"],
            "warnings": [w["code"] for w in result_c["warnings"]],
            "gp": {
                "checks_count": validation_c["node"]["checks_count"],
                "gp_version": container_c["gp_version"],
                "tuning_high_to_low": validation_c["node"]["tuning_high_to_low"],
                "tuning_low_to_high": validation_c["node"]["tuning_low_to_high"],
                "note_attack_count": validation_c["node"]["note_attack_count"],
            },
            "artifact_files": {
                k: {"size_bytes": art_c[k]["size_bytes"], "filename": art_c[k]["filename"]}
                for k in art_c
            },
        }
        assert proc_c.get("generation") is None
    with TestClient(create_app(settings)) as restarted:
        for job_id, mode in ((job_a["id"], "stems"), (job_b["id"], "bass_remix"), (job_c["id"], "melody_bass")):
            job = restarted.get(f"/api/jobs/{job_id}").json()
            assert job["status"] == "succeeded" and job["mode"] == mode
            result = restarted.get(f"/api/jobs/{job_id}/result")
            assert result.status_code == 200 and result.json()["job_id"] == job_id
            gp_bytes = restarted.get(f"/api/jobs/{job_id}/artifacts/bass_gp").content
            assert gp_bytes[:2] == b"PK" and len(gp_bytes) > 500
    report["total_wall_sec_including_worker_spawns_and_persistence"] = round(time.perf_counter() - wall_started, 2)
    report["completed_at_unix"] = time.time()
    report["guitar_pro_8_desktop_tested"] = False
    report["guitar_pro_8_note"] = "Guitar Pro 8 is not installed in this environment; .gp was validated by alphaTab 1.9.0 read-back and ZIP/GPIF XML inspection only."
    out_dir = workspace_root / "test-results"
    out_dir.mkdir(exist_ok=True)
    (out_dir / "real_models_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
