"""Round runner: one headless agent session per step, exit conditions checked by machine.

  rka-aris round run ROUND [--new] [--from STEP]
  rka-aris round status [--json]

ROUND names the directory .aris/rounds/ROUND, which holds round.toml and one brief
per step. The runner starts each step with `claude -p --output-format stream-json`,
keeps the event stream and a manifest under .aris/runs/<run-id>/, and moves to the
next step only when the step's checks pass. It handles three interruptions itself:

  usage limit      wait until the reset time the stream reports, then resume the session
  agent died       resume the session once; a second death fails the step
  checks unmet     resume the session once with the unmet list; then stop the round

It never ends a process it did not start, and it reports a silent session without
acting on it. One round runs per project at a time (.aris/runs/LOCK). Calling
`round run` again continues an unfinished run of the same round.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .jobs import now, state_of, write_json

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
RUNS = ".aris/runs"
HEARTBEAT_SECONDS = float(os.environ.get("RKA_ARIS_HEARTBEAT_SECONDS", "20"))
STALE_SECONDS = float(os.environ.get("RKA_ARIS_STALE_SECONDS", "75"))   # no heartbeat this recent: the run is dead
QUIET_MINUTES = 20             # report a session with no event and no registered job this long
MAX_LIMIT_WAITS = 10
EXIT = {"done": 0, "failed": 1, "unmet": 3, "limit-stopped": 4, "locked": 5, "stopped": 6}
LIMIT_TEXT = re.compile(r"hit your [\w -]*limit|usage limit reached|rate limit", re.I)
RESETS_TEXT = re.compile(r"resets\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)\s*\(([\w/+-]+)\)", re.I)
VAR = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


class RoundError(Exception):
    pass


class Stopped(BaseException):
    """The runner was told to stop (SIGTERM, Ctrl-C). The run can be continued."""


# This process's own mark in the lock file. A pid does not identify a runner: two
# containers both run it as the same pid.
TOKEN = os.urandom(8).hex()
ACTIVE: list[subprocess.Popen] = []      # agent sessions this process started and has not seen end


# ---------------------------------------------------------------------------
# the round as written by the lead: round.toml, briefs, profile
# ---------------------------------------------------------------------------

def load_round(root: Path, name: str) -> dict:
    import tomllib
    directory = root / ".aris/rounds" / name
    path = directory / "round.toml"
    if not path.is_file():
        raise RoundError(f"{path} missing. Copy {TEMPLATES / 'rounds/empirical'} to {directory} and fill it in.")
    spec = tomllib.loads(path.read_text(encoding="utf-8"))
    steps = spec.get("step") or []
    if not steps:
        raise RoundError(f"{path}: no [[step]]")
    seen = set()
    for step in steps:
        sid = step.get("id")
        if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", sid) or sid in seen:
            raise RoundError(f"{path}: every step needs a unique id of letters, digits, '-' and '_' (got {sid!r})")
        seen.add(sid)
        if not (directory / step.get("brief", "")).is_file():
            raise RoundError(f"{path}: step {sid}: brief {step.get('brief')!r} not found in {directory}")
        for check in step.get("check") or []:
            if not check.get("name") or ("run" in check) == ("file" in check):
                raise RoundError(f"{path}: step {sid}: a check has a name and exactly one of run = [...] or file = \"...\"")
    values = {**(spec.get("vars") or {}), "round": name, "round_dir": directory.relative_to(root)}
    for step in steps:
        for check in step.get("check") or []:
            if "run" in check:
                check["run"] = [fill(str(a), values) for a in check["run"]]
            else:
                check["file"] = fill(check["file"], values)
    profile_path = TEMPLATES / "profiles" / f"{spec.get('profile', 'researcher')}.toml"
    if not profile_path.is_file():
        raise RoundError(f"profile {profile_path} missing")
    spec["_profile"] = tomllib.loads(profile_path.read_text(encoding="utf-8"))
    spec["_dir"] = directory
    spec["_name"] = name
    return spec


def fill(text: str, values: dict) -> str:
    def sub(match):
        key = match.group(1)
        if key not in values:
            raise RoundError(f"brief uses {{{{{key}}}}}, which round.toml [vars] does not define")
        return str(values[key])
    return VAR.sub(sub, text)


def describe_checks(step: dict) -> str:
    lines = []
    for check in step.get("check") or []:
        how = "`" + " ".join(shlex.quote(a) for a in check["run"]) + "` exits 0" if "run" in check \
            else f"`{check['file']}` exists and is not empty"
        lines.append(f"- {check['name']}: {how}")
    return "\n".join(lines) or "- (none declared)"


def build_brief(spec: dict, step: dict, run_dir: Path, root: Path) -> str:
    values = {**(spec.get("vars") or {}), "project_dir": root, "round": spec["_name"],
              "round_dir": spec["_dir"].relative_to(root), "run_dir": run_dir.relative_to(root),
              "step": step["id"], "exit_conditions": describe_checks(step)}
    common = (TEMPLATES / "briefs/common.md").read_text(encoding="utf-8")
    return fill(common + "\n\n" + (spec["_dir"] / step["brief"]).read_text(encoding="utf-8"), values)


# ---------------------------------------------------------------------------
# manifest and lock
# ---------------------------------------------------------------------------

def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def age_seconds(stamp: str | None) -> float:
    if not stamp:
        return float("inf")
    then = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).total_seconds()


class Run:
    """One run's directory and manifest. Every change is written at once."""

    def __init__(self, root: Path, run_dir: Path, manifest: dict):
        self.root, self.dir, self.m = root, run_dir, manifest
        self._lock = threading.Lock()

    @classmethod
    def create(cls, root: Path, spec: dict, run_id: str) -> "Run":
        run_dir = root / RUNS / run_id
        (run_dir / "events").mkdir(parents=True)
        (run_dir / "jobs").mkdir()
        manifest = {"run_id": run_id, "round": spec["_name"], "status": "running", "started": now(), "ended": None,
                    "host": socket.gethostname(), "pid": os.getpid(), "heartbeat": now(), "current_step": None,
                    "last_event": None, "attention": None, "limit": None,
                    "steps": [{"id": s["id"], "status": "pending", "attempts": [], "checks": [], "brief_sha256": None}
                              for s in spec["step"]]}
        run = cls(root, run_dir, manifest)
        run.save()
        return run

    @classmethod
    def latest(cls, root: Path, round_name: str | None = None) -> "Run | None":
        base = root / RUNS
        for run_dir in sorted((p for p in base.glob("*") if (p / "manifest.json").is_file()), reverse=True):
            manifest = read_json(run_dir / "manifest.json")
            if manifest and (round_name is None or manifest.get("round") == round_name):
                return cls(root, run_dir, manifest)
        return None

    def save(self, **changes) -> None:
        with self._lock:
            self.m.update(changes)
            self.m["heartbeat"] = now()
            write_json(self.dir / "manifest.json", self.m)

    def step(self, step_id: str) -> dict:
        return next(s for s in self.m["steps"] if s["id"] == step_id)

    def jobs_running(self) -> int:
        d = self.dir / "jobs"
        return sum(1 for p in d.glob("*.running") if state_of(d, p.stem)[0] == "running")


