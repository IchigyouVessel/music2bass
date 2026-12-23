from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
import zipfile
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from music2bass.api import build_result, create_app
from music2bass.audio import read_audio, wav_info, write_wav_pcm16
from music2bass.config import Settings
from music2bass.constants import OPEN_MIDI, STEM_ORDER
from music2bass.database import (
    claim_next_job,
    create_job,
    get_job,
    init_db,
    list_artifacts,
)
from music2bass.gp_export import inspect_gpif_container
from music2bass.pipeline import artifact_download_filename, process_job, rescore_job
from tests.helpers import (
    FAKE_DURATION,
    SR,
    fake_harmony_payload,
    install_fake_pipeline,
    run_fake_job,
    seed_queued_job,
    sine_stereo,
)


def _write_test_wav(path: Path, duration: float, freq: float = 220.0) -> Path:
    frames = int(round(duration * SR))
    write_wav_pcm16(path, sine_stereo(freq, frames, 0.25), sr=SR)
    return path


def _upload(client: TestClient, mode: str, path: Path, filename: str | None = None):
    with open(path, "rb") as handle:
        return client.post(
            "/api/jobs",
            data={"mode": mode},
            files={"file": (filename or path.name, handle, "application/octet-stream")},
        )


def _detail(response):
    body = response.json()
    return body["detail"]


def test_fake_mode_a_pipeline_state_sequence_artifacts_and_gp_readback(base_settings, monkeypatch):
    install_fake_pipeline(monkeypatch)
    job_id = run_fake_job(base_settings, "stems")
    job = get_job(base_settings, job_id)
    assert job["status"] == "succeeded" and job["stage"] == "succeeded"
    assert [h["stage"] for h in job["meta"]["stage_history"]] == [
        "queued", "separating", "transcribing", "scoring", "exporting", "succeeded"
    ]
    artifact_names = [a["name"] for a in list_artifacts(base_settings, job_id)]
    artifact_files = {a["name"]: a["filename"] for a in list_artifacts(base_settings, job_id)}
    for name in ("original", "stems_zip", "bass_gp", "notes_json", "score_json", "gp_validation_json"):
        assert name in artifact_names
    for stem in STEM_ORDER:
        assert f"stem_{stem}" in artifact_names
        assert artifact_files[f"stem_{stem}"] == f"pipeline-test_{stem}.wav"
    assert artifact_files["original"] == "pipeline-test_original.wav"
    assert artifact_files["stems_zip"] == "pipeline-test_stems.zip"
    assert artifact_files["bass_gp"] == "pipeline-test_bass.gp"
    assert artifact_files["notes_json"] == "pipeline-test_notes.json"
    assert artifact_files["gp_validation_json"] == "pipeline-test_gp_validation.json"
    job_dir = base_settings.job_dir(job_id)
    for stem in STEM_ORDER:
        info = wav_info(job_dir / "stems" / f"{stem}.wav")
        assert info["subtype"] == "PCM_16" and info["samplerate"] == SR and info["channels"] == 2
        assert info["frames"] == int(round(FAKE_DURATION * SR))
    with zipfile.ZipFile(job_dir / "stems.zip") as archive:
        assert sorted(archive.namelist()) == sorted(f"stems/{stem}.wav" for stem in STEM_ORDER)
        assert archive.testzip() is None
    assert inspect_gpif_container(job_dir / "bass.gp")["valid"] is True
    validation = json.loads((job_dir / "gp_validation.json").read_text(encoding="utf-8"))
    assert validation["validated"] is True
    assert validation["node"]["tuning_high_to_low"] == [43, 38, 33, 28]
    assert validation["node"]["show_tablature"] is True
    notes = json.loads((job_dir / "notes.json").read_text(encoding="utf-8"))
    assert len(notes["notes"]) == 4 and all(n["source"] == "basic_pitch_onnx" for n in notes["notes"])
    assert hashlib.sha256((job_dir / "notes.json").read_bytes()).hexdigest() == job["meta"]["notes"]["sha256"]
    score = json.loads((job_dir / "score.json").read_text(encoding="utf-8"))
    assert score["logical_note_count"] == 4 and score["open_midi"] == list(OPEN_MIDI)
    result = build_result(base_settings, job)
    assert [g["key"] for g in result["groups"]] == ["original", "stems", "score", "data"]
    assert result["bpm"] == 100 and result["time_signature"] == "4/4" and result["note_count"] == 4
    assert result["auto_arrangement_notice"] is None
    assert len([a for a in result["artifacts"] if a["group"] == "stems"]) == 7
    assert all(a["download_url"].startswith(f"/api/jobs/{job_id}/artifacts/") for a in result["artifacts"])
    for key in ("notes_json", "score_json", "gp_validation_json"):
        assert any(a["key"] == key for a in result["artifacts"])
    assert "FAKE_TRANSCRIPTION_WARNING" in [w["code"] for w in job["warnings"]]
    assert "RESCORE_DEFAULT_GRID" in [w["code"] for w in job["warnings"]]


