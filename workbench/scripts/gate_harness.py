"""A gate for the duration of an end-to-end run, in front of a throwaway RKA.

The e2e scripts start one gate process (workbench/gate/gate.py) on two free local
ports with fresh passwords, state and audit log in a temporary directory. Agent
actions go to its agent listener exactly as from the workbench; what the PI does
in the web UI goes to its PI listener as user `pi`.
"""
from __future__ import annotations

import atexit
import base64
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BRIDGE = Path(__file__).resolve().parent.parent
GATE = BRIDGE / "gate" / "gate.py"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class LocalGate:
    def __init__(self, upstream: str):
        self.dir = Path(tempfile.mkdtemp(prefix="gate-e2e-"))
        self.passwords = {"pi": secrets.token_hex(16), "lead": secrets.token_hex(16)}
        self.agent_port, self.pi_port = free_port(), free_port()
        env = {**os.environ, "GATE_UPSTREAM": upstream, "GATE_AGENT_PORT": str(self.agent_port),
               "GATE_PI_PORT": str(self.pi_port), "GATE_BIND": "127.0.0.1", "GATE_STATE": str(self.dir / "state.sqlite3"),
               "GATE_AUDIT_LOG": str(self.dir / "audit.jsonl"), "GATE_SECRETS": str(self.dir / "none"),
               "GATE_PI_PASSWORD": self.passwords["pi"], "GATE_LEAD_PASSWORD": self.passwords["lead"]}
        self.log = open(self.dir / "gate.log", "w")
        self.proc = subprocess.Popen([sys.executable, str(GATE)], env=env, stdout=self.log, stderr=self.log)
        atexit.register(self.stop)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.agent_port), 1).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            sys.exit(f"the gate did not start; see {self.dir / 'gate.log'}")
        self.agent_url = f"http://127.0.0.1:{self.agent_port}"
        self.pi_url = f"http://127.0.0.1:{self.pi_port}"

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(10)

    def auth(self, user: str = "pi") -> str:
        return "Basic " + base64.b64encode(f"{user}:{self.passwords[user]}".encode()).decode()


class HttpError(Exception):
    def __init__(self, status: int, body):
        super().__init__(f"HTTP {status}: {body}")
        self.status, self.body = status, body


def call(url: str, method: str, path: str, body=None, project: str | None = None, auth: str | None = None):
    req = urllib.request.Request(url + path, method=method, data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if project:
        req.add_header("X-RKA-Project", project)
    if auth:
        req.add_header("Authorization", auth)
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = raw.decode(errors="replace")
        raise HttpError(exc.code, parsed) from None


class Env:
    """One throwaway project behind a local gate; `api` is the agent, `pi` is the PI."""

    def __init__(self, upstream: str):
        self.gate = LocalGate(upstream.rstrip("/"))
        self.base = self.gate.agent_url
        self.project = self.api("POST", "/api/projects", {"name": f"gate e2e {os.getpid()}"}, scoped=False)["id"]
        self.work = Path(tempfile.mkdtemp(prefix="gate-e2e-work-"))
        (self.work / ".aris").mkdir()
        (self.work / ".aris" / "rka.json").write_text(json.dumps({"api_url": self.base, "project_id": self.project}))
        self.env = {**os.environ, "PYTHONPATH": str(BRIDGE), "RKA_API_URL": self.base,
                    "RKA_FULLTEXT_CACHE": str(self.work / "cache")}

    def api(self, method, path, body=None, scoped=True):
        return call(self.base, method, path, body, self.project if scoped else None)

    def refused(self, method, path, body=None) -> dict:
        """The agent's write must be refused; returns the gate's answer."""
        try:
            got = self.api(method, path, body)
        except HttpError as exc:
            assert isinstance(exc.body, dict) and exc.body.get("error") == "refused_by_gate", exc
            return {**exc.body, "status": exc.status}
        raise AssertionError(f"{method} {path} was not refused: {got}")

    def pi(self, method, path, body=None, user="pi"):
        """What the PI does in the RKA web UI (through the PI listener)."""
        return call(self.gate.pi_url, method, path, body, self.project, self.gate.auth(user))

    def cli(self, *args, check=True):
        p = subprocess.run([sys.executable, "-m", "rka_aris_bridge", *args], cwd=self.work, env=self.env,
                           capture_output=True, text=True)
        if check and p.returncode:
            sys.exit(f"FAILED rka-aris {args}:\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def audit_lines(self) -> list[dict]:
        return [json.loads(x) for x in (self.gate.dir / "audit.jsonl").read_text().splitlines()]