def new_run_id(root: Path, round_name: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id, n = f"{stamp}-{round_name}", 1
    while (root / RUNS / run_id).exists():
        n += 1
        run_id = f"{stamp}-{round_name}-{n}"
    return run_id


def acquire_lock(root: Path, run_id: str) -> None:
    """Take the project's one run slot for `run_id`, before anything is written for it."""
    (root / RUNS).mkdir(parents=True, exist_ok=True)
    path = root / RUNS / "LOCK"
    mine = json.dumps({"run_id": run_id, "token": TOKEN, "pid": os.getpid(), "host": socket.gethostname(), "taken": now()})
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, mine.encode()); os.close(fd)
            return
        except FileExistsError:
            holder = read_json(path) or {}
            if holder.get("token") == TOKEN:
                return
            other = read_json(root / RUNS / str(holder.get("run_id")) / "manifest.json") or {}
            if age_seconds(other.get("heartbeat")) < STALE_SECONDS and other.get("status") in ("running", "limit-wait"):
                raise RoundError(f"another run holds this project: {holder.get('run_id')} "
                                 f"(heartbeat {int(age_seconds(other.get('heartbeat')))} s ago). One round runs at a time.")
            # the holder is dead: say so in its manifest unless it is the run we are continuing
            if other and other.get("run_id") != run_id and other.get("status") in ("running", "limit-wait"):
                other.update(status="abandoned", ended=now())
                write_json(root / RUNS / other["run_id"] / "manifest.json", other)
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
    raise RoundError(f"could not take {path}")


def release_lock(root: Path, run: Run) -> None:
    path = root / RUNS / "LOCK"
    holder = read_json(path) or {}
    if holder.get("token") == TOKEN:
        path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# one agent session
# ---------------------------------------------------------------------------