def test_fake_mode_b_pipeline_state_sequence_artifacts_mix_and_harmony(base_settings, monkeypatch):
    install_fake_pipeline(monkeypatch)
    job_id = run_fake_job(base_settings, "bass_remix")
    job = get_job(base_settings, job_id)
    assert job["status"] == "succeeded"
    assert [h["stage"] for h in job["meta"]["stage_history"]] == [
        "queued", "separating", "analyzing", "generating_bass", "mixing", "scoring", "exporting", "succeeded"
    ]
    job_dir = base_settings.job_dir(job_id)
    artifacts = {a["name"] for a in list_artifacts(base_settings, job_id)}
    expected = {
        "original", "bass_version", "generated_bass", "accompaniment", "bass_gp",
        "notes_json", "harmony_json", "score_json", "mix_report_json", "gp_validation_json",
    }
    assert artifacts == expected
    assert not any(name.startswith("stem_") for name in artifacts)
    artifact_files = {a["name"]: a["filename"] for a in list_artifacts(base_settings, job_id)}
    assert artifact_files["bass_version"] == "pipeline-test_bass_version.wav"
    assert artifact_files["generated_bass"] == "pipeline-test_bass.wav"
    assert artifact_files["accompaniment"] == "pipeline-test_accompaniment.wav"
    assert artifact_files["bass_gp"] == "pipeline-test_bass.gp"
    frames = int(round(FAKE_DURATION * SR))
    for name in ("generated_bass.wav", "accompaniment.wav", "bass_version.wav"):
        info = wav_info(job_dir / name)
        assert info["subtype"] == "PCM_16" and info["samplerate"] == SR
        assert info["channels"] == 2 and info["frames"] == frames
        _, audio = read_audio(job_dir / name)
        assert np.all(np.isfinite(audio)) and float(np.max(np.abs(audio))) < 0.999
        assert float(np.sqrt(np.mean(audio.astype(np.float64) ** 2))) > 0.01
    report = json.loads((job_dir / "mix_report.json").read_text(encoding="utf-8"))
    assert report["original_bass_included"] is False
    assert report["non_bass_stems_used"] == ["vocals", "drums", "guitar", "piano", "other"]
    assert report["all_non_bass_stems_present"] is True
    assert report["pcm_identity_after_write_max_error"] < report["pcm_identity_after_write_threshold"]
    assert report["bass_version_peak"] <= 0.94 + 1e-4
    assert report["file_validation"]["bass_version"]["hard_clipping"] is False
    assert all(v["non_silent"] for v in report["file_validation"].values())
    harmony = json.loads((job_dir / "harmony.json").read_text(encoding="utf-8"))
    assert harmony == fake_harmony_payload(FAKE_DURATION)
    notes = json.loads((job_dir / "notes.json").read_text(encoding="utf-8"))
    assert len(notes["notes"]) == 5
    assert all(n["source"] == "BasslineGenerator" for n in notes["notes"])
    assert [n["midi"] for n in notes["notes"]] == [36, 29, 33, 31, 36]
    assert [n["role"] for n in notes["notes"]] == ["root", "root", "root", "root", "root"]
    assert notes["generation"]["chord_tone_only"] is True
    score = json.loads((job_dir / "score.json").read_text(encoding="utf-8"))
    assert score["mode"] == "bass_remix" and score["logical_note_count"] == 5
    validation = json.loads((job_dir / "gp_validation.json").read_text(encoding="utf-8"))
    assert validation["validated"] is True
    assert validation["node"]["note_attack_count"] == 5
    assert validation["node"]["tuning_low_to_high"] == [28, 33, 38, 43]
    result = build_result(base_settings, job)
    assert [g["key"] for g in result["groups"]] == ["original", "remix", "score", "data"]
    assert result["bpm"] == 100 and result["time_signature"] == "4/4" and result["note_count"] == 5
    assert "自动编配初稿，可试听后下载" in result["auto_arrangement_notice"]
    assert "不是原曲贝斯转录" in result["score_notice"]
    assert result["preview_info"]["ab_comparison"] is True
    assert result["preview_info"]["audio_keys_present"] == ["original", "bass_version", "generated_bass", "accompaniment"]
    assert result["processing"]["timings_sec"]["separating"] >= 0


