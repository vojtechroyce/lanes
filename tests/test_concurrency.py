"""Two or more real processes hitting one store at once.

The key point: a small append to a JSONL file does not interleave on POSIX
even without a lock, so counting well formed lines proves nothing about the
lock. What the lock actually protects is the read modify write over
leases.json, which is what the first two tests attack.

The children synchronise on a shared start timestamp so they really meet
inside the critical section. Without that, interpreter startup jitter is
wider than the risk window and these tests would pass even with the lock
removed. Verified by removing the lock: both leases.json tests go red.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import PROJECT_ROOT

WORKERS = 8

CHILD = '''
import sys, time
sys.path.insert(0, {root!r})
from lanes.cli import main

start = float(sys.argv[1])
argv = sys.argv[2:]
while time.time() < start:
    time.sleep(0.0002)
sys.exit(main(argv))
'''


@pytest.fixture
def swarm(workspace):
    """Start n processes that all strike at the same instant."""
    child = workspace / "_child.py"
    child.write_text(CHILD.format(root=str(PROJECT_ROOT)), encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    env["LANES_DIR"] = str(workspace / ".lanes")

    def _run(argv_list, warmup=1.5):
        start = time.time() + warmup
        procs = [
            subprocess.Popen(
                [sys.executable, str(child), repr(start)] + argv,
                cwd=str(workspace),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for argv in argv_list
        ]
        results = []
        for proc in procs:
            out, err = proc.communicate(timeout=60)
            results.append((proc.returncode, out, err))
        return results

    return _run


def test_parallel_claims_of_different_lanes_all_survive(swarm, workspace, store):
    """Without the lock the leases overwrite each other and some vanish from leases.json."""
    argv_list = [
        ["claim", "lane-%d" % index, "--agent", "agent-%d" % index, "--ttl", "1h"]
        for index in range(WORKERS)
    ]

    results = swarm(argv_list)

    assert [code for code, _, _ in results] == [0] * WORKERS, results

    snapshot = json.loads((workspace / ".lanes" / "leases.json").read_text(encoding="utf-8"))
    assert sorted(snapshot) == sorted("lane-%d" % index for index in range(WORKERS))
    for index in range(WORKERS):
        assert snapshot["lane-%d" % index]["agent"] == "agent-%d" % index

    claims = [event for event in store.read_events() if event.kind == "claim"]
    assert len(claims) == WORKERS
    assert store.doctor()["ok"] is True


def test_parallel_claims_of_one_lane_leave_exactly_one_winner(swarm, workspace, store):
    argv_list = [
        ["claim", "contested", "--agent", "agent-%d" % index, "--ttl", "1h"]
        for index in range(WORKERS)
    ]

    results = swarm(argv_list)
    codes = [code for code, _, _ in results]

    assert codes.count(0) == 1, results
    assert codes.count(2) == WORKERS - 1, results
    assert set(codes) <= {0, 2}

    snapshot = json.loads((workspace / ".lanes" / "leases.json").read_text(encoding="utf-8"))
    assert list(snapshot) == ["contested"]

    winner = snapshot["contested"]["agent"]
    events = store.read_events("contested")
    assert [event.kind for event in events] == ["claim"]
    assert events[0].agent == winner
    assert store.doctor()["ok"] is True


def test_parallel_notes_land_as_whole_lines(swarm, workspace, store):
    store.claim("shared", "claude-1", ttl="1h")
    argv_list = [
        ["note", "shared", "note number %d" % index] for index in range(WORKERS)
    ]

    results = swarm(argv_list)
    assert [code for code, _, _ in results] == [0] * WORKERS, results

    lines = (workspace / ".lanes" / "ledger.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == WORKERS + 1
    for line in lines:
        json.loads(line)

    notes = sorted(event.text for event in store.read_events("shared") if event.kind == "note")
    assert notes == sorted("note number %d" % index for index in range(WORKERS))
