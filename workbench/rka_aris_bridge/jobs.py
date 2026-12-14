"""Registered long jobs (a Codex audit, a long estimation): a deadline and a receipt.

  rka-aris job run --id NAME [--timeout SECONDS] [--expect-no-changes] -- COMMAND...
  rka-aris job wait NAME [--timeout SECONDS]
  rka-aris job list

`run` starts COMMAND in its own process group, ends the group at the deadline and
always leaves NAME.json: exit code, times, whether it timed out. The agent waits
for that file with `wait`, never for a process name. Output goes to NAME.out and
NAME.err beside the receipt. Standard library only.

--expect-no-changes is for a reviewer that may read the project but must not write
to it (Codex runs here without its own sandbox, which cannot start in the container).
The wrapper snapshots the project's files before and after (all of them, except where
jobs and reviewers are meant to write) and the receipt lists every path that changed.
A job during which one changed exits 3; so does one whose snapshot could not be taken.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

JOB_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
TIMED_OUT, STILL_RUNNING, LOST, CHANGED = 124, 75, 3, 3
GIT_NOISE = (".git/objects/", ".git/logs/", ".git/lfs/")          # change without the project changing
GIT_NOISE_FILES = {".git/index", ".git/ORIG_HEAD", ".git/FETCH_HEAD", ".git/COMMIT_EDITMSG"}
# Finder writes .DS_Store on its own when a person looks at a folder on the host; it failed
# two 35-minute audits in round r3b. Only a real one is left out of the snapshot: a regular
# file of that name, small, with Finder's own header. Anything else under that name, and
# every other file, is compared.
DS_STORE_MAX = 1 << 20


def finder_metadata(full: str, name: str) -> bool:
    if name != ".DS_Store" or os.path.islink(full) or not os.path.isfile(full):
        return False
    try:
        if os.path.getsize(full) > DS_STORE_MAX:
            return False
        with open(full, "rb") as fh:
            return fh.read(8)[4:8] == b"Bud1"
    except OSError:
        return False


HASH_LIMIT = 1 << 20


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_json(path: Path, value) -> None:
    """Replace `path` in one step, so a reader never sees half a file."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def jobs_dir(root: Path) -> Path:
    run_dir = os.environ.get("RKA_ARIS_RUN_DIR")
    return (Path(run_dir) if run_dir else root / ".aris") / "jobs"


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def free_prefixes(root: Path) -> tuple[str, ...]:
    """Where writing is expected while a read-only job runs: the reviewers' output area, and
    the live records of the run in progress (its manifest and event streams, which the runner
    writes all the time). Nothing else. Finished receipts and other runs stay in the snapshot."""
    free = [".aris/traces/"]
    run_dir = os.environ.get("RKA_ARIS_RUN_DIR")
    if run_dir:
        try:
            rel = os.path.relpath(run_dir, root) + "/"
        except ValueError:
            rel = ""
        if rel and not rel.startswith(".."):
            free += [rel + "events/", rel + "manifest.json", rel + ".manifest.json."]
    return tuple(free)


def index_digest(root: Path) -> str:
    """What is staged, as git reads it (mode, blob and path of every entry). The index file itself
    is not compared: git rewrites it on a mere `git status`."""
    import hashlib
    if not (root / ".git").exists():
        return "no git"
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    out = subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-C", str(root),
                          "ls-files", "-s", "-z"], capture_output=True, timeout=300, env=env)
    if out.returncode != 0:
        raise OSError("git ls-files failed: " + out.stderr.decode(errors="replace")[:200])
    return hashlib.sha256(out.stdout).hexdigest()