def agent_argv(spec: dict, resume: str | None) -> list[str]:
    argv = shlex.split(os.environ.get("RKA_ARIS_AGENT", "claude")) + ["-p", "--output-format", "stream-json", "--verbose"]
    if spec.get("model"):
        argv += ["--model", spec["model"]]
    tools = spec["_profile"].get("allowed_tools") or []
    if tools:
        argv += ["--allowedTools", ",".join(tools)]
    if resume:
        argv += ["--resume", resume]
    return argv


def reset_from_text(text: str) -> float | None:
    """'resets 7pm (UTC)' -> the next time that hour comes, as epoch seconds."""
    match = None
    for match in RESETS_TEXT.finditer(text):
        pass
    if not match:
        return None
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo(match.group(4))
    except Exception:
        return None
    hour = int(match.group(1)) % 12 + (12 if match.group(3).lower() == "pm" else 0)
    here = datetime.now(zone)
    then = here.replace(hour=hour, minute=int(match.group(2) or 0), second=0, microsecond=0)
    if then <= here:
        then += timedelta(days=1)
    return then.timestamp()


def run_session(run: Run, spec: dict, step: dict, prompt: str, resume: str | None, reason: str) -> dict:
    """Start the agent, follow its stream to the end, and say how the session ended."""
    record = run.step(step["id"])
    attempt = {"n": len(record["attempts"]) + 1, "reason": reason, "started": now(), "ended": None, "session_id": resume,
               "tool_calls": 0, "outcome": None, "exit_code": None, "permission_denials": [], "result": None}
    record["attempts"].append(attempt)
    events = run.dir / "events" / f"{step['id']}.jsonl"
    stderr_path = run.dir / "events" / f"{step['id']}.{attempt['n']}.stderr"
    (run.dir / "events" / f"{step['id']}.{attempt['n']}.prompt.md").write_text(prompt, encoding="utf-8")
    env = {**os.environ, **{k: str(v) for k, v in (spec["_profile"].get("env") or {}).items()},
           "RKA_ARIS_RUN_DIR": str(run.dir)}
    argv = agent_argv(spec, resume)
    limit, limit_text, result = None, "", None
    with open(events, "ab") as sink, open(stderr_path, "wb") as err:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, cwd=run.root, env=env)
        attempt["pid"] = proc.pid
        run.save()
        try:
            proc.stdin.write(prompt.encode()); proc.stdin.close()
        except BrokenPipeError:
            pass
        ACTIVE.append(proc)
        for raw in proc.stdout:
            sink.write(raw); sink.flush()
            try:
                event = json.loads(raw)
            except ValueError:
                limit_text += raw.decode(errors="replace")[-400:]
                continue
            if not isinstance(event, dict):
                continue
            run.m["last_event"] = now()
            if isinstance(event.get("session_id"), str):
                attempt["session_id"] = event["session_id"]
            kind = event.get("type")
            if kind == "assistant":
                content = (event.get("message") or {}).get("content") or []
                attempt["tool_calls"] += sum(1 for block in content if isinstance(block, dict) and block.get("type") == "tool_use")
            elif kind == "rate_limit_event":
                limit = event.get("rate_limit_info") or {}
            elif kind == "result":
                result = event
        attempt["exit_code"] = proc.wait()
        ACTIVE.remove(proc)
    attempt["ended"] = now()
    stderr_text = stderr_path.read_text(errors="replace")[-2000:]
    if result is not None:
        attempt["result"] = {k: result.get(k) for k in ("subtype", "is_error", "terminal_reason", "num_turns", "total_cost_usd", "duration_ms")}
        attempt["permission_denials"] = [d.get("tool_name") for d in result.get("permission_denials") or [] if isinstance(d, dict)]
        attempt["final_text"] = str(result.get("result") or "")[-1500:]
    text = " ".join([limit_text, stderr_text, str((result or {}).get("result") or "")])
    hit_limit = (limit or {}).get("status") == "rejected" or bool(LIMIT_TEXT.search(text))
    if result is not None and not result.get("is_error") and attempt["exit_code"] == 0:
        attempt["outcome"] = "ok"
    elif hit_limit:
        attempt["outcome"] = "limit"
        resets = (limit or {}).get("resetsAt")
        if not (isinstance(resets, (int, float)) and resets > time.time()):
            resets = reset_from_text(text)
        attempt["limit"] = {"type": (limit or {}).get("rateLimitType"), "resets_at": resets}
    else:
        attempt["outcome"] = "died"
    run.save()
    return attempt


