from __future__ import annotations

import json
import time


def test_claim_and_done_round_trip(run_cli):
    claimed = run_cli("claim", "api", "--agent", "claude-1", "--files", "src/api/*.py")
    assert claimed.returncode == 0
    assert "api" in claimed.stdout and "claude-1" in claimed.stdout

    closed = run_cli("done", "api", "--proof", "pytest -q: 41 passed")
    assert closed.returncode == 0
    assert "pytest -q: 41 passed" in closed.stdout


def test_collision_exits_with_code_two(run_cli):
    assert run_cli("claim", "api", "--agent", "claude-1").returncode == 0

    blocked = run_cli("claim", "api", "--agent", "codex-2")
    assert blocked.returncode == 2
    assert "claude-1" in blocked.stderr
    assert blocked.stdout == ""


def test_file_conflict_exits_with_code_two(run_cli):
    run_cli("claim", "api", "--agent", "claude-1", "--files", "src/api/*.py")
    blocked = run_cli("claim", "other", "--agent", "codex-2", "--files", "src/api/handlers.py")
    assert blocked.returncode == 2
    assert "api" in blocked.stderr


def test_expired_lease_frees_the_lane_in_real_time(run_cli):
    assert run_cli("claim", "api", "--agent", "claude-1", "--ttl", "1s").returncode == 0
    assert run_cli("claim", "api", "--agent", "codex-2", "--ttl", "1s").returncode == 2

    time.sleep(1.1)

    taken = run_cli("claim", "api", "--agent", "codex-2")
    assert taken.returncode == 0
    assert "codex-2" in taken.stdout


def test_done_without_proof_exits_one_not_two(run_cli):
    run_cli("claim", "api", "--agent", "claude-1")

    missing = run_cli("done", "api")
    assert missing.returncode == 1
    assert "proof" in missing.stderr

    empty = run_cli("done", "api", "--proof", "   ")
    assert empty.returncode == 1

    # The lane stayed open, a fail closed refusal must not close anything.
    listing = run_cli("list", "--active", "--json")
    assert json.loads(listing.stdout)["count"] == 1


def test_argparse_errors_also_exit_one(run_cli):
    assert run_cli("claim", "api").returncode == 1
    assert run_cli("no-such-command").returncode == 1
    assert run_cli().returncode == 1


def test_json_output_is_machine_readable(run_cli):
    claimed = json.loads(run_cli("claim", "api", "--agent", "claude-1", "--json").stdout)
    assert claimed["ok"] is True
    assert claimed["lease"]["agent"] == "claude-1"

    blocked = run_cli("claim", "api", "--agent", "codex-2", "--json")
    payload = json.loads(blocked.stdout)
    assert blocked.returncode == 2
    assert payload["ok"] is False
    assert payload["holder"] == "claude-1"
    assert payload["reason"] == "held"


def test_list_filters_and_reports(run_cli):
    run_cli("claim", "api", "--agent", "claude-1")
    run_cli("claim", "docs", "--agent", "codex-2")
    run_cli("done", "docs", "--proof", "suite green")

    everything = json.loads(run_cli("list", "--json").stdout)
    assert everything["count"] == 2
    assert {row["lane"]: row["status"] for row in everything["lanes"]} == {
        "api": "active",
        "docs": "done",
    }

    active = json.loads(run_cli("list", "--active", "--json").stdout)
    assert [row["lane"] for row in active["lanes"]] == ["api"]

    human = run_cli("list")
    assert "active" in human.stdout and "api" in human.stdout
    assert run_cli("list").returncode == 0


def test_list_on_empty_store_is_not_an_error(run_cli):
    empty = run_cli("list")
    assert empty.returncode == 0
    assert "no lanes yet" in empty.stdout


def test_note_and_handoff_render_the_full_context(run_cli):
    run_cli("claim", "api", "--agent", "claude-1", "--session", "sess-7", "--summary", "rewrite handlers")
    run_cli("note", "api", "the", "retry", "was", "doubled")
    run_cli("note", "api", "cache", "is", "never", "invalidated")

    handoff = run_cli("handoff", "api")
    assert handoff.returncode == 0
    assert "HANDOFF api" in handoff.stdout
    assert "sess-7" in handoff.stdout
    assert "rewrite handlers" in handoff.stdout
    assert handoff.stdout.index("the retry was doubled") < handoff.stdout.index("cache is never invalidated")

    payload = json.loads(run_cli("handoff", "api", "--json").stdout)
    assert [note["text"] for note in payload["notes"]] == [
        "the retry was doubled",
        "cache is never invalidated",
    ]


def test_note_under_a_foreign_name_exits_two(run_cli):
    run_cli("claim", "api", "--agent", "claude-1")
    blocked = run_cli("note", "api", "foreign", "write", "--agent", "codex-2")
    assert blocked.returncode == 2


def test_gc_cleans_expired_leases(run_cli):
    run_cli("claim", "api", "--agent", "claude-1", "--ttl", "1s")
    quiet = run_cli("gc")
    assert quiet.returncode == 0
    assert "nothing to clean" in quiet.stdout

    time.sleep(1.1)

    cleaned = run_cli("gc", "--json")
    payload = json.loads(cleaned.stdout)
    assert cleaned.returncode == 0
    assert [item["lane"] for item in payload["removed"]] == ["api"]
    assert json.loads(run_cli("list", "--active", "--json").stdout)["count"] == 0


def test_doctor_exit_codes(run_cli, workspace):
    run_cli("claim", "api", "--agent", "claude-1")

    clean = run_cli("doctor")
    assert clean.returncode == 0
    assert "consistent" in clean.stdout

    (workspace / ".lanes" / "leases.json").write_text("{ broken", encoding="utf-8")
    broken = run_cli("doctor")
    assert broken.returncode == 1
    assert "ISSUE" in broken.stdout

    payload = json.loads(run_cli("doctor", "--json").stdout)
    assert payload["ok"] is False
    assert payload["issues"]


def test_dir_flag_overrides_discovery(run_cli, workspace):
    other = workspace / "elsewhere"
    assert run_cli("claim", "api", "--agent", "claude-1", "--dir", str(other)).returncode == 0
    assert (other / "ledger.jsonl").exists()
    assert not (workspace / ".lanes" / "ledger.jsonl").exists()
