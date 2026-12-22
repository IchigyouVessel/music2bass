from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from music2bass.config import Settings  # noqa: E402


@pytest.fixture
def base_settings(tmp_path) -> Settings:
    return Settings.from_env(data_dir=tmp_path / "data")


@pytest.fixture
def workspace_root() -> Path:
    return ROOT