def run_checks(root: Path, step: dict, run: Run) -> list[dict]:
    results = []
    env = {**os.environ, "RKA_ARIS_RUN_DIR": str(run.dir)}
    for check in step.get("check") or []:
        if "file" in check:
            path = root / check["file"]
            ok = path.is_file() and path.stat().st_size > 0
            detail = "" if ok else f"{check['file']} is missing or empty"
        else:
            try:
                done = subprocess.run(check["run"], cwd=root, env=env, capture_output=True, text=True,
                                      timeout=check.get("timeout", 900))
                ok, detail = done.returncode == 0, (done.stdout + done.stderr).strip()[-1200:]
            except (OSError, subprocess.TimeoutExpired) as exc:
                ok, detail = False, f"could not run: {exc}"
        results.append({"name": check["name"], "ok": ok, "detail": "" if ok else detail, "checked": now()})
    return results


# ---------------------------------------------------------------------------
# the round
# ---------------------------------------------------------------------------

class Heartbeat(threading.Thread):
    """Keeps the manifest fresh and notes a session that has gone quiet. It only observes."""

    def __init__(self, run: Run):
        super().__init__(daemon=True)
        self.run_, self.stop = run, threading.Event()

    def run(self):
        while not self.stop.wait(HEARTBEAT_SECONDS):
            run = self.run_
            attention = None
            if run.m["status"] == "running" and run.m.get("current_step"):
                quiet = age_seconds(run.m.get("last_event")) / 60
                jobs = run.jobs_running()
                if quiet >= QUIET_MINUTES and not jobs:
                    attention = f"no event for {int(quiet)} min and no registered job running"
            run.save(attention=attention, jobs_running=run.jobs_running())


def template(name: str, **values) -> str:
    return fill((TEMPLATES / "briefs" / name).read_text(encoding="utf-8"), values)


def unmet_listing(unmet: list[dict]) -> str:
    return "\n".join(f"- {c['name']}: {c['detail'] or 'not met'}" for c in unmet)


