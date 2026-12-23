#!/usr/bin/env python
"""Measure Demucs shift/overlap settings against the synthetic sample's known stems.

This is a small CPU benchmark on one original synthetic fixture, not a claim about
commercial-music separation quality. Run from an installed repo:

    .venv\\Scripts\\python.exe scripts\\benchmark_separation.py
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from music2bass.config import Settings
from music2bass.separator import _set_demucs_cache_env


def _sdr(estimate: np.ndarray, reference: np.ndarray) -> dict[str, float]:
    est = np.asarray(estimate, dtype=np.float64).mean(axis=1)
    ref = np.asarray(reference, dtype=np.float64).mean(axis=1)
    size = min(est.size, ref.size)
    est, ref = est[:size] - est[:size].mean(), ref[:size] - ref[:size].mean()
    scale = float(np.dot(est, ref) / (np.dot(est, est) + 1e-18))
    target = scale * est
    sdr_db = float(10 * np.log10(np.dot(ref, ref) / (np.dot(ref - target, ref - target) + 1e-18)))
    corr = float(np.dot(ref, est) / (np.sqrt(np.dot(ref, ref) * np.dot(est, est)) + 1e-18))
    return {"sdr_db": round(sdr_db, 3), "corr": round(corr, 4), "scale": round(scale, 4)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "test-results" / "separation_quality_report.json"))
    parser.add_argument("--configs", default="1:0.25,2:0.25,2:0.5")
    args = parser.parse_args()
    scripts = ROOT / "scripts"
    sys.path.insert(0, str(scripts))
    import generate_sample
    from demucs import api as demucs_api

    settings = Settings.from_env()
    _set_demucs_cache_env(settings)
    mix, truth = generate_sample.render_demo()
    wav = torch.from_numpy(np.ascontiguousarray(mix.T.astype(np.float32)))
    results = []
    for item in args.configs.split(","):
        shifts_text, overlap_text = item.split(":")
        shifts, overlap = int(shifts_text), float(overlap_text)
        started = time.perf_counter()
        separator = demucs_api.Separator(
            model=settings.demucs_model, device="cpu", shifts=shifts, overlap=overlap,
            split=True, jobs=0, progress=False,
        )
        torch.manual_seed(0)
        _, separated = separator.separate_tensor(wav, sr=settings.sample_rate)
        row = {
            "shifts": shifts,
            "overlap": overlap,
            "seconds": round(time.perf_counter() - started, 2),
            "bass_vs_ground_truth_bass": _sdr(separated["bass"].detach().cpu().float().transpose(0, 1).numpy(), truth["bass"]),
            "drums_vs_ground_truth_drums": _sdr(separated["drums"].detach().cpu().float().transpose(0, 1).numpy(), truth["drums"]),
        }
        results.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    report = {
        "kind": "demucs_quality_benchmark",
        "model": settings.demucs_model,
        "device": "cpu",
        "sample": "synthetic demo_band.wav from scripts/generate_sample.py render_demo() with known internal stems",
        "metric": "SI-SDR after optimal scalar; one synthetic fixture, not a commercial-music quality claim",
        "results": results,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
