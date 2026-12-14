"""Claude Code PreToolUse hook on Bash: two advisory rules, neither about RKA.

  - no loop that waits for a process name to disappear (`pgrep -f` matches the
    loop's own command line, so it never ends);
  - Codex runs as a registered job, with a deadline and a receipt.

They steer an agent towards the job wrapper; they are not a security boundary.
RKA's rules are enforced by the RKA gate (workbench/gate) on the HTTP requests
that reach RKA, not here.

Exit 0 allows the call. Exit 2 blocks it; stderr is what the agent reads.
"""
from __future__ import annotations

import json
import re
import sys

# A loop waiting for `pgrep -f <pattern>` to reach zero also matches its own
# command line, which contains the pattern, so it never ends. An agent that waited
# this way stayed blocked for over an hour after its Codex jobs had finished.
WAIT_LOOP = re.compile(r"\b(until|while)\b")
PGREP_F = re.compile(r"\bpgrep\s+(-[a-zA-Z]*f\b|--full\b|-[a-zA-Z]+\s+-f\b)")

# `codex exec` in command position (not as text inside a grep or an echo).
CODEX_EXEC = re.compile(r"(?:^|[;&|(]|\bnohup\s|\btimeout\s+\S+\s)\s*(?:\w+=\S+\s+)*codex\s+exec\b")


def check_bash(payload: dict) -> str | None:
    cmd = (payload.get("tool_input") or {}).get("command") or ""
    if WAIT_LOOP.search(cmd) and PGREP_F.search(cmd):
        return ("Blocked: a loop that waits for `pgrep -f` to reach zero matches its own command line "
                "and never ends. Start the job with `rka-aris job run` and wait with `rka-aris job wait NAME`.")
    if CODEX_EXEC.search(cmd):
        return ("Blocked: start Codex as a registered job so that it has a deadline and leaves a receipt: "
                "`rka-aris job run --id NAME --timeout SECONDS -- codex exec ...` (run it in the background), "
                "then `rka-aris job wait NAME`. The receipt records the exit code and whether it timed out.")
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        reason = check_bash(payload) if payload.get("tool_name") == "Bash" else None
    except Exception as exc:  # an unreadable call is let through: these rules are advice, not a boundary
        print(f"rka-aris-hook: could not read the call ({type(exc).__name__}); not checked", file=sys.stderr)
        return 0
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