def test_fake_mode_c_melody_to_bass_pipeline_artifacts_and_arrangement_contract(base_settings, monkeypatch):
    install_fake_pipeline(monkeypatch)
    job_id = run_fake_job(base_settings, "melody_bass")
    job = get_job(base_settings, job_id)
    assert job["status"] == "succeeded" and job["stage"] == "succeeded"
    assert [h["stage"] for h in job["meta"]["stage_history"]] == [
        "queued", "separating", "analyzing", "transcribing", "arranging", "mixing",
        "scoring", "exporting", "succeeded",
    ]
    job_dir = base_settings.job_dir(job_id)
    artifact_rows = list_artifacts(base_settings, job_id)
    artifacts = {a["name"] for a in artifact_rows}
    expected = {
        "original", "bass_version", "generated_bass", "accompaniment", "bass_gp",
        "notes_json", "harmony_json", "melody_json", "arrangement_json",
        "score_json", "mix_report_json", "gp_validation_json",
    }
    assert artifacts == expected
    assert not any(name.startswith("stem_") for name in artifacts)
    files = {a["name"]: a["filename"] for a in artifact_rows}
    assert files["melody_json"] == "pipeline-test_melody.json"
    assert files["arrangement_json"] == "pipeline-test_arrangement.json"
    assert files["bass_gp"] == "pipeline-test_bass.gp"
    notes = json.loads((job_dir / "notes.json").read_text(encoding="utf-8"))
    assert notes["mode"] == "melody_bass" and notes["source"] == "MelodyBassArranger"
    assert len(notes["notes"]) == 5
    assert [n["midi"] for n in notes["notes"]] == [33, 40, 36, 38, 40]
    assert [n["melody_source_midi"] for n in notes["notes"]] == [69, 76, 72, 74, 76]
    assert all(n["role"] == "melody" and n["source"] == "MelodyBassArranger" for n in notes["notes"])
    assert all(n["melody_source_stem"] == "vocals" and n["melody_octave_shift"] == -36 for n in notes["notes"])
    assert notes["notes"][0]["chord_symbol"] == "C" and notes["notes"][1]["chord_symbol"] == "C"
    melody = json.loads((job_dir / "melody.json").read_text(encoding="utf-8"))
    assert melody["source_stem"] == "vocals" and melody["format"] == "music2bass-melody-v1"
    assert [n["midi"] for n in melody["selected_notes"]] == [69, 76, 72, 74, 76]
    arrangement = json.loads((job_dir / "arrangement.json").read_text(encoding="utf-8"))
    assert arrangement["source_stem"] == "vocals"
    assert arrangement["source_melody_count"] == 5 and arrangement["output_note_count"] == 5
    assert arrangement["mapping"]["mode"] == "global_octave_shift"
    assert arrangement["mapping"]["global_octave_shift_semitones"] == -36
    assert arrangement["mapping"]["bass_midi_low_high"] == [33, 40]
    score = json.loads((job_dir / "score.json").read_text(encoding="utf-8"))
    assert score["mode"] == "melody_bass" and score["logical_note_count"] == 5
    assert score["notes"][0]["role"] == "melody" and score["notes"][0]["melody_source_midi"] == 69
    validation = json.loads((job_dir / "gp_validation.json").read_text(encoding="utf-8"))
    assert validation["validated"] is True and validation["node"]["note_attack_count"] == 5
    assert validation["node"]["tuning_low_to_high"] == [28, 33, 38, 43]
    result = build_result(base_settings, job)
    assert [g["key"] for g in result["groups"]] == ["original", "remix", "score", "data"]
    assert result["mode_label"] == "主旋律改成贝斯"
    assert result["arrangement"]["source_stem"] == "vocals"
    assert result["arrangement"]["source_melody_count"] == 5
    assert "主旋律自动改编初稿，可试听后下载" in result["auto_arrangement_notice"]
    assert "八度折叠" in result["score_notice"] and "不是原曲贝斯转录" in result["score_notice"]
    assert result["preview_info"]["ab_comparison"] is True
    assert result["preview_info"]["audio_keys_present"] == ["original", "bass_version", "generated_bass", "accompaniment"]
    assert result["processing"]["harmony"]["chroma_source"] == "non_bass_harmonic_stems"
    assert any(w["code"] == "MELODY_BASS_ARRANGED" for w in job["warnings"])
    assert result["processing"]["timings_sec"]["arranging"] >= 0
    notes_before_rescore = (job_dir / "notes.json").read_bytes()
    updated = rescore_job(base_settings, job_id, bpm=120, time_signature="3/4", max_fret=24, octave_up=False)
    assert updated["score_revision"] == 2 and updated["bpm"] == 120 and updated["time_signature"] == "3/4"
    assert (job_dir / "notes.json").read_bytes() == notes_before_rescore
    rescored = json.loads((job_dir / "score.json").read_text(encoding="utf-8"))
    assert rescored["mode"] == "melody_bass" and rescored["logical_note_count"] == 5
    assert rescored["notes"][0]["role"] == "melody"
    rescored_validation = json.loads((job_dir / "gp_validation.json").read_text(encoding="utf-8"))
    assert rescored_validation["validated"] is True and rescored_validation["node"]["note_attack_count"] == 5