def tree_state(root: Path) -> dict[str, str]:
    """A snapshot of every file under the project, taken directly.

    Files up to HASH_LIMIT are recorded by content. Larger ones (a project holds tens of
    gigabytes of raw data) by size, inode, modification time and change time; a process can
    set the modification time back after writing but not the change time. Left out: the
    free prefixes above, files being written in the jobs directory (see `changed_between`),
    and git's object store, logs and index file. What is staged enters as a digest; git's
    HEAD, refs, config and hooks enter as files. Raises OSError if the tree cannot be read.
    """
    import hashlib
    skipped = free_prefixes(root) + GIT_NOISE
    state: dict[str, str] = {"(git index)": index_digest(root)}
    for folder, dirs, files in os.walk(root, followlinks=False):
        rel_dir = os.path.relpath(folder, root)
        rel_dir = "" if rel_dir == "." else rel_dir + "/"
        dirs[:] = sorted(d for d in dirs if not (rel_dir + d + "/").startswith(skipped))
        for name in files + [d for d in dirs if os.path.islink(os.path.join(folder, d))]:
            rel = rel_dir + name
            if rel.startswith(skipped) or rel in GIT_NOISE_FILES:
                continue
            full = os.path.join(folder, name)
            if finder_metadata(full, name):
                continue
            try:
                info = os.lstat(full)
                if os.path.islink(full):
                    state[rel] = "link " + os.readlink(full)
                elif info.st_size <= HASH_LIMIT:
                    with open(full, "rb") as fh:
                        state[rel] = f"{info.st_mode:o} " + hashlib.sha256(fh.read()).hexdigest()
                else:
                    state[rel] = (f"{info.st_mode:o} size {info.st_size} ino {info.st_ino} "
                                  f"mtime {info.st_mtime_ns} ctime {info.st_ctime_ns}")
            except FileNotFoundError:
                continue                                   # a temporary file that went away mid-walk
    return state


def changed_between(before: dict[str, str], after: dict[str, str], jobs_rel: str) -> list[str]:
    """Paths that differ. In the jobs directory other jobs may be starting and finishing, so
    there only a file that existed before and is now different or gone counts, and only if it
    is a finished receipt (*.json); output files still being written are not compared."""
    changed = []
    for path in sorted(set(before) | set(after)):
        if before.get(path) == after.get(path):
            continue
        if path.startswith(jobs_rel):
            if not (path.endswith(".json") and path in before):
                continue
        changed.append(path)
    return changed


def run(root: Path, job_id: str, argv: list[str], timeout: float, expect_no_changes: bool = False) -> int:
    if not JOB_ID.match(job_id):
        sys.exit("rka-aris job run: --id takes letters, digits, '.', '_' and '-'")
    if not argv:
        sys.exit("rka-aris job run: give the command after `--`")
    d = jobs_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    receipt, marker = d / f"{job_id}.json", d / f"{job_id}.running"
    try:
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        sys.exit(f"rka-aris job run: a job named {job_id} is already registered in {d}; pick a new --id")
    if receipt.exists():
        os.close(fd); marker.unlink()
        sys.exit(f"rka-aris job run: {receipt} exists; a job id is used once")
    started = now()
    before = None
    if expect_no_changes:
        try:
            before = tree_state(root)
        except (OSError, subprocess.TimeoutExpired) as exc:
            os.close(fd); marker.unlink()
            sys.exit(f"rka-aris job run: cannot snapshot the project before the job ({exc}); not started")
    with open(d / f"{job_id}.out", "wb") as out, open(d / f"{job_id}.err", "wb") as err:
        try:
            child = subprocess.Popen(argv, stdout=out, stderr=err, stdin=subprocess.DEVNULL,
                                     cwd=root, start_new_session=True)
        except OSError as exc:
            os.close(fd); marker.unlink()
            write_json(receipt, {"id": job_id, "argv": argv, "started": started, "ended": now(), "exit_code": 127,
                                 "timed_out": False, "interrupted": False, "error": str(exc)})
            print(f"rka-aris job {job_id}: could not start: {exc}", file=sys.stderr)
            return 127
        os.write(fd, json.dumps({"id": job_id, "pid": os.getpid(), "child": child.pid, "started": started,
                                 "timeout_seconds": timeout, "argv": argv}).encode())
        os.close(fd)
        state = {"interrupted": False}

        def stop_group(*_):
            state["interrupted"] = True
            end_group(child)
        signal.signal(signal.SIGTERM, stop_group)
        signal.signal(signal.SIGINT, stop_group)
        timed_out = False
        try:
            code = child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            end_group(child)
            code = TIMED_OUT
    if state["interrupted"] and not timed_out:
        code = child.wait()
    record = {"id": job_id, "argv": argv, "started": started, "ended": now(), "exit_code": code,
              "timed_out": timed_out, "interrupted": state["interrupted"],
              "stdout": f"{job_id}.out", "stderr": f"{job_id}.err"}
    if expect_no_changes:
        try:
            after = tree_state(root)
            changed = changed_between(before, after, os.path.relpath(d, root) + "/")
            record["tree_check"] = "unchanged" if not changed else "changed"
        except (OSError, subprocess.TimeoutExpired) as exc:   # cannot prove it unchanged: treat as changed
            changed = [f"(snapshot after the job failed: {exc})"]
            record["tree_check"] = "check failed"
        record["changed_paths"] = changed[:200]
        if changed:
            print(f"rka-aris job {job_id}: the project changed while a read-only job ran: {', '.join(changed[:10])}", file=sys.stderr)
            if code == 0:
                code = record["exit_code"] = CHANGED
    write_json(receipt, record)
    marker.unlink(missing_ok=True)
    return code if code >= 0 else 128 - code


