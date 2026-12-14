#!/usr/bin/env python3
"""Drop-in for ARIS's research_wiki.py that also syncs the wiki into RKA.

ARIS resolves `.aris/tools/research_wiki.py` before any other copy, so placing
this file there (`python -m rka_aris_bridge install-shim`) routes every ARIS
skill's wiki write through it without editing ARIS.

It runs ARIS's real helper with the same arguments and returns its exit code.
After a successful write it runs `rka-aris sync --wiki-only`. A sync failure is
a warning, never an error: ARIS's own output must still reach the user
(ARIS integration-contract policy B, side effect).
"""
import os
import subprocess
import sys
from pathlib import Path

# Helper writes, plus the calls ARIS skills make right after editing pages by
# hand (/result-to-claim edits idea outcomes directly, then rebuilds and logs).
WRITES = {"init", "ingest_paper", "add_claim", "upsert_idea", "add_experiment", "add_edge", "sync",
          "rebuild_query_pack", "rebuild_index", "log"}
HERE = Path(__file__).absolute()          # the .aris/tools path ARIS called, not the symlink target
BRIDGE = Path(__file__).resolve().parent.parent


def real_helper() -> Path:
    candidates = [HERE.parent / "research_wiki.aris.py"]
    repo = os.environ.get("ARIS_REPO")
    pointer = Path.home() / ".aris" / "repo"
    if not repo and pointer.exists():
        repo = pointer.read_text().strip()
    if repo:
        candidates.append(Path(repo) / "tools" / "research_wiki.py")
    candidates.append(Path.cwd() / "tools" / "research_wiki.py")
    for c in candidates:
        if c.exists() and c.resolve() != Path(__file__).resolve():
            return c
    sys.exit("rka-aris shim: ARIS research_wiki.py not found (set ARIS_REPO or rerun install-shim)")


def main() -> int:
    code = subprocess.call([sys.executable, str(real_helper()), *sys.argv[1:]])
    if code != 0 or len(sys.argv) < 2 or sys.argv[1] not in WRITES:
        return code
    if not (Path.cwd() / ".aris" / "rka.json").exists():
        return code
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(BRIDGE), os.environ.get("PYTHONPATH")]))}
    sync = subprocess.run([sys.executable, "-m", "rka_aris_bridge", "sync", "--wiki-only"],
                          env=env, capture_output=True, text=True)
    if sync.returncode == 0:
        print(sync.stdout.strip(), file=sys.stderr)
    else:
        print(f"WARN: rka-aris sync failed (wiki write kept; rerun `rka-aris sync`):\n{sync.stderr.strip()[-1500:]}",
              file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
