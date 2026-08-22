from __future__ import annotations

import pytest

from lanes.models import (
    DEFAULT_TTL_SECONDS,
    Event,
    LaneError,
    Lease,
    format_duration,
    normalize_file_patterns,
    parse_ttl,
    patterns_overlap,
    validate_lane,
)


@pytest.mark.parametrize(
    "value,expected",
    [(None, DEFAULT_TTL_SECONDS), ("90s", 90), ("30m", 1800), ("4h", 14400), ("2d", 172800), (45, 45), ("120", 120)],
)
def test_parse_ttl_accepts_known_shapes(value, expected):
    assert parse_ttl(value) == expected


@pytest.mark.parametrize("value", ["", "4hodiny", "-5m", "0", "h", "1.5h"])
def test_parse_ttl_rejects_nonsense(value):
    with pytest.raises(LaneError):
        parse_ttl(value)


def test_format_duration():
    assert format_duration(30) == "30s"
    assert format_duration(600) == "10m"
    assert format_duration(7200) == "2h"
    assert format_duration(7900) == "2h 11m"
    assert format_duration(180000) == "2d 2h"


@pytest.mark.parametrize("name", ["api", "src/api", "fix-2026.08", "a_b"])
def test_validate_lane_ok(name):
    assert validate_lane(name) == name


@pytest.mark.parametrize("name", ["", None, "  ", "-leading", "with space", "a" * 200])
def test_validate_lane_rejects(name):
    with pytest.raises(LaneError):
        validate_lane(name)


def test_normalize_file_patterns():
    assert normalize_file_patterns("src/b.py, ./src/a.py ,src/b.py") == ["src/a.py", "src/b.py"]
    assert normalize_file_patterns(["docs/"]) == ["docs/**"]
    assert normalize_file_patterns(None) == []


@pytest.mark.parametrize(
    "a,b,expected",
    [
        ("src/api.py", "src/api.py", True),
        ("src/*.py", "src/api.py", True),
        ("src/**", "src/deep/nested.py", True),
        ("src/api.py", "docs/readme.md", False),
        ("src/*.py", "tests/*.py", False),
        ("", "src/a.py", False),
    ],
)
def test_patterns_overlap(a, b, expected):
    assert patterns_overlap(a, b) is expected
    assert patterns_overlap(b, a) is expected


def test_lease_roundtrip_and_liveness():
    lease = Lease("api", "claude-1", 1000.0, 2000.0, ["src/*.py"], session="s1")
    assert lease.is_live(1999.0) is True
    assert lease.is_live(2000.0) is False
    again = Lease.from_dict(lease.to_dict())
    assert (again.lane, again.agent, again.expires_at, again.files) == (
        "api", "claude-1", 2000.0, ["src/*.py"],
    )


def test_event_to_dict_drops_empty_fields():
    payload = Event(kind="note", lane="api", epoch=1000.0, text="hello").to_dict()
    assert payload == {
        "ts": "1970-01-01T00:16:40Z",
        "epoch": 1000.0,
        "kind": "note",
        "lane": "api",
        "text": "hello",
    }