def test_mode_a_no_bass_detected_fails_clearly_without_empty_gp(base_settings, monkeypatch):
    install_fake_pipeline(monkeypatch, silent_bass=True)
    job_id = run_fake_job(base_settings, "stems")
    job = get_job(base_settings, job_id)
    assert job["status"] == "failed" and job["stage"] == "failed"
    assert job["error"]["code"] == "NO_BASS_DETECTED"
    assert job["error"]["stage"] == "transcribing"
    assert "Bass Version" in job["error"]["message"] and "NO_BASS_DETECTED" in job["error"]["message"]
    assert [h["stage"] for h in job["meta"]["stage_history"]][-2:] == ["transcribing", "failed"]
    assert job["meta"]["stage_history"][-1]["failed_stage"] == "transcribing"
    job_dir = base_settings.job_dir(job_id)
    assert not (job_dir / "bass.gp").exists()
    assert not any(a["name"] == "bass_gp" for a in list_artifacts(base_settings, job_id))
    notes = json.loads((job_dir / "notes.json").read_text(encoding="utf-8"))
    assert notes["notes"] == []
    result = build_result(base_settings, job)  # build_result itself does not enforce success; API does
    assert not any(a["key"] == "bass_gp" for a in result["artifacts"])


def test_upload_validation_rejections_create_no_jobs(tmp_path):
    settings = Settings.from_env(data_dir=tmp_path / "data")
    valid_wav = _write_test_wav(tmp_path / "valid.wav", 2.0)
    short_wav = _write_test_wav(tmp_path / "short.wav", 0.4)
    fake_wav = tmp_path / "broken.wav"
    fake_wav.write_text("this is not audio", encoding="utf-8")
    empty_wav = tmp_path / "empty.wav"
    empty_wav.write_bytes(b"")
    text_file = tmp_path / "notes.txt"
    text_file.write_text("hello", encoding="utf-8")
    with TestClient(create_app(settings)) as client:
        r = _upload(client, "remix_unknown", valid_wav)
        assert r.status_code == 400 and _detail(r)["code"] == "UNKNOWN_MODE"
        r = _upload(client, "stems", text_file)
        assert r.status_code == 415 and _detail(r)["code"] == "UNSUPPORTED_AUDIO_FORMAT"
        r = _upload(client, "stems", fake_wav)
        assert r.status_code == 422 and _detail(r)["code"] == "INVALID_AUDIO"
        assert "FFmpeg" not in r.text or "完整解码" in r.text  # no raw stderr/stack trace exposed
        r = _upload(client, "stems", empty_wav)
        assert r.status_code == 422 and _detail(r)["code"] == "EMPTY_FILE"
        r = _upload(client, "bass_remix", short_wav)
        assert r.status_code == 422 and _detail(r)["code"] == "AUDIO_TOO_SHORT"
        assert not list(settings.jobs_dir.iterdir()) if settings.jobs_dir.exists() else True
        with sqlite3.connect(settings.db_path) as conn:
            assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0

    for overrides, wav, code, status in [
        ({"max_duration_sec": 1.0}, valid_wav, "AUDIO_TOO_LONG", 422),
        ({"max_upload_mb": 0.01}, valid_wav, "FILE_TOO_LARGE", 413),
    ]:
        limited = replace(settings, data_dir=tmp_path / f"data-{code}", **overrides)
        with TestClient(create_app(limited)) as client:
            r = _upload(client, "stems", wav)
            assert r.status_code == status and _detail(r)["code"] == code
            with sqlite3.connect(limited.db_path) as conn:
                assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
            assert not list(limited.tmp_dir.iterdir())

    missing_dep = replace(settings, data_dir=tmp_path / "missing-deps", model_dir=tmp_path / "no-models")
    with TestClient(create_app(missing_dep)) as client:
        r = _upload(client, "bass_remix", valid_wav)
        assert r.status_code == 503
        assert _detail(r)["code"] == "DEPENDENCY_NOT_READY"
        assert "demucs" in _detail(r)["details"]["missing"]
        with sqlite3.connect(missing_dep.db_path) as conn:
            assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


