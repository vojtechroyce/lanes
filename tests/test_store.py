from __future__ import annotations

import json
import time

import pytest

from lanes.models import LaneError, LaneHeld, utc_iso
from lanes.store import LaneStore, discover_dir


# ---------- claim ----------

def test_claim_happy_path(store):
    now = 1_000_000.0
    result = store.claim("api", "claude-1", files="src/api/*.py", ttl="4h", now=now)

    assert result["action"] == "claimed"
    lease = result["lease"]
    assert lease["agent"] == "claude-1"
    assert lease["expires_at"] == now + 14400
    assert lease["files"] == ["src/api/*.py"]

    snapshot = json.loads(store.leases_path.read_text(encoding="utf-8"))
    assert list(snapshot) == ["api"]

    events = store.read_events("api")
    assert [event.kind for event in events] == ["claim"]
    assert events[0].claimed_at == now and events[0].expires_at == now + 14400


def test_claim_collision_is_fail_closed(store):
    now = 1_000_000.0
    store.claim("api", "claude-1", ttl="4h", now=now)

    with pytest.raises(LaneHeld) as excinfo:
        store.claim("api", "codex-2", ttl="4h", now=now + 60)

    assert excinfo.value.exit_code == 2
    assert excinfo.value.detail["holder"] == "claude-1"
    assert excinfo.value.detail["reason"] == "held"
    assert "claude-1" in excinfo.value.message
    # A refused claim must not overwrite the holder nor append an event.
    assert store._read_leases()["api"].agent == "claude-1"
    assert [event.kind for event in store.read_events("api")] == ["claim"]


def test_same_agent_renews_and_keeps_claimed_at(store):
    now = 1_000_000.0
    store.claim("api", "claude-1", files="src/*.py", ttl="1h", now=now)
    result = store.claim("api", "claude-1", ttl="2h", now=now + 600)

    assert result["action"] == "renewed"
    lease = store._read_leases()["api"]
    assert lease.claimed_at == now
    assert lease.expires_at == now + 600 + 7200
    assert lease.files == ["src/*.py"]
    assert [event.kind for event in store.read_events("api")] == ["claim", "renew"]


def test_expired_lease_is_claimable_by_someone_else(store):
    now = 1_000_000.0
    store.claim("api", "claude-1", ttl="1h", now=now)

    with pytest.raises(LaneHeld):
        store.claim("api", "codex-2", now=now + 3599)

    result = store.claim("api", "codex-2", ttl="1h", now=now + 3601)
    assert result["action"] == "claimed"
    assert store._read_leases()["api"].agent == "codex-2"


def test_file_overlap_blocks_a_differently_named_lane(store):
    now = 1_000_000.0
    store.claim("api", "claude-1", files="src/api/*.py", ttl="4h", now=now)

    with pytest.raises(LaneHeld) as excinfo:
        store.claim("handlers", "codex-2", files="src/api/handlers.py", ttl="4h", now=now)

    detail = excinfo.value.detail
    assert excinfo.value.exit_code == 2
    assert detail["reason"] == "file_conflict"
    assert detail["conflict_lane"] == "api"
    assert detail["conflict_pattern"] == "src/api/*.py"
    assert "handlers" not in store._read_leases()


def test_file_overlap_ignores_same_agent_and_expired_leases(store):
    now = 1_000_000.0
    store.claim("api", "claude-1", files="src/api/*.py", ttl="1h", now=now)

    store.claim("api-docs", "claude-1", files="src/api/handlers.py", ttl="1h", now=now)
    store.claim("api-late", "codex-2", files="src/api/handlers.py", ttl="1h", now=now + 3601)

    assert {"api", "api-docs", "api-late"} <= set(store._read_leases())


def test_claim_requires_agent(store):
    with pytest.raises(LaneError) as excinfo:
        store.claim("api", "   ")
    assert excinfo.value.exit_code == 1


# ---------- done ----------

@pytest.mark.parametrize("proof", ["", "   ", None])
def test_done_without_proof_fails_with_error_code(store, proof):
    store.claim("api", "claude-1")
    with pytest.raises(LaneError) as excinfo:
        store.done("api", proof=proof)

    assert excinfo.value.exit_code == 1
    assert not isinstance(excinfo.value, LaneHeld)
    assert "api" in store._read_leases()
    assert [event.kind for event in store.read_events("api")] == ["claim"]


