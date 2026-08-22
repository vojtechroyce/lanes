"""Command line interface. Human readable by default, --json for agents.

Exit codes: 0 ok, 1 error, 2 lane held by another agent.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .models import LaneError, LaneHeld, format_duration
from .store import LaneStore

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_HELD = 2


class Parser(argparse.ArgumentParser):
    """argparse exits usage errors with code 2, which here means held by another."""

    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        sys.stderr.write("%s: error: %s\n" % (self.prog, message))
        raise SystemExit(EXIT_ERROR)


def _emit(payload: Dict[str, Any], lines: Sequence[str], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        for line in lines:
            print(line)


def _common(sub: argparse.ArgumentParser) -> argparse.ArgumentParser:
    sub.add_argument("--dir", help="path to the .lanes directory, otherwise discovered upwards from cwd")
    sub.add_argument("--json", action="store_true", help="machine readable output")
    return sub


def build_parser() -> Parser:
    parser = Parser(
        prog="lanes",
        description="Coordination layer for parallel AI coding agents.",
    )
    subs = parser.add_subparsers(dest="command")

    claim = _common(subs.add_parser("claim", help="take a lane, fail closed if somebody holds it"))
    claim.add_argument("name")
    claim.add_argument("--agent", required=True, help="agent or session identifier")
    claim.add_argument("--files", help="comma separated globs, e.g. src/api/*.py,docs/")
    claim.add_argument("--ttl", default="4h", help="lease lifetime, e.g. 90s, 30m, 4h, 2d")
    claim.add_argument("--session", help="session id, carried into the handoff")
    claim.add_argument("--summary", help="what this lane is about")

    done = _common(subs.add_parser("done", help="close a lane, proof required"))
    done.add_argument("name")
    done.add_argument("--proof", help="what backs the claim that it is done, required")
    done.add_argument("--agent", help="verify that the holder is the one closing")
    done.add_argument("--next", dest="next_step", help="what the next session should pick up")

    listing = _common(subs.add_parser("list", help="overview of lanes"))
    listing.add_argument("--active", action="store_true", help="live lanes only")

    note = _common(subs.add_parser("note", help="append a finding to a lane"))
    note.add_argument("name")
    note.add_argument("text", nargs="+")
    note.add_argument("--agent", help="verify that the holder is the one writing")

    handoff = _common(subs.add_parser("handoff", help="full lane context for the next session"))
    handoff.add_argument("name")

    _common(subs.add_parser("gc", help="clean up expired leases"))
    _common(subs.add_parser("doctor", help="check store consistency"))
    return parser


def _store(args: argparse.Namespace) -> LaneStore:
    if getattr(args, "dir", None):
        return LaneStore(Path(args.dir).expanduser())
    return LaneStore.discover()


def _cmd_claim(store: LaneStore, args: argparse.Namespace) -> int:
    result = store.claim(
        args.name,
        agent=args.agent,
        files=args.files,
        ttl=args.ttl,
        session=args.session,
        summary=args.summary,
    )
    lease = result["lease"]
    verb = "renewed" if result["action"] == "renewed" else "claimed"
    lines = [
        "lane %s %s by %s" % (lease["lane"], verb, lease["agent"]),
        "  expires: %s (in %s)" % (lease["expires_at_iso"], format_duration(result["expires_in"])),
    ]
    if lease["files"]:
        lines.append("  files:   %s" % ", ".join(lease["files"]))
    if lease["summary"]:
        lines.append("  about:   %s" % lease["summary"])
    _emit(result, lines, args.json)
    return EXIT_OK


def _cmd_done(store: LaneStore, args: argparse.Namespace) -> int:
    result = store.done(
        args.name, proof=args.proof or "", agent=args.agent, next_step=args.next_step
    )
    lines = [
        "lane %s closed by %s after %s"
        % (result["lane"], result["agent"], format_duration(result["held_for"])),
        "  proof: %s" % result["proof"],
    ]
    if result["next"]:
        lines.append("  next:  %s" % result["next"])
    _emit(result, lines, args.json)
    return EXIT_OK


def _cmd_list(store: LaneStore, args: argparse.Namespace) -> int:
    rows = store.lanes()
    if args.active:
        rows = [row for row in rows if row["status"] == "active"]
    payload = {"ok": True, "count": len(rows), "lanes": rows}
    if args.json:
        _emit(payload, [], True)
        return EXIT_OK
    if not rows:
        print("no lanes yet")
        return EXIT_OK
    width = max(len(row["lane"]) for row in rows)
    lines = []
    for row in rows:
        if row["status"] == "active":
            when = "expires in %s" % format_duration(row["expires_in"])
        elif row["status"] == "expired":
            when = "expired %s ago" % format_duration(-row["expires_in"])
        else:
            when = "age %s" % format_duration(row["age"])
        lines.append(
            "%-9s %-*s %-16s %s" % (row["status"], width, row["lane"], row["agent"] or "?", when)
        )
    _emit(payload, lines, False)
    return EXIT_OK


def _cmd_note(store: LaneStore, args: argparse.Namespace) -> int:
    result = store.note(args.name, " ".join(args.text), agent=args.agent)
    _emit(result, ["noted on %s" % result["lane"]], args.json)
    return EXIT_OK


def _cmd_handoff(store: LaneStore, args: argparse.Namespace) -> int:
    report = store.handoff(args.name)
    lines = [
        "HANDOFF %s" % report["lane"],
        "=" * (8 + len(report["lane"])),
        "status:  %s" % report["status"],
        "agent:   %s" % (report["agent"] or "?"),
    ]
    if report["session"]:
        lines.append("session: %s" % report["session"])
    if report["summary"]:
        lines.append("about:   %s" % report["summary"])
    if report["opened_at"]:
        lines.append("opened:  %s (%s ago)" % (report["opened_at"], format_duration(report["age"])))
    if report["expires_at"]:
        lines.append(
            "expires: %s (in %s)"
            % (report["expires_at"], format_duration(report["expires_in"] or 0))
        )
    if report["files"]:
        lines.append("files:   %s" % ", ".join(report["files"]))
    lines.append("")
    if report["notes"]:
        count = len(report["notes"])
        lines.append("trail (%d %s):" % (count, "note" if count == 1 else "notes"))
        for note in report["notes"]:
            lines.append("  [%s] %s: %s" % (note["ts"], note["agent"] or "?", note["text"]))
    else:
        lines.append("trail: no notes")
    if report["proof"]:
        lines.append("")
        lines.append("proof:   %s" % report["proof"])
    if report["next"]:
        lines.append("next:    %s" % report["next"])
    _emit(report, lines, args.json)
    return EXIT_OK


def _cmd_gc(store: LaneStore, args: argparse.Namespace) -> int:
    result = store.gc()
    if result["removed"]:
        lines = ["cleaned %d expired lease(s):" % len(result["removed"])]
        for item in result["removed"]:
            lines.append(
                "  %s (agent %s, expired %s ago)"
                % (item["lane"], item["agent"], format_duration(item["expired_for"]))
            )
    else:
        lines = ["nothing to clean, %d active lease(s)" % result["kept"]]
    _emit(result, lines, args.json)
    return EXIT_OK


def _cmd_doctor(store: LaneStore, args: argparse.Namespace) -> int:
    report = store.doctor()
    lines = [
        "store:  %s" % report["dir"],
        "%d events, %d lanes, %d active" % (report["events"], report["lanes"], report["active"]),
    ]
    for warning in report["warnings"]:
        lines.append("WARNING: %s" % warning)
    for issue in report["issues"]:
        lines.append("ISSUE:   %s" % issue)
    lines.append("verdict: %s" % ("consistent" if report["ok"] else "inconsistent"))
    _emit(report, lines, args.json)
    return EXIT_OK if report["ok"] else EXIT_ERROR


COMMANDS = {
    "claim": _cmd_claim,
    "done": _cmd_done,
    "list": _cmd_list,
    "note": _cmd_note,
    "handoff": _cmd_handoff,
    "gc": _cmd_gc,
    "doctor": _cmd_doctor,
}


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_ERROR
    try:
        return COMMANDS[args.command](_store(args), args)
    except LaneError as exc:
        if args.json:
            payload = dict(exc.detail)
            payload.update({"ok": False, "error": exc.message})
            print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            sys.stderr.write("lanes: %s\n" % exc.message)
        return EXIT_HELD if isinstance(exc, LaneHeld) else EXIT_ERROR
    except OSError as exc:
        sys.stderr.write("lanes: filesystem error: %s\n" % exc)
        return EXIT_ERROR


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