def test_valid_upload_returns_202_queued_job_and_original_artifact(tmp_path):
    settings = Settings.from_env(data_dir=tmp_path / "data")
    wav = _write_test_wav(tmp_path / "clip.wav", 2.4)
    with TestClient(create_app(settings)) as client:
        r = _upload(client, "bass_remix", wav, "My demo (v1).wav")
        assert r.status_code == 202
        job = r.json()
        assert job["id"] == str(uuid.UUID(job["id"]))
        assert job["status"] == "queued" and job["stage"] == "queued" and job["progress"] == 0
        assert job["mode"] == "bass_remix" and job["mode_label"] == "改写为 Bass Version"
        assert job["original_filename"] == "My demo (v1).wav"
        assert job["result_url"] is None
        assert job["stages"][0]["key"] == "queued" and job["stages"][-1]["key"] == "succeeded"
        assert [s["key"] for s in job["stages"]] == [
            "queued", "separating", "analyzing", "generating_bass", "mixing", "scoring", "exporting", "succeeded"
        ]
        assert r.headers.get("cache-control") == "no-store"
        # No model work happens in the upload request: the job stays queued and claimable.
        saved = get_job(settings, job["id"])
        assert saved["status"] == "queued"
        claimed = claim_next_job(settings)
        assert claimed["id"] == job["id"] and claimed["status"] == "separating"
        # The stored original keeps only a server-generated safe name; input/ has the upload copy.
        job_dir = settings.job_dir(job["id"])
        assert (job_dir / "input" / "original.wav").is_file()
        assert (job_dir / "original.wav").is_file()
        assert "My demo" not in " ".join(p.name for p in job_dir.rglob("*"))
        art = next(a for a in list_artifacts(settings, job["id"]) if a["name"] == "original")
        assert art["relative_path"] == "original.wav" and art["size_bytes"] > 0
        assert art["filename"] == "My demo (v1)_original.wav"
        g = client.get(f"/api/jobs/{job['id']}/result")
        assert g.status_code == 409 and _detail(g)["code"] == "JOB_NOT_SUCCEEDED"
        nf = client.get("/api/jobs/00000000-0000-0000-0000-000000000000")
        assert nf.status_code == 404 and _detail(nf)["code"] == "JOB_NOT_FOUND"


