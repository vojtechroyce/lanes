"""Data models and pure helpers. No I/O, no side effects."""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

DEFAULT_TTL_SECONDS = 4 * 60 * 60

# Events that change lane state. The ledger is append only, so this is also
# the complete list of what a replay has to understand.
LIFECYCLE_KINDS = ("claim", "renew", "done", "release", "gc")
EVENT_KINDS = LIFECYCLE_KINDS + ("note",)

_LANE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$")
_TTL_RE = re.compile(r"^(\d+)\s*([smhd]?)$", re.IGNORECASE)
_TTL_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}


class LaneError(Exception):
    """Ordinary failure. The CLI maps it to exit code 1."""

    exit_code = 1

    def __init__(self, message: str, detail: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail or {}


class LaneHeld(LaneError):
    """Somebody else holds the lane. Exit code 2, so shell conditionals can branch on it."""

    exit_code = 2


def utc_iso(epoch: float) -> str:
    """ISO 8601 in UTC. We also store the raw epoch, because fromisoformat
    cannot parse the Z suffix before Python 3.11."""
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ttl(value: Any) -> int:
    if value is None:
        return DEFAULT_TTL_SECONDS
    if isinstance(value, bool):
        raise LaneError("invalid ttl: %r" % (value,))
    if isinstance(value, (int, float)):
        seconds = int(value)
    else:
        match = _TTL_RE.match(str(value).strip())
        if not match:
            raise LaneError("invalid ttl %r, expected something like 90s, 30m, 4h, 2d" % (value,))
        seconds = int(match.group(1)) * _TTL_UNITS[match.group(2).lower()]
    if seconds <= 0:
        raise LaneError("ttl must be positive, got %r" % (value,))
    return seconds


def format_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    if seconds < 60:
        return "%ds" % seconds
    if seconds < 3600:
        return "%dm" % (seconds // 60)
    if seconds < 86400:
        rest = (seconds % 3600) // 60
        return "%dh %dm" % (seconds // 3600, rest) if rest else "%dh" % (seconds // 3600)
    rest = (seconds % 86400) // 3600
    return "%dd %dh" % (seconds // 86400, rest) if rest else "%dd" % (seconds // 86400)


def validate_lane(name: Any) -> str:
    name = "" if name is None else str(name).strip()
    if not _LANE_RE.match(name):
        raise LaneError(
            "invalid lane name %r, allowed are letters, digits and . _ / -" % (name,)
        )
    return name


def normalize_file_patterns(files: Any) -> List[str]:
    """Accepts a list or a comma separated string, returns sorted unique patterns."""
    if not files:
        return []
    if isinstance(files, str):
        raw = files.split(",")
    else:
        raw = list(files)
    out = []
    for item in raw:
        pattern = str(item).strip()
        if pattern.startswith("./"):
            pattern = pattern[2:]
        if pattern.endswith("/"):
            pattern = pattern + "**"
        if pattern and pattern not in out:
            out.append(pattern)
    return sorted(out)


def patterns_overlap(a: str, b: str) -> bool:
    """Conservative overlap test for two glob patterns.

    fnmatch lets a star cross a slash, so src/*.py also matches src/api/x.py.
    That leans towards false positives, which is the correct direction of error
    for a fail closed gate. It is documented in the README, not a bug.
    """
    if not a or not b:
        return False
    if a == b:
        return True
    return fnmatch.fnmatch(a, b) or fnmatch.fnmatch(b, a)


@dataclass
class Lease:
    lane: str
    agent: str
    claimed_at: float
    expires_at: float
    files: List[str] = field(default_factory=list)
    session: Optional[str] = None
    summary: Optional[str] = None

    def is_live(self, now: float) -> bool:
        return now < self.expires_at

    def to_dict(self) -> Dict[str, Any]:
        return {
            "lane": self.lane,
            "agent": self.agent,
            "claimed_at": self.claimed_at,
            "claimed_at_iso": utc_iso(self.claimed_at),
            "expires_at": self.expires_at,
            "expires_at_iso": utc_iso(self.expires_at),
            "files": list(self.files),
            "session": self.session,
            "summary": self.summary,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "Lease":
        if not isinstance(data, dict):
            raise LaneError("lease entry is not an object: %r" % (data,))
        try:
            return cls(
                lane=str(data["lane"]),
                agent=str(data["agent"]),
                claimed_at=float(data["claimed_at"]),
                expires_at=float(data["expires_at"]),
                files=list(data.get("files") or []),
                session=data.get("session"),
                summary=data.get("summary"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LaneError("malformed lease entry: %s" % (exc,))


@dataclass
class Event:
    """One ledger line. Empty fields are left out of the JSON."""

    kind: str
    lane: str
    epoch: float
    agent: Optional[str] = None
    session: Optional[str] = None
    text: Optional[str] = None
    files: Optional[List[str]] = None
    proof: Optional[str] = None
    next: Optional[str] = None
    ttl: Optional[int] = None
    claimed_at: Optional[float] = None
    expires_at: Optional[float] = None
    reason: Optional[str] = None

    @property
    def ts(self) -> str:
        return utc_iso(self.epoch)

    def to_dict(self) -> Dict[str, Any]:
        out = {"ts": self.ts, "epoch": self.epoch, "kind": self.kind, "lane": self.lane}
        for key in (
            "agent", "session", "text", "files", "proof",
            "next", "ttl", "claimed_at", "expires_at", "reason",
        ):
            value = getattr(self, key)
            if value not in (None, [], ""):
                out[key] = value
        return out

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Event":
        return cls(
            kind=str(data.get("kind", "")),
            lane=str(data.get("lane", "")),
            epoch=float(data.get("epoch", 0.0)),
            agent=data.get("agent"),
            session=data.get("session"),
            text=data.get("text"),
            files=data.get("files"),
            proof=data.get("proof"),
            next=data.get("next"),
            ttl=data.get("ttl"),
            claimed_at=data.get("claimed_at"),
            expires_at=data.get("expires_at"),
            reason=data.get("reason"),
        )
