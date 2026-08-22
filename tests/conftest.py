from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from lanes.store import LaneStore  # noqa: E402


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / ".lanes").mkdir()
    return tmp_path


@pytest.fixture
def store(workspace):
    return LaneStore(workspace / ".lanes")


@pytest.fixture
def run_cli(workspace):
    """Run the real CLI in a subprocess, so exit codes are the real thing."""

    def _run(*args):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(PROJECT_ROOT)
        env["LANES_DIR"] = str(workspace / ".lanes")
        return subprocess.run(
            [sys.executable, "-m", "lanes"] + [str(arg) for arg in args],
            cwd=str(workspace),
            env=env,
            capture_output=True,
            text=True,
        )

    return _run