def test_artifact_whitelist_range_requests_restart_persistence_and_rescore(base_settings, monkeypatch):
    install_fake_pipeline(monkeypatch)
    job_id = run_fake_job(base_settings, "stems")
    job_dir = base_settings.job_dir(job_id)
    notes_path = job_dir / "notes.json"
    notes_bytes = notes_path.read_bytes()
    notes_mtime = notes_path.stat().st_mtime_ns
    stems_before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (job_dir / "stems").glob("*.wav")}
    processing_before = (job_dir / "processing.json").read_bytes()
    old_gp = (job_dir / "bass.gp").read_bytes()
    old_score = json.loads((job_dir / "score.json").read_text(encoding="utf-8"))

    # A brand-new app instance simulates an API process restart against the same SQLite/files.
    with TestClient(create_app(base_settings)) as client:
        health = client.get("/health").json()
        assert health["status"] == "ok"
        assert health["modes"] == {"stems": True, "bass_remix": True, "melody_bass": True}
        assert health["ready"]["melody_bass"] is True
        job = client.get(f"/api/jobs/{job_id}").json()
        assert job["status"] == "succeeded" and job["note_count"] == 4
        result = client.get(f"/api/jobs/{job_id}/result")
        assert result.status_code == 200
        data = result.json()
        art = next(a for a in data["artifacts"] if a["key"] == "original")
        url = art["download_url"]
        original_path = job_dir / "original.wav"
        size = original_path.stat().st_size
        full = client.get(url)
        assert full.status_code == 200 and full.content == original_path.read_bytes()
        assert full.headers["accept-ranges"] == "bytes"
        assert full.headers["content-type"].startswith("audio/wav")
        partial = client.get(url, headers={"Range": "bytes=100-299"})
        assert partial.status_code == 206
        assert partial.headers["content-range"] == f"bytes 100-299/{size}"
        assert partial.headers["content-length"] == "200"
        assert partial.content == original_path.read_bytes()[100:300]
        suffix = client.get(url, headers={"Range": "bytes=-64"})
        assert suffix.status_code == 206 and suffix.content == original_path.read_bytes()[-64:]
        open_range = client.get(url, headers={"Range": "bytes=10-"})
        assert open_range.status_code == 206 and open_range.content == original_path.read_bytes()[10:]
        unsatisfiable = client.get(url, headers={"Range": f"bytes={size + 5}-"})
        assert unsatisfiable.status_code == 416
        assert unsatisfiable.headers["content-range"] == f"bytes */{size}"
        assert client.get(url, headers={"Range": "bytes=0-1,4-5"}).status_code == 416
        head = client.head(url)
        assert head.status_code == 200 and head.content == b"" and head.headers["content-length"] == str(size)

        # Whitelist blocks unknown artifacts and every path-traversal form.
        for bad in ("input", "stems_zip_evil", "score", "..%2F..%2Fmusic2bass.sqlite3", "%2e%2e%2fdata", "bass.txt"):
            blocked = client.get(f"/api/jobs/{job_id}/artifacts/{bad}")
            assert blocked.status_code == 404, bad
            payload = blocked.json()["detail"]
            if isinstance(payload, dict):
                assert payload["code"] == "ARTIFACT_NOT_FOUND"
        assert client.get(f"/api/jobs/not-a-real-job/artifacts/bass_gp").status_code == 404
        # The GP is served as a real attachment only from its whitelisted artifact key.
        gp = client.get(f"/api/jobs/{job_id}/artifacts/bass_gp")
        assert gp.status_code == 200 and gp.content[:2] == b"PK"
        assert "attachment" in gp.headers["content-disposition"] and "pipeline-test_bass.gp" in gp.headers["content-disposition"]

        # ---- rescore: from notes.json only; audio/notes untouched, GP actually changes ----
        events_before = dict(job["stage_history"][-1])
        old_timings = dict(data["processing"]["timings_sec"])
        r = client.post(
            f"/api/jobs/{job_id}/rescore",
            json={"bpm": 120, "time_signature": "3/4", "max_fret": 24},
        )
        assert r.status_code == 200, r.text
        rescored = r.json()
        assert "仅重排谱面，不改变已生成音频" in rescored["rescore_notice"]
        assert rescored["bpm"] == 120 and rescored["time_signature"] == "3/4"
        assert rescored["score_revision"] == 2
        assert rescored["rescoring"]["revision"] == 2 and rescored["rescoring"]["changed_audio"] is False
        assert rescored["warnings"] is not None
        new_score = json.loads((job_dir / "score.json").read_text(encoding="utf-8"))
        assert new_score["bpm"] == 120 and new_score["time_signature"] == "3/4"
        assert new_score["bar_count"] != old_score["bar_count"] or new_score["bar_ticks"] != old_score["bar_ticks"]
        assert new_score["source_notes_sha256"] == data["notes_sha256"]
        new_validation = json.loads((job_dir / "gp_validation.json").read_text(encoding="utf-8"))
        assert new_validation["validated"] is True
        assert new_validation["node"]["tempo"] == 120 and new_validation["node"]["time_signature"] == [3, 4]
        new_gp = (job_dir / "bass.gp").read_bytes()
        assert new_gp != old_gp and new_gp[:2] == b"PK"
        assert inspect_gpif_container(job_dir / "bass.gp")["gpif_tuning_low_to_high"] == [28, 33, 38, 43]
        # The hard invariants: notes.json bytes AND mtime, every audio stem, processing.json, timings unchanged.
        assert notes_path.read_bytes() == notes_bytes
        assert notes_path.stat().st_mtime_ns == notes_mtime
        assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (job_dir / "stems").glob("*.wav")} == stems_before
        assert (job_dir / "processing.json").read_bytes() == processing_before
        after_job = client.get(f"/api/jobs/{job_id}").json()
        assert after_job["status"] == "succeeded" and after_job["score_revision"] == 2
        assert after_job["bpm"] == 120 and after_job["time_signature"] == "3/4"
        assert after_job["stage_history"][-1] == events_before
        assert after_job["stage_history"] == job["stage_history"]
        # The refreshed GP artifact size/body corresponds to the new export (and is still whitelisted).
        gp_after = client.get(f"/api/jobs/{job_id}/artifacts/bass_gp", headers={"Cache-Control": "no-cache"})
        assert gp_after.status_code == 200 and gp_after.content == new_gp
        refreshed = client.get(f"/api/jobs/{job_id}/result").json()
        assert refreshed["processing"]["timings_sec"] == old_timings  # no separation/transcription/export-stage rerun
        gp_artifact = next(a for a in refreshed["artifacts"] if a["key"] == "bass_gp")
        assert gp_artifact["size_bytes"] == len(new_gp) and gp_artifact["revision"] == 2

        # Invalid rescore leaves every delivered file and the score revision unchanged.
        before_bad = (job_dir / "bass.gp").read_bytes()
        bad_bpm = client.post(f"/api/jobs/{job_id}/rescore", json={"bpm": 93.75, "time_signature": "4/4", "max_fret": 24})
        assert bad_bpm.status_code == 422 and bad_bpm.json()["detail"]["code"] == "INVALID_BPM"
        bad_ts = client.post(f"/api/jobs/{job_id}/rescore", json={"bpm": 100, "time_signature": "7/7", "max_fret": 24})
        assert bad_ts.status_code == 422 and bad_ts.json()["detail"]["code"] == "INVALID_TIME_SIGNATURE"
        bad_fret = client.post(f"/api/jobs/{job_id}/rescore", json={"bpm": 100, "time_signature": "4/4", "max_fret": 0})
        assert bad_fret.status_code == 422
        detail = bad_fret.json()["detail"]
        assert detail["code"] == "OUT_OF_RANGE_NOTES"
        assert detail["details"]["notes"] and detail["details"]["notes"][0]["note"]
        assert "超出四弦贝斯" in detail["message"]
        assert (job_dir / "bass.gp").read_bytes() == before_bad
        assert client.get(f"/api/jobs/{job_id}").json()["score_revision"] == 2
        assert notes_path.read_bytes() == notes_bytes

        # Rescore on an unknown/not-succeeded job is rejected cleanly.
        unknown = client.post("/api/jobs/00000000-0000-0000-0000-000000000000/rescore", json={"bpm": 100, "time_signature": "4/4"})
        assert unknown.status_code == 404

    # Restart again after rescoring; the updated GP/result still preview and download.
    with TestClient(create_app(base_settings)) as client:
        again = client.get(f"/api/jobs/{job_id}/result")
        assert again.status_code == 200 and again.json()["bpm"] == 120
        assert client.get(f"/api/jobs/{job_id}/artifacts/bass_gp").content == new_gp