def test_done_closes_lane_and_records_proof(store):
    now = 1_000_000.0
    store.claim("api", "claude-1", files="src/*.py", now=now)
    result = store.done("api", proof="pytest -q: 41 passed", next_step="write the docs", now=now + 300)

    assert result["held_for"] == 300
    assert store._read_leases() == {}
    done_event = store.read_events("api")[-1]
    assert done_event.kind == "done"
    assert done_event.proof == "pytest -q: 41 passed"
    assert done_event.next == "write the docs"


def test_done_by_non_holder_is_refused(store):
    store.claim("api", "claude-1")
    with pytest.raises(LaneHeld) as excinfo:
        store.done("api", proof="suite green", agent="codex-2")

    assert excinfo.value.exit_code == 2
    assert "api" in store._read_leases()


def test_done_on_unclaimed_lane_is_an_error(store):
    with pytest.raises(LaneError) as excinfo:
        store.done("api", proof="suite green")
    assert excinfo.value.exit_code == 1


# ---------- note ----------

def test_note_appends_to_ledger(store):
    store.claim("api", "claude-1")
    store.note("api", "  double retry in the handler  ")
    event = store.read_events("api")[-1]
    assert event.kind == "note"
    assert event.text == "double retry in the handler"
    assert event.agent == "claude-1"


def test_note_rejects_empty_text_and_unknown_lane(store):
    store.claim("api", "claude-1")
    with pytest.raises(LaneError):
        store.note("api", "   ")
    with pytest.raises(LaneError):
        store.note("unknown-lane", "something")


def test_note_under_foreign_name_is_refused(store):
    store.claim("api", "claude-1")
    with pytest.raises(LaneHeld) as excinfo:
        store.note("api", "something", agent="codex-2")
    assert excinfo.value.exit_code == 2


# ---------- ledger ----------

def test_ledger_is_append_only(store):
    store.claim("api", "claude-1")
    after_claim = store.ledger_path.read_bytes()
    store.note("api", "first")
    store.note("api", "second")
    store.done("api", proof="suite green")
    final = store.ledger_path.read_bytes()

    assert final.startswith(after_claim)
    assert len(final.decode("utf-8").strip().splitlines()) == 4


# ---------- list ----------

def test_list_reports_status_agent_and_age(store):
    now = 1_000_000.0
    store.claim("live", "claude-1", ttl="4h", now=now)
    store.claim("stale", "codex-2", ttl="1h", now=now)
    store.claim("closed", "claude-1", ttl="4h", now=now)
    store.done("closed", proof="suite green", now=now + 60)

    rows = {row["lane"]: row for row in store.lanes(now=now + 7200)}
    assert rows["live"]["status"] == "active"
    assert rows["stale"]["status"] == "expired"
    assert rows["closed"]["status"] == "done"
    assert rows["closed"]["proof"] == "suite green"
    assert rows["live"]["agent"] == "claude-1"
    assert rows["live"]["expires_in"] == pytest.approx(7200)
    assert rows["stale"]["age"] == pytest.approx(7200)


# ---------- handoff ----------

def test_handoff_carries_full_history_in_order(store):
    now = 1_000_000.0
    store.claim(
        "api", "claude-1", files="src/api/*.py", ttl="4h",
        session="sess-7", summary="rewrite the handlers", now=now,
    )
    store.note("api", "first finding", now=now + 10)
    store.note("api", "second finding", now=now + 20)
    store.note("api", "third finding", now=now + 30)

    report = store.handoff("api", now=now + 40)

    assert report["status"] == "active"
    assert report["agent"] == "claude-1"
    assert report["session"] == "sess-7"
    assert report["summary"] == "rewrite the handlers"
    assert report["files"] == ["src/api/*.py"]
    assert report["opened_at"] == utc_iso(now)
    assert report["age"] == pytest.approx(40)
    assert report["expires_in"] == pytest.approx(14360)
    assert [note["text"] for note in report["notes"]] == ["first finding", "second finding", "third finding"]
    assert [note["epoch"] for note in report["notes"]] == [now + 10, now + 20, now + 30]
    assert [event["kind"] for event in report["events"]] == ["claim", "note", "note", "note"]
    assert report["proof"] is None


def test_handoff_of_a_closed_lane_shows_proof_and_next(store):
    now = 1_000_000.0
    store.claim("api", "claude-1", now=now)
    store.note("api", "note from the session that crashed", now=now + 5)
    store.done("api", proof="pytest -q: 41 passed", next_step="deploy to staging", now=now + 60)

    report = store.handoff("api", now=now + 90)
    assert report["status"] == "done"
    assert report["proof"] == "pytest -q: 41 passed"
    assert report["next"] == "deploy to staging"
    assert [note["text"] for note in report["notes"]] == ["note from the session that crashed"]
    assert report["expires_in"] is None