def run_step(run: Run, spec: dict, step: dict, root: Path) -> str:
    """Run one step to 'done', 'unmet', 'failed' or 'limit-stopped'."""
    record = run.step(step["id"])
    brief = build_brief(spec, step, run.dir, root)
    record["brief_sha256"] = hashlib.sha256(brief.encode()).hexdigest()
    record["status"] = "running"
    run.save(current_step=step["id"], last_event=now(), status="running")
    session = next((a["session_id"] for a in reversed(record["attempts"]) if a.get("session_id")), None)
    deaths = limit_waits = unmet_passes = 0           # counted within this invocation of the runner
    prompt, reason = brief, "first"
    if record["attempts"] and session:
        # A continued run. If the last session ended normally, the lead may have fixed what was
        # unmet: check before spending a session.
        if record["attempts"][-1]["outcome"] == "ok":
            record["checks"] = run_checks(root, step, run)
            unmet = [c for c in record["checks"] if not c["ok"]]
            if not unmet:
                record["status"] = "done"
                run.save()
                return "done"
            prompt, reason, unmet_passes = template("unmet.md", unmet=unmet_listing(unmet)), "unmet", 1
        else:
            prompt, reason = template("resume.md", why="the run was stopped and has now been started again"), "restart"
    while True:
        attempt = run_session(run, spec, step, prompt, session if reason != "first" else None, reason)
        session = attempt.get("session_id") or session
        if attempt["outcome"] == "limit":
            limit_waits += 1
            resets = (attempt.get("limit") or {}).get("resets_at")
            if not resets or limit_waits > MAX_LIMIT_WAITS:
                record["status"] = "limit-stopped"
                run.save(limit=attempt.get("limit"))
                return "limit-stopped"
            wake = resets + float(os.environ.get("RKA_ARIS_LIMIT_MARGIN", "90"))
            run.save(status="limit-wait", limit={**attempt["limit"], "resume_at": datetime.fromtimestamp(wake, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
            while time.time() < wake:
                time.sleep(min(30, max(0.2, wake - time.time())))
            run.save(status="running", limit=None, last_event=now())
            if session:
                prompt, reason = template("resume.md", why="the session stopped at a usage limit, which has now reset"), "limit"
            else:
                prompt, reason = brief, "first"
            continue
        if attempt["outcome"] == "died":
            deaths += 1
            if deaths > 1:
                record["status"] = "failed"
                run.save()
                return "failed"
            if session:
                prompt, reason = template("resume.md", why="the session ended without a final report"), "died"
            else:
                prompt, reason = brief, "first"
            continue
        record["checks"] = run_checks(root, step, run)
        run.save()
        unmet = [c for c in record["checks"] if not c["ok"]]
        if not unmet:
            record["status"] = "done"
            run.save()
            return "done"
        if unmet_passes >= 1:
            record["status"] = "unmet"
            run.save()
            return "unmet"
        unmet_passes += 1
        prompt, reason = template("unmet.md", unmet=unmet_listing(unmet)), "unmet"


WORKBENCH_MARKS = (Path("/etc/claude-code/managed-settings.json"), Path("/usr/local/bin/rka-aris-hook"))


def require_workbench() -> None:
    """The profile allows unrestricted Bash. That is acceptable only inside the workbench
    container: mounted project folders, allowlisted research credentials, the managed hook.
    On a host the same session would hold the user's whole environment."""
    if all(p.exists() for p in WORKBENCH_MARKS) or os.environ.get("RKA_ARIS_OUTSIDE_WORKBENCH") == "tests-only":
        return
    raise RoundError("rounds run only inside the workbench container (its managed hook and settings are not here). "
                     "Start one with `bin/workbench round start <project> <round>`.")


def run_round(root: Path, name: str, new: bool = False) -> int:
    import signal
    require_workbench()
    spec = load_round(root, name)
    previous = None if new else Run.latest(root, name)
    if previous and previous.m["status"] != "done" and [s["id"] for s in previous.m["steps"]] == [s["id"] for s in spec["step"]]:
        acquire_lock(root, previous.m["run_id"])
        run = previous
        print(f"rka-aris round: continuing run {run.m['run_id']} (was {run.m['status']})", flush=True)
    else:
        run_id = new_run_id(root, name)
        acquire_lock(root, run_id)
        run = Run.create(root, spec, run_id)
        print(f"rka-aris round: run {run.m['run_id']}", flush=True)

    def stop(*_):
        raise Stopped()
    signal.signal(signal.SIGTERM, stop)
    run.save(status="running", pid=os.getpid(), host=socket.gethostname(), ended=None, attention=None)
    beat = Heartbeat(run)
    beat.start()
    status = "failed"
    try:
        status = "done"
        for step in spec["step"]:
            if run.step(step["id"])["status"] == "done":
                continue
            outcome = run_step(run, spec, step, root)
            print(f"rka-aris round: step {step['id']}: {outcome}", flush=True)
            if outcome != "done":
                status = outcome
                break
    except (Stopped, KeyboardInterrupt):
        status = "stopped"
    except BaseException:
        status = "failed"
        raise
    finally:
        for proc in ACTIVE:                      # only sessions this runner started
            proc.terminate()
        beat.stop.set()
        beat.join(timeout=5)
        run.save(status=status, ended=now(), current_step=None if status == "done" else run.m.get("current_step"))
        release_lock(root, run)
    return EXIT[status]


def status_line(root: Path) -> tuple[dict, str]:
    run = Run.latest(root)
    if run is None:
        return {}, "no run recorded under .aris/runs"
    m = run.m
    beat = age_seconds(m.get("heartbeat"))
    live = m["status"] in ("running", "limit-wait")
    state = m["status"]
    if live and beat > STALE_SECONDS:
        state = f"{m['status']} but the runner is not alive (last heartbeat {int(beat // 60)} min ago); run `rka-aris round run {m['round']}` to continue"
    done = sum(1 for s in m["steps"] if s["status"] == "done")
    lines = [f"run {m['run_id']}: {state}; steps {done}/{len(m['steps'])} done"]
    for s in m["steps"]:
        last = s["attempts"][-1] if s["attempts"] else {}
        extra = ""
        if s["attempts"]:
            extra = f"  sessions {len(s['attempts'])}, tool calls {sum(a['tool_calls'] for a in s['attempts'])}, last outcome {last.get('outcome') or 'running'}"
        lines.append(f"  {s['id']:<14} {s['status']}{extra}")
        for c in s["checks"]:
            if not c["ok"]:
                lines.append(f"      unmet: {c['name']}: {(c['detail'] or '').splitlines()[-1] if c['detail'] else ''}")
        if last.get("permission_denials"):
            lines.append(f"      tools denied: {', '.join(sorted(set(map(str, last['permission_denials']))))}")
    if live and m.get("current_step"):
        lines.append(f"  last event {int(age_seconds(m.get('last_event')) // 60)} min ago; registered jobs running: {m.get('jobs_running', 0)}")
    if m.get("limit"):
        lines.append(f"  usage limit ({m['limit'].get('type')}); resumes at {m['limit'].get('resume_at') or 'unknown: start it again after the reset'}")
    if m.get("attention"):
        lines.append(f"  attention: {m['attention']}")
    return m, "\n".join(lines)