def test_startup_marks_previously_running_jobs_failed_as_interrupted(base_settings):
    init_db(base_settings)
    job_id = seed_queued_job(base_settings, mode="bass_remix")
    claimed = claim_next_job(base_settings)
    assert claimed["id"] == job_id and claimed["status"] == "separating"
    # Simulate a dead worker: API process startup calls recover_interrupted_jobs in its lifespan.
    with TestClient(create_app(base_settings)) as client:
        job = client.get(f"/api/jobs/{job_id}").json()
        assert job["status"] == "failed" and job["stage"] == "failed"
        assert job["error"]["code"] == "INTERRUPTED"
        assert job["error"]["stage"] == "separating"
        assert "重新提交" in job["error"]["message"]
        assert job["progress"] == 5
        r = client.get(f"/api/jobs/{job_id}/result")
        assert r.status_code == 409
        assert _detail(r)["code"] == "JOB_NOT_SUCCEEDED"
        assert _detail(r)["details"]["status"] == "failed"
        rescore = client.post(f"/api/jobs/{job_id}/rescore", json={"bpm": 100, "time_signature": "4/4"})
        assert rescore.status_code == 409
        assert rescore.json()["detail"]["code"] == "JOB_NOT_SUCCEEDED"


def test_download_names_are_uploaded_stem_plus_instrument_with_unicode_headers(tmp_path, monkeypatch):
    install_fake_pipeline(monkeypatch)
    settings = Settings.from_env(data_dir=tmp_path / "names-data")
    wav = _write_test_wav(tmp_path / "clip.wav", 2.4)
    display_name = "巡演 样带 (demo).wav"
    base = "巡演 样带 (demo)"
    with TestClient(create_app(settings)) as client:
        # ----- mode A: every stem carries the uploaded stem plus its instrument name -----
        response = _upload(client, "stems", wav, display_name)
        assert response.status_code == 202
        job_a = response.json()["id"]
        claimed = claim_next_job(settings)
        assert claimed["id"] == job_a
        assert process_job(settings, job_a) is True
        result_a = client.get(f"/api/jobs/{job_a}/result").json()
        files_a = {item["key"]: item["filename"] for item in result_a["artifacts"]}
        assert files_a["original"] == f"{base}_original.wav"
        for stem in STEM_ORDER:
            assert files_a[f"stem_{stem}"] == f"{base}_{stem}.wav"
        assert files_a["stems_zip"] == f"{base}_stems.zip"
        assert files_a["bass_gp"] == f"{base}_bass.gp"
        assert files_a["notes_json"] == f"{base}_notes.json"
        assert files_a["score_json"] == f"{base}_score.json"
        assert files_a["gp_validation_json"] == f"{base}_gp_validation.json"
        gp = client.get(f"/api/jobs/{job_a}/artifacts/bass_gp")
        disposition = gp.headers["content-disposition"]
        assert disposition.startswith("attachment; filename=")
        assert "filename*=UTF-8''" in disposition
        from urllib.parse import quote
        assert quote(f"{base}_bass.gp", safe="") in disposition
        # Filenames in JSON are the same names used by browser <a download>; the job dir stays UUID-only.
        assert "巡演" not in settings.job_dir(job_a).name

        # ----- mode B: new bass solo is `<upload>_bass.wav`; full remix/accompaniment keep role suffix -----
        response_b = _upload(client, "bass_remix", wav, display_name)
        assert response_b.status_code == 202
        job_b = response_b.json()["id"]
        claimed = claim_next_job(settings)
        assert claimed["id"] == job_b
        assert process_job(settings, job_b) is True
        result_b = client.get(f"/api/jobs/{job_b}/result").json()
        files_b = {item["key"]: item["filename"] for item in result_b["artifacts"]}
        assert files_b["bass_version"] == f"{base}_bass_version.wav"
        assert files_b["generated_bass"] == f"{base}_bass.wav"
        assert files_b["accompaniment"] == f"{base}_accompaniment.wav"
        assert files_b["bass_gp"] == f"{base}_bass.gp"
        assert files_b["harmony_json"] == f"{base}_harmony.json"
        assert files_b["mix_report_json"] == f"{base}_mix_report.json"
        assert "bass.wav" in client.get(f"/api/jobs/{job_b}/artifacts/generated_bass?download=1").headers["content-disposition"]
        assert quote(f"{base}_bass.wav", safe="") in client.get(f"/api/jobs/{job_b}/artifacts/generated_bass?download=1").headers["content-disposition"]

    # Helper rules: extension replaced, forbidden Windows path characters sanitised, stems keep full instrument names.
    assert artifact_download_filename("My Band - Demo.flac", "stem_vocals") == "My Band - Demo_vocals.wav"
    assert artifact_download_filename("My Band - Demo.wav", "generated_bass") == "My Band - Demo_bass.wav"
    assert artifact_download_filename("My Band - Demo.wav", "bass_gp") == "My Band - Demo_bass.gp"
    cleaned = artifact_download_filename('bad:name?*|"<x>.wav', "stem_guitar")
    assert cleaned.endswith("_guitar.wav")
    assert not any(ch in cleaned for ch in '<>:"/\\|?*')
    long_name = artifact_download_filename("x" * 300 + ".wav", "bass_gp")
    assert len(long_name) <= 120 and long_name.endswith("_bass.gp")


