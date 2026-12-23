from __future__ import annotations

import math
import uuid
from pathlib import Path
from typing import Any, Optional

import numpy as np

from music2bass import pipeline
from music2bass.audio import read_audio, rms, write_wav_pcm16
from music2bass.config import Settings
from music2bass.constants import STEM_ORDER
from music2bass.database import claim_next_job, create_job, init_db
from music2bass.errors import AppError

FAKE_DURATION = 6.0
SR = 44100


def sine_stereo(freq: float, frames: int, amp: float, phase: float = 0.0) -> np.ndarray:
    t = np.arange(frames, dtype=np.float64) / SR
    signal = amp * np.sin(2 * np.pi * freq * t + phase)
    return np.repeat(signal.astype(np.float32)[:, None], 2, axis=1)


def fake_separation(
    settings: Settings,
    original_wav: Path,
    stems_dir: Path,
    *,
    progress_callback=None,
    silent_bass: bool = False,
) -> dict[str, Any]:
    sr, original = read_audio(original_wav)
    frames = original.shape[0]
    frequencies = {
        "vocals": 330.0,
        "drums": 146.8,
        "bass": 55.0,
        "guitar": 220.0,
        "piano": 523.25,
        "other": 659.25,
    }
    reports = []
    paths = {}
    stems_dir.mkdir(parents=True, exist_ok=True)
    for index, name in enumerate(STEM_ORDER):
        amp = 0.07
        if name == "bass":
            amp = 0.0 if silent_bass else 0.16
        elif name == "drums":
            amp = 0.045
        signal = sine_stereo(frequencies[name], frames, amp, phase=index * 0.13)
        if name == "drums":
            # A little amplitude modulation gives the fake drum stem percussive energy.
            t = np.arange(frames) / SR
            envelope = 0.3 + 0.7 * np.exp(-((t % 0.3) / 0.035))
            signal = signal * envelope[:, None].astype(np.float32)
        path = stems_dir / f"{name}.wav"
        write_wav_pcm16(path, signal, sr=sr)
        paths[name] = path
        if progress_callback:
            progress_callback(12 + index * 7)
        reports.append(
            {
                "name": name,
                "path": f"stems/{name}.wav",
                "frames": frames,
                "duration_sec": frames / sr,
                "samplerate": sr,
                "channels": 2,
                "subtype": "PCM_16",
                "peak": float(np.max(np.abs(signal))),
                "rms": rms(signal),
                "silent": rms(signal) < 1e-5,
            }
        )
    if progress_callback:
        progress_callback(56)
    return {
        "separator": {
            "name": "Demucs",
            "model": "htdemucs_6s",
            "demucs_version": "fake-test",
            "torch_version": "fake-test",
            "device": "cpu",
            "shifts": 2,
            "overlap": 0.25,
            "inference_seconds": 0.0,
            "target_frames": frames,
            "sample_rate": sr,
            "stems": reports,
            "uniform_stem_gain": 1.0,
            "length_adjusted": {},
        },
        "warnings": [],
        "stem_paths": {k: str(v) for k, v in paths.items()},
    }


FAKE_NOTES = [
    {"start_sec": 0.0, "end_sec": 1.4, "midi": 36, "velocity": 96, "confidence": 0.9, "source": "basic_pitch_onnx"},
    {"start_sec": 1.5, "end_sec": 2.0, "midi": 33, "velocity": 88, "confidence": 0.85, "source": "basic_pitch_onnx"},
    {"start_sec": 3.0, "end_sec": 3.6, "midi": 40, "velocity": 92, "confidence": 0.8, "source": "basic_pitch_onnx"},
    {"start_sec": 4.5, "end_sec": 5.2, "midi": 43, "velocity": 90, "confidence": 0.81, "source": "basic_pitch_onnx"},
]


