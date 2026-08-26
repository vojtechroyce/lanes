# Two agents, one file, 03:12

It is 03:12. Two coding agents are working the same repo in two terminals, and nobody
is awake to referee.

**Agent A** (claude-1) is deep in an auth bug. **Agent B** (codex-2) has just been asked
to touch the docs, and its plan happens to include `src/auth/session.py`, the exact file
A is editing. Without coordination, B's write lands on top of A's four minutes later,
with no conflict marker and no error. This example replays what happens with `lanes` in
between:

1. A claims the `auth-refactor` lane and names its files (`src/auth/*.py`).
2. B tries to claim the same lane: refused, exit 2.
3. B tries a *different* lane name that wants the same file: refused too, exit 2.
   The collision check is on files, not on lane names.
4. A appends findings to the lane as it works.
5. A's session dies mid-bug. `lanes handoff` gives the next session the full context:
   what the lane is about, which files it holds, and the trail of notes.
6. Closing without `--proof` is refused, exit 1. Saying "done" is not proof.
7. Closing with proof works, and `lanes doctor` confirms the ledger is consistent.

## Run it

From the repo root, no installation needed (pure standard library, runs as
`python3 -m lanes` from the checkout):

```bash
./examples/two-agents-one-file/run.sh
# or
make demo
```

The script plays in a throwaway temp directory, asserts every exit code along the way,
and cleans up after itself. It exits 0 only if the whole story holds.