def test_legacy_two_mode_database_is_migrated_without_losing_jobs_or_artifacts(tmp_path):
    settings = Settings.from_env(data_dir=tmp_path / "legacy-data")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path)
    conn.executescript(
        """
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY,
            mode TEXT NOT NULL CHECK (mode IN ('stems', 'bass_remix')),
            original_filename TEXT NOT NULL,
            input_ext TEXT NOT NULL,
            duration_sec REAL NOT NULL,
            status TEXT NOT NULL,
            stage TEXT NOT NULL,
            progress INTEGER NOT NULL DEFAULT 0,
            error_code TEXT, error_stage TEXT, error_message TEXT, error_details_json TEXT,
            warnings_json TEXT NOT NULL DEFAULT '[]',
            bpm REAL, time_signature TEXT, key_estimate TEXT,
            note_count INTEGER, stem_count INTEGER, worker_pid INTEGER,
            meta_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            started_at TEXT, finished_at TEXT,
            score_revision INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE artifacts (
            job_id TEXT NOT NULL, name TEXT NOT NULL, label TEXT NOT NULL,
            type TEXT NOT NULL, format TEXT NOT NULL, group_name TEXT NOT NULL,
            content_type TEXT NOT NULL, relative_path TEXT NOT NULL,
            filename TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
            size_bytes INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
            PRIMARY KEY (job_id, name), FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
        );
        INSERT INTO jobs (id, mode, original_filename, input_ext, duration_sec, status, stage, progress, bpm, note_count, meta_json, created_at, updated_at, score_revision)
        VALUES ('legacy-job', 'bass_remix', 'legacy.wav', 'wav', 20.5, 'succeeded', 'succeeded', 100, 100, 17, '{"legacy": true}', '2026-12-22T00:00:00.000Z', '2026-12-22T00:00:01.000Z', 2);
        INSERT INTO artifacts (job_id, name, label, type, format, group_name, content_type, relative_path, filename, created_at)
        VALUES ('legacy-job', 'bass_gp', '谱面', 'score', 'gp', 'score', 'application/x-guitar-pro', 'bass.gp', 'legacy_bass.gp', '2026-12-22T00:00:01.000Z');
        """
    )
    conn.commit()
    conn.close()

    init_db(settings)
    preserved = get_job(settings, "legacy-job")
    assert preserved is not None and preserved["mode"] == "bass_remix"
    assert preserved["score_revision"] == 2 and preserved["meta"] == {"legacy": True}
    assert [a["filename"] for a in list_artifacts(settings, "legacy-job")] == ["legacy_bass.gp"]
    new_id = str(uuid.uuid4())
    created = create_job(
        settings,
        job_id=new_id,
        mode="melody_bass",
        original_filename="new.wav",
        input_ext="wav",
        duration_sec=6.0,
    )
    assert created["mode"] == "melody_bass" and created["status"] == "queued"
    conn = sqlite3.connect(settings.db_path)
    try:
        jobs_sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'jobs'").fetchone()[0]
        assert "'melody_bass'" in jobs_sql
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def test_demucs_quality_defaults_to_two_shift_ensemble_and_remains_configurable(tmp_path, monkeypatch):
    monkeypatch.delenv("M2B_DEMUCS_SHIFTS", raising=False)
    settings = Settings.from_env(data_dir=tmp_path / "quality-default")
    assert settings.demucs_shifts == 2
    assert settings.demucs_overlap == 0.25
    monkeypatch.setenv("M2B_DEMUCS_SHIFTS", "1")
    fast = Settings.from_env(data_dir=tmp_path / "quality-fast")
    assert fast.demucs_shifts == 1
