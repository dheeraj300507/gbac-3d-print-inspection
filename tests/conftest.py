from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gbac.config import Job  # noqa: E402
from gbac.envelope import Envelope  # noqa: E402


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def envelope() -> Envelope:
    return Envelope.load(ROOT / "configs" / "envelope.json")


@pytest.fixture(scope="session")
def job() -> Job:
    return Job.load(ROOT / "configs" / "job.example.json")


@pytest.fixture
def frames_dir(tmp_path: Path) -> Path:
    """A replay folder with a frame for every layer the tests inspect."""
    directory = tmp_path / "frames"
    directory.mkdir()
    for layer in range(1, 61):
        (directory / f"layer_{layer:04d}.jpg").write_bytes(
            b"\xff\xd8\xff\xe0" + bytes([layer % 256]) * 32
        )
    return directory
