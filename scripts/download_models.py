#!/usr/bin/env python
"""Download pinned, non-committed model weights into the local models/ directory."""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from music2bass.config import Settings, find_demucs_weight  # noqa: E402

BASIC_PITCH_URL = "https://github.com/spotify/basic-pitch/raw/main/basic_pitch/saved_models/icassp_2022/nmp.onnx"
BASIC_PITCH_SHA256 = "2c3c1d144bfa61ad236e92e169c13535c880469a12a047d4e73451f2c059a0ec"
DEMUCS_REPO = "adefossez/HTDemucs-6s"
DEMUCS_FILES = {
    "htdemucs_6s.yaml": "207405151270af8fd81c2373c25d27950916682ac91dca7884a11ce13dad6f58",
    "5c90dfd2.safetensors": "d2a1745f0744721f6b8ca5bf469b67c651ea5ed1b52998cab033b2158609d411",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_basic_pitch(settings: Settings, *, offline: bool = False) -> Path:
    target = settings.basic_pitch_model_path
    if target.is_file() and sha256_file(target) == BASIC_PITCH_SHA256:
        print(f"[ok] Basic Pitch ONNX already cached: {target}")
        return target
    if offline:
        raise RuntimeError(f"Offline mode: Basic Pitch weights are missing or invalid at {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".onnx.part")
    print(f"[download] Basic Pitch nmp.onnx <- {BASIC_PITCH_URL}")
    with requests.get(BASIC_PITCH_URL, stream=True, timeout=120, allow_redirects=True) as response:
        response.raise_for_status()
        with tmp.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=1024 * 256):
                if chunk:
                    handle.write(chunk)
    digest = sha256_file(tmp)
    if digest != BASIC_PITCH_SHA256:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Basic Pitch checksum mismatch: got {digest}")
    os.replace(tmp, target)
    print(f"[ok] Basic Pitch ONNX saved: {target}")
    return target


def download_demucs(settings: Settings, *, offline: bool = False) -> Path:
    os.environ["HF_HUB_CACHE"] = str(settings.demucs_cache_dir)
    os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    if offline:
        os.environ["HF_HUB_OFFLINE"] = "1"
    else:
        os.environ.pop("HF_HUB_OFFLINE", None)
    weight = find_demucs_weight(settings.demucs_cache_dir)
    if weight is not None and sha256_file(weight) == DEMUCS_FILES["5c90dfd2.safetensors"]:
        print(f"[ok] Demucs htdemucs_6s already cached: {weight}")
        return weight
    try:
        from huggingface_hub import hf_hub_download
    except Exception as exc:
        raise RuntimeError("huggingface_hub is not installed; run uv pip sync requirements.lock first.") from exc
    settings.demucs_cache_dir.mkdir(parents=True, exist_ok=True)
    downloaded: dict[str, str] = {}
    for filename in DEMUCS_FILES:
        print(f"[download] {DEMUCS_REPO}/{filename} -> {settings.demucs_cache_dir}")
        path = hf_hub_download(
            repo_id=DEMUCS_REPO,
            filename=filename,
            cache_dir=str(settings.demucs_cache_dir),
            local_files_only=offline,
        )
        digest = sha256_file(Path(path))
        if digest != DEMUCS_FILES[filename]:
            raise RuntimeError(f"Demucs checksum mismatch for {filename}: got {digest}")
        downloaded[filename] = path
    weight = find_demucs_weight(settings.demucs_cache_dir)
    if weight is None:
        raise RuntimeError("Demucs download finished but snapshot weight was not found in the local cache.")
    print(f"[ok] Demucs htdemucs_6s cached: {weight}")
    return weight


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download Music2Bass model weights (not tracked in git)")
    parser.add_argument("--offline", action="store_true", help="Use existing local cache only; never touch the network")
    parser.add_argument("--basic-pitch-only", action="store_true")
    parser.add_argument("--demucs-only", action="store_true")
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    try:
        if not args.demucs_only:
            download_basic_pitch(settings, offline=args.offline)
        if not args.basic_pitch_only:
            download_demucs(settings, offline=args.offline)
    except Exception as exc:
        print(f"[error] 模型下载失败：{exc}", file=sys.stderr)
        print("[error] 如果已有模型缓存，可运行 .\\scripts\\setup.ps1 -Offline 或 python scripts\\download_models.py --offline。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