def fake_transcribe(settings: Settings, stem_path: Path, *, duration_sec: float, progress_callback=None) -> dict[str, Any]:
    if progress_callback:
        progress_callback(65)
        progress_callback(71)
    return {
        "notes": [dict(note) for note in FAKE_NOTES if note["start_sec"] < duration_sec],
        "warnings": [{"code": "FAKE_TRANSCRIPTION_WARNING", "message": "测试替身转录警告。", "details": None}],
        "filtering": {"raw_note_events": 7, "removed_short": 2, "removed_low_confidence": 1, "notes_out": len(FAKE_NOTES)},
        "meta": {"model": "fake-basic-pitch", "inference_seconds": 0.0, "stem": "stems/bass.wav"},
    }


def fake_harmony_payload(duration_sec: float = FAKE_DURATION) -> dict[str, Any]:
    bpm = 100
    period = 60.0 / bpm
    beats = [round(i * period, 6) for i in range(int(math.floor(duration_sec / period)))]
    downbeats = [beats[i] for i in range(0, len(beats), 4)]
    chords = [
        {"start_sec": 0.0, "end_sec": 1.2, "root": "C", "root_pc": 0, "quality": "major", "symbol": "C", "confidence": 0.9, "conservative": False, "template": "major_triad"},
        {"start_sec": 1.2, "end_sec": 2.4, "root": "F", "root_pc": 5, "quality": "major", "symbol": "F", "confidence": 0.88, "conservative": False, "template": "major_triad"},
        {"start_sec": 2.4, "end_sec": 3.6, "root": "A", "root_pc": 9, "quality": "minor", "symbol": "Am", "confidence": 0.86, "conservative": False, "template": "minor_triad"},
        {"start_sec": 3.6, "end_sec": 4.8, "root": "G", "root_pc": 7, "quality": "major", "symbol": "G", "confidence": 0.84, "conservative": False, "template": "major_triad"},
        {"start_sec": 4.8, "end_sec": duration_sec, "root": "C", "root_pc": 0, "quality": "major", "symbol": "C", "confidence": 0.9, "conservative": False, "template": "major_triad"},
    ]
    key = {
        "tonic": "C", "tonic_pc": 0, "mode": "major", "label": "C major",
        "confidence": 0.9, "profile_correlation": 0.8, "margin": 0.1,
        "runner_up": {"label": "A minor", "correlation": 0.7},
    }
    return {
        "version": 1, "format": "music2bass-harmony-v1",
        "bpm": bpm, "bpm_raw_fit": 100.01, "bpm_source": "fake-test",
        "beat_period_sec": period, "first_beat_sec": 0.0, "first_downbeat_sec": 0.0,
        "downbeat_phase": 0, "time_signature": "4/4",
        "time_signature_numerator": 4, "time_signature_denominator": 4,
        "beat_times_sec": beats, "downbeat_times_sec": downbeats,
        "bar_ranges_sec": [[a, min(duration_sec, a + 2.4)] for a in downbeats],
        "key": key, "key_estimate": "C major", "chords": chords,
        "harmony_confidence": 0.88, "key_confidence": 0.9,
        "conservative_mode": False, "low_confidence": False,
        "thresholds": {"harmony_confidence": 0.5, "key_confidence": 0.45},
        "assumptions": ["fake deterministic harmony for pipeline tests"],
        "warnings": [], "analysis": {"sampled_slots": len(chords), "chroma": "fake", "chroma_source": "non_bass_harmonic_stems"},
    }


class FakeHarmonyAnalyzer:
    def __init__(self, config):
        self.config = config

    def analyze(self, audio, *, sample_rate: int, duration_sec: Optional[float] = None, chord_audio=None, chord_sample_rate=None):
        return fake_harmony_payload(float(duration_sec or FAKE_DURATION))