def test_handoff_of_unknown_lane_fails(store):
    with pytest.raises(LaneError):
        store.handoff("unknown-lane")


# ---------- gc ----------

def test_gc_removes_only_expired_leases(store):
    now = 1_000_000.0
    store.claim("live", "claude-1", ttl="4h", now=now)
    store.claim("stale", "codex-2", ttl="1h", now=now)

    result = store.gc(now=now + 3601)

    assert [item["lane"] for item in result["removed"]] == ["stale"]
    assert result["removed"][0]["agent"] == "codex-2"
    assert set(store._read_leases()) == {"live"}
    gc_event = store.read_events("stale")[-1]
    assert gc_event.kind == "gc"
    assert "expired" in (gc_event.reason or "")


def test_gc_on_clean_store_changes_nothing(store):
    store.claim("live", "claude-1", ttl="4h")
    before = store.ledger_path.read_bytes()
    result = store.gc()
    assert result["removed"] == []
    assert store.ledger_path.read_bytes() == before


def test_lane_is_claimable_after_gc(store):
    now = 1_000_000.0
    store.claim("api", "claude-1", ttl="1h", now=now)
    store.gc(now=now + 3601)
    assert store.claim("api", "codex-2", now=now + 3602)["action"] == "claimed"


# ---------- doctor ----------

def test_doctor_is_clean_on_a_healthy_store(store):
    store.claim("api", "claude-1", files="src/*.py")
    store.note("api", "something")
    store.claim("docs", "codex-2")
    store.done("docs", proof="suite green")

    report = store.doctor()
    assert report["ok"] is True
    assert report["issues"] == []
    assert report["events"] == 4
    assert report["lanes"] == 2
    assert report["active"] == 1


def test_doctor_detects_corrupt_leases_file(store):
    store.claim("api", "claude-1")
    store.leases_path.write_text("{ this is not json", encoding="utf-8")

    report = store.doctor()
    assert report["ok"] is False
    assert any("leases.json" in issue for issue in report["issues"])


def test_doctor_detects_a_lease_the_ledger_does_not_justify(store):
    now = 1_000_000.0
    store.claim("api", "claude-1", now=now)
    snapshot = json.loads(store.leases_path.read_text(encoding="utf-8"))
    snapshot["forged"] = dict(snapshot["api"], lane="forged")
    store.leases_path.write_text(json.dumps(snapshot), encoding="utf-8")

    report = store.doctor()
    assert report["ok"] is False
    assert any("forged" in issue for issue in report["issues"])


def test_doctor_detects_a_rewritten_holder(store):
    store.claim("api", "claude-1")
    snapshot = json.loads(store.leases_path.read_text(encoding="utf-8"))
    snapshot["api"]["agent"] = "somebody-else"
    store.leases_path.write_text(json.dumps(snapshot), encoding="utf-8")

    report = store.doctor()
    assert report["ok"] is False
    assert any("differs from the ledger" in issue for issue in report["issues"])


def test_doctor_detects_broken_ledger_lines(store):
    store.claim("api", "claude-1")
    with open(store.ledger_path, "a", encoding="utf-8") as handle:
        handle.write("{truncated line\n")

    report = store.doctor()
    assert report["ok"] is False
    assert any("unparseable" in issue for issue in report["issues"])


def test_doctor_only_warns_about_expired_leases(store):
    now = 1_000_000.0
    store.claim("api", "claude-1", ttl="1h", now=now)

    report = store.doctor(now=now + 3601)
    assert report["ok"] is True
    assert report["issues"] == []
    assert any("lanes gc" in warning for warning in report["warnings"])


# ---------- discovery ----------

def test_discover_prefers_env_then_existing_dir_then_git_root(tmp_path, monkeypatch):
    monkeypatch.setenv("LANES_DIR", str(tmp_path / "custom"))
    assert discover_dir(tmp_path) == tmp_path / "custom"

    monkeypatch.delenv("LANES_DIR")
    (tmp_path / ".git").mkdir()
    deep = tmp_path / "src" / "api"
    deep.mkdir(parents=True)
    assert discover_dir(deep) == tmp_path / ".lanes"

    (tmp_path / "src" / ".lanes").mkdir()
    assert discover_dir(deep) == tmp_path / "src" / ".lanes"


def test_store_creates_its_directory_on_first_claim(tmp_path):
    store = LaneStore(tmp_path / "fresh" / ".lanes")
    store.claim("api", "claude-1")
    assert store.ledger_path.exists() and store.leases_path.exists()