def end_group(child: subprocess.Popen) -> None:
    """TERM the job's process group, then KILL what is left after ten seconds."""
    for sig, grace in ((signal.SIGTERM, 10), (signal.SIGKILL, 5)):
        try:
            os.killpg(child.pid, sig)
        except ProcessLookupError:
            return
        try:
            child.wait(timeout=grace)
            return
        except subprocess.TimeoutExpired:
            continue


def state_of(d: Path, job_id: str) -> tuple[str, dict]:
    """('done' | 'running' | 'lost' | 'unknown', record)."""
    receipt, marker = d / f"{job_id}.json", d / f"{job_id}.running"
    if receipt.exists():
        return "done", json.loads(receipt.read_text(encoding="utf-8"))
    if marker.exists():
        try:
            rec = json.loads(marker.read_text(encoding="utf-8") or "{}")
        except ValueError:
            rec = {}
        if not rec:
            return "running", rec                      # registered a moment ago
        return ("running" if alive(rec.get("pid", -1)) else "lost"), rec
    return "unknown", {}


def wait(root: Path, job_id: str, timeout: float) -> int:
    d, deadline = jobs_dir(root), time.monotonic() + timeout
    while True:
        state, rec = state_of(d, job_id)
        if state == "done":
            print(json.dumps(rec, ensure_ascii=False))
            return rec["exit_code"] if rec["exit_code"] >= 0 else 128 - rec["exit_code"]
        if state == "unknown":
            print(f"rka-aris job wait: no job named {job_id} in {d}", file=sys.stderr)
            return 2
        if state == "lost":
            print(f"rka-aris job {job_id}: its wrapper is gone and left no receipt. Treat the job as failed; "
                  f"read {d}/{job_id}.out and .err, then run it again under a new --id.", file=sys.stderr)
            return LOST
        if time.monotonic() >= deadline:
            print(f"rka-aris job {job_id}: still running (deadline {rec.get('timeout_seconds')} s from "
                  f"{rec.get('started')}). Do other work or call `rka-aris job wait {job_id}` again.")
            return STILL_RUNNING
        time.sleep(2)


def listing(root: Path) -> list[dict]:
    d = jobs_dir(root)
    ids = sorted({p.stem for p in d.glob("*.json")} | {p.stem for p in d.glob("*.running")}) if d.is_dir() else []
    rows = []
    for job_id in ids:
        state, rec = state_of(d, job_id)
        rows.append({"id": job_id, "state": state, **{k: rec.get(k) for k in ("started", "ended", "exit_code", "timed_out")}})
    return rows
