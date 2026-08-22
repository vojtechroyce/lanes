"""Lane storage: append only ledger, lease snapshot, fcntl.flock for mutations."""
from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .models import (
    DEFAULT_TTL_SECONDS,
    Event,
    LaneError,
    LaneHeld,
    Lease,
    format_duration,
    normalize_file_patterns,
    parse_ttl,
    patterns_overlap,
    utc_iso,
    validate_lane,
)

try:  # fcntl is missing only on Windows, where this tool deliberately does not run
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

DIR_NAME = ".lanes"
LEDGER_NAME = "ledger.jsonl"
LEASES_NAME = "leases.json"
LOCK_NAME = "lock"


def discover_dir(start: Optional[Path] = None) -> Path:
    """Locate the .lanes directory: env, nearest existing .lanes, git root, else cwd."""
    env = os.environ.get("LANES_DIR")
    if env:
        return Path(env).expanduser()
    here = Path(start or Path.cwd()).resolve()
    for candidate in [here] + list(here.parents):
        if (candidate / DIR_NAME).is_dir():
            return candidate / DIR_NAME
    for candidate in [here] + list(here.parents):
        if (candidate / ".git").exists():
            return candidate / DIR_NAME
    return here / DIR_NAME


class LaneStore:
    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        self.ledger_path = self.dir / LEDGER_NAME
        self.leases_path = self.dir / LEASES_NAME
        self.lock_path = self.dir / LOCK_NAME

    @classmethod
    def discover(cls, start: Optional[Path] = None) -> "LaneStore":
        return cls(discover_dir(start))

    # ---------- low level ----------

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        if fcntl is None:  # pragma: no cover
            raise LaneError("lanes needs the fcntl module, which this platform lacks")
        self.dir.mkdir(parents=True, exist_ok=True)
        # The lock file is never unlinked. If a holder deleted it on release, a
        # second process would lock the orphaned inode while a third locked a
        # freshly created file, putting two of them inside the critical section.
        # flock is also released when the process dies, which O_EXCL is not.
        fd = os.open(str(self.lock_path), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _read_leases(self) -> Dict[str, Lease]:
        if not self.leases_path.exists():
            return {}
        try:
            raw = json.loads(self.leases_path.read_text(encoding="utf-8") or "{}")
        except ValueError as exc:
            raise LaneError("%s is not valid JSON (%s), run lanes doctor" % (self.leases_path, exc))
        if not isinstance(raw, dict):
            raise LaneError("%s does not contain a lane object" % (self.leases_path,))
        return {name: Lease.from_dict(item) for name, item in raw.items()}

    def _write_leases(self, leases: Dict[str, Lease]) -> None:
        payload = {name: lease.to_dict() for name, lease in sorted(leases.items())}
        tmp = self.dir / ("%s.tmp.%d" % (LEASES_NAME, os.getpid()))
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(tmp), str(self.leases_path))

    def _append(self, event: Event) -> None:
        line = json.dumps(event.to_dict(), ensure_ascii=False, sort_keys=True) + "\n"
        fd = os.open(str(self.ledger_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            os.write(fd, line.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)

    def read_events(self, lane: Optional[str] = None) -> List[Event]:
        events, _ = self._read_events_raw()
        if lane is None:
            return events
        return [event for event in events if event.lane == lane]

    def _read_events_raw(self) -> Tuple[List[Event], List[int]]:
        """Return parsed events plus the line numbers that failed to parse."""
        events: List[Event] = []
        broken: List[int] = []
        if not self.ledger_path.exists():
            return events, broken
        with open(self.ledger_path, "r", encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    if not isinstance(data, dict) or not data.get("lane"):
                        raise ValueError("missing lane")
                    events.append(Event.from_dict(data))
                except (ValueError, TypeError):
                    broken.append(number)
        return events, broken

    @staticmethod
    def _replay(events: List[Event]) -> Dict[str, Lease]:
        """Replay the ledger into lease state. This is how doctor audits the snapshot."""
        leases: Dict[str, Lease] = {}
        for event in events:
            if event.kind in ("claim", "renew"):
                if event.claimed_at is None or event.expires_at is None:
                    continue
                leases[event.lane] = Lease(
                    lane=event.lane,
                    agent=str(event.agent or ""),
                    claimed_at=float(event.claimed_at),
                    expires_at=float(event.expires_at),
                    files=list(event.files or []),
                    session=event.session,
                    summary=event.text,
                )
            elif event.kind in ("done", "release", "gc"):
                leases.pop(event.lane, None)
        return leases

    # ---------- commands ----------

    def claim(
        self,
        lane: str,
        agent: str,
        files: Any = None,
        ttl: Any = None,
        session: Optional[str] = None,
        summary: Optional[str] = None,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        lane = validate_lane(lane)
        agent = str(agent or "").strip()
        if not agent:
            raise LaneError("claim needs a non empty --agent")
        ttl_seconds = parse_ttl(ttl)
        patterns = normalize_file_patterns(files)
        now = time.time() if now is None else now

        with self._locked():
            leases = self._read_leases()
            current = leases.get(lane)
            renewing = False

            if current is not None and current.is_live(now):
                if current.agent != agent:
                    raise LaneHeld(
                        "lane %s is held by %s, expires in %s"
                        % (lane, current.agent, format_duration(current.expires_at - now)),
                        {
                            "lane": lane,
                            "reason": "held",
                            "holder": current.agent,
                            "expires_at": current.expires_at,
                            "expires_in": current.expires_at - now,
                            "files": current.files,
                        },
                    )
                renewing = True

            # File collision: two differently named lanes touching the same files
            # is exactly the case where agents overwrite each other's work.
            for other in leases.values():
                if other.lane == lane or other.agent == agent or not other.is_live(now):
                    continue
                for mine in patterns:
                    for theirs in other.files:
                        if patterns_overlap(mine, theirs):
                            raise LaneHeld(
                                "files %s collide with lane %s held by %s (pattern %s)"
                                % (mine, other.lane, other.agent, theirs),
                                {
                                    "lane": lane,
                                    "reason": "file_conflict",
                                    "holder": other.agent,
                                    "conflict_lane": other.lane,
                                    "pattern": mine,
                                    "conflict_pattern": theirs,
                                },
                            )

            claimed_at = current.claimed_at if renewing and current else now
            if renewing and current and not patterns:
                patterns = list(current.files)
            lease = Lease(
                lane=lane,
                agent=agent,
                claimed_at=claimed_at,
                expires_at=now + ttl_seconds,
                files=patterns,
                session=session or (current.session if renewing and current else None),
                summary=summary or (current.summary if renewing and current else None),
            )
            leases[lane] = lease
            self._write_leases(leases)
            self._append(
                Event(
                    kind="renew" if renewing else "claim",
                    lane=lane,
                    epoch=now,
                    agent=agent,
                    session=lease.session,
                    text=lease.summary,
                    files=lease.files or None,
                    ttl=ttl_seconds,
                    claimed_at=lease.claimed_at,
                    expires_at=lease.expires_at,
                )
            )
        return {
            "ok": True,
            "action": "renewed" if renewing else "claimed",
            "lease": lease.to_dict(),
            "expires_in": ttl_seconds,
        }

    def note(
        self,
        lane: str,
        text: str,
        agent: Optional[str] = None,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        lane = validate_lane(lane)
        text = (text or "").strip()
        if not text:
            raise LaneError("note needs a non empty text")
        now = time.time() if now is None else now
        with self._locked():
            leases = self._read_leases()
            known = bool(self.read_events(lane)) or lane in leases
            if not known:
                raise LaneError("lane %s is not in the ledger" % (lane,))
            current = leases.get(lane)
            if agent and current is not None and current.is_live(now) and current.agent != agent:
                raise LaneHeld(
                    "lane %s is held by %s, refusing to write a note under a foreign name"
                    % (lane, current.agent),
                    {"lane": lane, "reason": "held", "holder": current.agent},
                )
            self._append(
                Event(
                    kind="note",
                    lane=lane,
                    epoch=now,
                    agent=agent or (current.agent if current else None),
                    text=text,
                )
            )
        return {"ok": True, "action": "noted", "lane": lane, "text": text}

    def done(
        self,
        lane: str,
        proof: str,
        agent: Optional[str] = None,
        next_step: Optional[str] = None,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        lane = validate_lane(lane)
        proof = (proof or "").strip()
        if not proof:
            raise LaneError(
                "refusing to close lane %s without proof, pass --proof with what backs it" % (lane,)
            )
        now = time.time() if now is None else now
        with self._locked():
            leases = self._read_leases()
            current = leases.get(lane)
            if current is None:
                raise LaneError("lane %s is not claimed, nothing to close" % (lane,))
            if agent and current.agent != agent:
                raise LaneHeld(
                    "lane %s is held by %s, not by %s" % (lane, current.agent, agent),
                    {"lane": lane, "reason": "held", "holder": current.agent},
                )
            del leases[lane]
            self._write_leases(leases)
            self._append(
                Event(
                    kind="done",
                    lane=lane,
                    epoch=now,
                    agent=current.agent,
                    session=current.session,
                    proof=proof,
                    next=next_step,
                    files=current.files or None,
                )
            )
        return {
            "ok": True,
            "action": "done",
            "lane": lane,
            "agent": current.agent,
            "proof": proof,
            "next": next_step,
            "held_for": now - current.claimed_at,
        }

    def lanes(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        now = time.time() if now is None else now
        events = self.read_events()
        leases = self._read_leases()
        names = sorted(set([event.lane for event in events]) | set(leases.keys()))
        out = []
        for name in names:
            own = [event for event in events if event.lane == name]
            lease = leases.get(name)
            last = own[-1] if own else None
            done_event = None
            for event in reversed(own):
                if event.kind == "done":
                    done_event = event
                    break
                if event.kind in ("claim", "renew"):
                    break
            if lease is not None and lease.is_live(now):
                status = "active"
            elif lease is not None:
                status = "expired"
            elif done_event is not None:
                status = "done"
            else:
                status = "released"
            row = {
                "lane": name,
                "status": status,
                "agent": lease.agent if lease else (last.agent if last else None),
                "files": lease.files if lease else (done_event.files if done_event else []),
                "notes": len([event for event in own if event.kind == "note"]),
                "events": len(own),
                "last_event": last.kind if last else None,
                "last_ts": last.ts if last else None,
                "last_epoch": last.epoch if last else 0.0,
                "age": now - own[0].epoch if own else 0.0,
            }
            if lease is not None:
                row["claimed_at"] = lease.claimed_at
                row["expires_at"] = lease.expires_at
                row["expires_in"] = lease.expires_at - now
                row["held_for"] = now - lease.claimed_at
            if done_event is not None:
                row["proof"] = done_event.proof
                row["next"] = done_event.next
            out.append(row)
        out.sort(key=lambda row: row["last_epoch"], reverse=True)
        return out

    def handoff(self, lane: str, now: Optional[float] = None) -> Dict[str, Any]:
        lane = validate_lane(lane)
        now = time.time() if now is None else now
        events = self.read_events(lane)
        leases = self._read_leases()
        if not events and lane not in leases:
            raise LaneError("lane %s is not in the ledger" % (lane,))
        rows = [row for row in self.lanes(now=now) if row["lane"] == lane]
        row = rows[0] if rows else {"lane": lane, "status": "unknown"}
        opened = None
        for event in events:
            if event.kind == "claim":
                opened = event
                break
        return {
            "lane": lane,
            "status": row.get("status"),
            "agent": row.get("agent"),
            "session": next((event.session for event in reversed(events) if event.session), None),
            "summary": next(
                (event.text for event in events if event.kind in ("claim", "renew") and event.text),
                None,
            ),
            "files": row.get("files") or [],
            "opened_at": opened.ts if opened else None,
            "age": row.get("age", 0.0),
            "expires_at": utc_iso(row["expires_at"]) if row.get("expires_at") else None,
            "expires_in": row.get("expires_in"),
            "notes": [
                {"ts": event.ts, "epoch": event.epoch, "agent": event.agent, "text": event.text}
                for event in events
                if event.kind == "note"
            ],
            "proof": row.get("proof"),
            "next": row.get("next"),
            "events": [event.to_dict() for event in events],
        }

    def gc(self, now: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        removed = []
        with self._locked():
            leases = self._read_leases()
            for name, lease in sorted(leases.items()):
                if not lease.is_live(now):
                    removed.append(
                        {
                            "lane": name,
                            "agent": lease.agent,
                            "expired_for": now - lease.expires_at,
                            "files": lease.files,
                        }
                    )
            if removed:
                for item in removed:
                    del leases[item["lane"]]
                self._write_leases(leases)
                for item in removed:
                    self._append(
                        Event(
                            kind="gc",
                            lane=item["lane"],
                            epoch=now,
                            agent=item["agent"],
                            reason="lease expired %s ago" % format_duration(item["expired_for"]),
                        )
                    )
        return {"ok": True, "action": "gc", "removed": removed, "kept": len(self._read_leases())}

    def doctor(self, now: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        issues: List[str] = []
        warnings: List[str] = []

        events, broken = self._read_events_raw()
        if broken:
            issues.append(
                "ledger has unparseable lines: %s"
                % ", ".join(str(number) for number in broken[:20])
            )

        leases: Dict[str, Lease] = {}
        leases_readable = True
        if not self.dir.exists():
            issues.append("directory %s does not exist" % (self.dir,))
            leases_readable = False
        else:
            try:
                leases = self._read_leases()
            except LaneError as exc:
                leases_readable = False
                issues.append("leases.json: %s" % (exc.message,))

        if leases_readable:
            rebuilt = self._replay(events)
            for name in sorted(set(leases) - set(rebuilt)):
                issues.append("lane %s sits in leases.json but does not follow from the ledger" % (name,))
            for name in sorted(set(rebuilt) - set(leases)):
                issues.append("lane %s follows from the ledger but is missing in leases.json" % (name,))
            for name in sorted(set(leases) & set(rebuilt)):
                snap, calc = leases[name], rebuilt[name]
                if snap.agent != calc.agent or abs(snap.expires_at - calc.expires_at) > 0.001:
                    issues.append(
                        "lane %s differs from the ledger: snapshot says %s until %s, ledger says %s until %s"
                        % (name, snap.agent, utc_iso(snap.expires_at), calc.agent, utc_iso(calc.expires_at))
                    )
            expired = sorted(name for name, lease in leases.items() if not lease.is_live(now))
            if expired:
                warnings.append("expired leases waiting to be cleaned: %s, run lanes gc" % ", ".join(expired))

        for event in events:
            if event.kind not in ("claim", "renew", "note", "done", "release", "gc"):
                issues.append("unknown event kind %r on lane %s" % (event.kind, event.lane))
                break

        return {
            "ok": not issues,
            "dir": str(self.dir),
            "events": len(events),
            "lanes": len(set(event.lane for event in events) | set(leases.keys())),
            "active": len([lease for lease in leases.values() if lease.is_live(now)]),
            "issues": issues,
            "warnings": warnings,
        }
