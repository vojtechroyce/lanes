# vhs tape for the lanes demo: two agents, one file, 03:12.
# Render from the repo root with: vhs examples/demo.tape

Output examples/demo.gif

Set Shell bash
Set FontSize 17
Set Width 1200
Set Height 800
Set Padding 16
Set Theme "Dracula"
Set TypingSpeed 25ms

Hide
Type `export LANES_STORE="$(mktemp -d)/.lanes"; lanes() { PYTHONPATH="$PWD" python3 -m lanes "$@" --dir "$LANES_STORE"; }; clear`
Enter
Show

Type "# 03:12. Agent A takes the auth lane, and names its files."
Enter
Sleep 1.5s
Type "lanes claim auth-refactor --agent claude-1 --files 'src/auth/*.py' --summary 'token refresh keeps 401ing'"
Enter
Sleep 2.5s

Type "# Agent B wants the same lane. Refused."
Enter
Sleep 1.5s
Type "lanes claim auth-refactor --agent codex-2; echo exit=$?"
Enter
Sleep 2.5s

Type "# B tries another lane name, same file. Refused too."
Enter
Sleep 1.5s
Type "lanes claim api-docs --agent codex-2 --files 'src/auth/session.py'; echo exit=$?"
Enter
Sleep 2.5s

Type "# A leaves findings in the lane, then its session dies."
Enter
Sleep 1.5s
Type "lanes note auth-refactor --agent claude-1 'repro: sleep 3600 then hit /me, always 401'"
Enter
Sleep 2s

Type "clear"
Enter
Type "# The next session picks up from the ledger, not the issue title."
Enter
Sleep 1.5s
Type "lanes handoff auth-refactor"
Enter
Sleep 3.5s

Type "# Closing without proof is refused."
Enter
Sleep 1.5s
Type "lanes done auth-refactor; echo exit=$?"
Enter
Sleep 2.5s

Type "# Closing with proof works. Doctor agrees."
Enter
Sleep 1.5s
Type "lanes done auth-refactor --proof 'pytest -q: 12 passed'"
Enter
Sleep 2s
Type "lanes doctor"
Enter
Sleep 4s
