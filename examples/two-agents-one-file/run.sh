#!/usr/bin/env bash
# Two agents, one file, 03:12.
#
# Replays the whole lanes story in a throwaway directory, no installation:
# every command is `python3 -m lanes` straight from the checked out tree.
# Exits 0 only if every step behaves exactly as advertised.
set -u

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DEMO_DIR="$(mktemp -d "${TMPDIR:-/tmp}/lanes-demo.XXXXXX")"
STORE="$DEMO_DIR/.lanes"
trap 'rm -rf "$DEMO_DIR"' EXIT

say() { printf '\n# %s\n' "$*"; }

quote() { # print args, quoting the ones with spaces or globs
    local out="" a
    for a in "$@"; do
        case "$a" in
            *[\ \*\?]*) out="$out'$a' " ;;
            *) out="$out$a " ;;
        esac
    done
    printf '%s' "${out% }"
}

run() { # run <expected_exit> <lanes args...>
    local want="$1"
    shift
    printf '$ lanes %s\n' "$(quote "$@")"
    PYTHONPATH="$ROOT" python3 -m lanes "$@" --dir "$STORE"
    local got=$?
    if [ "$want" -ne 0 ]; then
        printf '$ echo $?\n%s\n' "$got"
    fi
    if [ "$got" -ne "$want" ]; then
        printf 'demo failed: expected exit %s, got %s\n' "$want" "$got" >&2
        exit 1
    fi
}

say "03:12. Two coding agents, one repo, nobody awake to referee."

say "Agent A (claude-1) takes the auth lane, and names the files it will touch."
run 0 claim auth-refactor --agent claude-1 --files 'src/auth/*.py' \
    --session sess-7 --summary 'token refresh keeps 401ing'

say "Agent B (codex-2) goes for the same lane. Refused, exit 2."
run 2 claim auth-refactor --agent codex-2

say "B tries a different lane name, but wants the same file. Refused too, exit 2."
run 2 claim api-docs --agent codex-2 --files 'src/auth/session.py'

say "A drops findings into the lane as they happen, not into a scrollback."
run 0 note auth-refactor --agent claude-1 'refresh token TTL is shorter than the session TTL'
run 0 note auth-refactor --agent claude-1 'repro: sleep 3600 then hit /me, always 401'

say "A's session dies mid-bug. The next session reads the handoff, not the issue title."
run 0 handoff auth-refactor

say "Closing without proof is refused. Saying 'done' is not proof. Exit 1."
run 1 done auth-refactor

say "Closing with proof works: the agent has to type the command it ran."
run 0 done auth-refactor --agent claude-1 \
    --proof 'pytest -q tests/test_auth.py: 12 passed' \
    --next 'backport to the mobile client'

say "And the ledger that recorded all of it is consistent."
run 0 doctor

say "The end. Every step above ran for real, in $STORE (now removed)."