FAKE_MELODY_NOTES = [
    {"start_sec": 0.0, "end_sec": 0.65, "midi": 69, "velocity": 100, "confidence": 0.9, "amplitude": 0.9, "source": "basic_pitch_onnx", "source_stem": "vocals"},
    {"start_sec": 0.8, "end_sec": 1.75, "midi": 76, "velocity": 98, "confidence": 0.88, "amplitude": 0.88, "source": "basic_pitch_onnx", "source_stem": "vocals"},
    {"start_sec": 1.95, "end_sec": 2.7, "midi": 72, "velocity": 94, "confidence": 0.83, "amplitude": 0.83, "source": "basic_pitch_onnx", "source_stem": "vocals"},
    {"start_sec": 2.9, "end_sec": 3.8, "midi": 74, "velocity": 96, "confidence": 0.86, "amplitude": 0.86, "source": "basic_pitch_onnx", "source_stem": "vocals"},
    {"start_sec": 4.0, "end_sec": 5.2, "midi": 76, "velocity": 97, "confidence": 0.87, "amplitude": 0.87, "source": "basic_pitch_onnx", "source_stem": "vocals"},
]


def fake_melody_sources(settings, stem_paths, *, duration_sec, config, progress_callback=None, stem_rms=None):
    if progress_callback:
        progress_callback(35)
        progress_callback(100)
    notes = [dict(note) for note in FAKE_MELODY_NOTES if note["start_sec"] < duration_sec]
    return {
        "sources": [
            {
                "stem": "vocals",
                "label": "人声",
                "notes": notes,
                "stats": {"raw_events": len(notes) + 3, "candidates": len(notes)},
                "rms": 0.08,
                "eligible": True,
                "meta": {"model": "fake-melody-basic-pitch", "inference_seconds": 0.0},
            }
        ],
        "excluded": {"piano": "rms_below_floor:0.001<0.0016", "guitar": "rms_below_floor:0", "other": "rms_below_floor:0"},
        "rms": {"vocals": 0.08, "piano": 0.001, "guitar": 0.0, "other": 0.0},
        "rms_floor": 0.0016,
        "warnings": [],
    }


def install_fake_pipeline(monkeypatch, *, silent_bass: bool = False) -> None:
    def _separate(settings, original_wav, stems_dir, progress_callback=None):
        return fake_separation(
            settings, original_wav, stems_dir, progress_callback=progress_callback, silent_bass=silent_bass
        )

    monkeypatch.setattr(pipeline, "separate_stems", _separate)
    monkeypatch.setattr(pipeline, "transcribe_bass_stem", fake_transcribe)
    monkeypatch.setattr(pipeline, "transcribe_melody_sources", fake_melody_sources)
    monkeypatch.setattr(pipeline, "HarmonyAnalyzer", FakeHarmonyAnalyzer)


def seed_queued_job(settings: Settings, *, mode: str, duration_sec: float = FAKE_DURATION) -> str:
    init_db(settings)
    job_id = str(uuid.uuid4())
    job_dir = settings.job_dir(job_id)
    (job_dir / "input").mkdir(parents=True, exist_ok=True)
    frames = int(round(duration_sec * SR))
    # Deterministic original preview with several components so harmony/mix checks are meaningful.
    audio = sine_stereo(330.0, frames, 0.05) + sine_stereo(220.0, frames, 0.045) + sine_stereo(55.0, frames, 0.08)
    audio *= (0.7 / max(1e-9, float(np.max(np.abs(audio)))))
    write_wav_pcm16(job_dir / "original.wav", audio.astype(np.float32), sr=SR)
    create_job(
        settings,
        job_id=job_id,
        mode=mode,
        original_filename="pipeline-test.wav",
        input_ext="wav",
        duration_sec=duration_sec,
    )
    pipeline.register_spec_artifact(settings, job_id, "original")
    return job_id


def run_fake_job(settings: Settings, mode: str) -> str:
    job_id = seed_queued_job(settings, mode=mode)
    claimed = claim_next_job(settings)
    assert claimed is not None and claimed["id"] == job_id
    pipeline.process_job(settings, job_id)
    return job_id
