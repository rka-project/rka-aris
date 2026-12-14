#!/usr/bin/env python3
"""RKA gate: the only way from the workbench to RKA Core. Standard library only.

Two listeners in front of one RKA:

  agent  :9712  what the workbench's RKA_API_URL points at. Reads pass. A write
                passes only if its route is on the allowlist in routes.json, and
                never in the PI's name. Everything else is refused with a JSON
                body that names the rule and says what to do instead.
  pi     :9741  HTTP Basic auth, published on the host's 127.0.0.1 only.
                `pi` passes through. `lead` passes through except that it cannot
                write in the PI's name and cannot use the forbidden routes (several
                record PI acts without naming anyone); it may record the PI's own
                words with POST /gate/pi/transcribe.

Every write on either listener is one JSON line in the audit log.

Environment: GATE_UPSTREAM (default http://rka:9712), GATE_MODE (enforce |
observe), GATE_AUDIT_LOG, GATE_SECRETS (a file of GATE_PI_PASSWORD= and
GATE_LEAD_PASSWORD= lines; the same names in the environment also work).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

READS = {"GET", "HEAD", "OPTIONS"}
WRITES = {"POST", "PUT", "PATCH", "DELETE"}
HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
              "trailers", "transfer-encoding", "upgrade", "proxy-connection"}
MAX_BODY = 64 << 20          # larger than any JSON write an agent makes; refused above this
CHUNK = 64 << 10
UPSTREAM_TIMEOUT = 300       # RKA's workspace scan takes up to 120 s
ROUTES_FILE = Path(__file__).with_name("routes.json")
TRANSCRIBE = "/gate/pi/transcribe"

QUEUE_HINT = ("If it needs the PI's judgment, queue it and carry on: rka-aris queue add --question ... "
              "--option 'A::..::..' --option 'B::..::..' --recommend A --why ...")


class Refusal(Exception):
    def __init__(self, status: int, rule: str, message: str, instead: str = ""):
        super().__init__(message)
        self.status, self.rule, self.message, self.instead = status, rule, message, instead
        self.template = None     # the route it matched, for the audit line

    def body(self) -> dict:
        out = {"error": "refused_by_gate", "rule": self.rule, "message": self.message}
        if self.instead:
            out["instead"] = self.instead
        return out


# -- rules ------------------------------------------------------------------------------

def is_actor_field(key) -> bool:
    k = str(key).strip().lower()
    return k in ("source", "actor") or k.endswith("_by") or k.endswith("_actor")


def _says_pi(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() == "pi"
    if isinstance(value, _Pairs):
        return any(_says_pi(v) for _, v in value)
    if isinstance(value, list):
        return any(_says_pi(v) for v in value)
    return False


def pi_field(node, where: str = "") -> str | None:
    """The first actor field, at any depth, whose value is the PI. `node` comes from
    parse_json, so a dict is a list of (key, value) pairs and duplicate keys are all seen."""
    if isinstance(node, _Pairs):
        for k, v in node:
            here = f"{where}.{k}" if where else str(k)
            if is_actor_field(k) and _says_pi(v):
                return here
            hit = pi_field(v, here)
            if hit:
                return hit
    elif isinstance(node, list):
        for i, v in enumerate(node):
            hit = pi_field(v, f"{where}[{i}]")
            if hit:
                return hit
    return None


class _Pairs(list):
    """A JSON object as its (key, value) pairs, so `{"source": "pi", "source": "x"}` cannot hide one."""


def parse_json(body: bytes):
    """Parse a write body the way RKA will (json.loads on the raw bytes). Empty is fine."""
    if not body:
        return None
    try:
        return json.loads(body, object_pairs_hook=_Pairs)
    except (ValueError, UnicodeDecodeError):
        raise Refusal(400, "not-json", "The body of a write must be JSON; the gate cannot inspect anything else.",
                      "Send the same request with a JSON body.") from None


def identity_check(query: str, doc) -> None:
    for k, v in urllib.parse.parse_qsl(query, keep_blank_values=True):
        if is_actor_field(k) and _says_pi(v):
            raise Refusal(403, "identity", f"Query parameter {k}=pi writes in the PI's name. Nothing from the "
                          "workbench is written as the PI.", "Record it as executor or brain. " + QUEUE_HINT)
    field = pi_field(doc)
    if field:
        raise Refusal(403, "identity", f"{field}=\"pi\" writes in the PI's name. Nothing from the workbench is "
                      "written as the PI; the PI's words enter RKA only through the PI.",
                      "Record it as executor or brain. " + QUEUE_HINT)


class Route:
    def __init__(self, method: str, path: str, rule: str, reason: str = "", require=(), **_):
        if method not in WRITES:
            raise ValueError(f"{method} {path}: only write methods belong in the route table")
        if rule not in ("pending-gate", "forbidden"):
            raise ValueError(f"{method} {path}: unknown rule {rule!r}")
        if rule == "forbidden" and not reason:
            raise ValueError(f"{method} {path}: a forbidden route needs a reason")
        self.method, self.path, self.rule, self.reason, self.require = method, path, rule, reason, tuple(require)
        parts = path.strip("/").split("/")
        self.literal = sum(1 for p in parts if not p.startswith("{"))
        self.regex = re.compile("^/" + "/".join("[^/]+" if p.startswith("{") else re.escape(p) for p in parts) + "$")


def load_routes(path: Path) -> list[Route]:
    data = json.loads(Path(path).read_text())
    routes = [Route(**r) for r in data["routes"]]
    seen = set()
    for r in routes:
        if (r.method, r.path) in seen:
            raise ValueError(f"{r.method} {r.path} listed twice")
        seen.add((r.method, r.path))
    # Literal segments before placeholders, as RKA's router resolves /clusters/merge before /clusters/{id}.
    return sorted(routes, key=lambda r: -r.literal)


def match(routes: list[Route], method: str, path: str) -> Route | None:
    for r in routes:
        if r.method == method and r.regex.match(path):
            return r
    return None


def check_path(target: str) -> tuple[str, str]:
    """Split a request target into (path, query); refuse forms the gate and RKA might read differently."""
    if not target.startswith("/"):
        raise Refusal(400, "path", "Send a path (/api/...), not an absolute URL.")
    path, _, query = target.partition("?")
    if "%" in path or "\\" in path or "//" in path or any(s in (".", "..") for s in path.split("/")):
        raise Refusal(403, "path", "Percent-encoded, doubled or dot path segments are refused on writes.",
                      "Send the route exactly as RKA documents it.")
    return path, query


def write_decision(routes: list[Route] | None, method: str, target: str, body: bytes,
                   lead: bool = False) -> tuple[str, str]:
    """(rule, path template) for an allowed write, or raise Refusal. Agents get every rule;
    `lead` may also use routes that are not listed, but not forbidden ones and never as the PI."""
    if method not in WRITES:
        raise Refusal(405, "method", f"{method} is not a method the gate forwards.")
    path, query = check_path(target)
    if routes is None:
        raise Refusal(503, "route-table", "The gate's route table did not load, so no write can pass.",
                      "Tell the PI; nothing in the workbench can fix this.")
    route = match(routes, method, path)
    if route is None and lead:
        identity_check(query, parse_json(body))
        return "lead", path
    if route is None:
        raise Refusal(403, "default-deny", f"{method} {path} is not on the gate's list of writes agents make.",
                      "Use the rka MCP tools or rka-aris; if they need this route, the PI adds it to "
                      "workbench/gate/routes.json.")
    try:
        if route.rule == "forbidden":
            raise Refusal(403, "forbidden", f"{method} {route.path}: {route.reason}", QUEUE_HINT)
        doc = parse_json(body)
        identity_check(query, doc)
        given = {k for k, _ in urllib.parse.parse_qsl(query)} | ({k for k, _ in doc} if isinstance(doc, _Pairs) else set())
        for field in route.require:
            if field not in given:
                raise Refusal(403, "identity", f"{method} {route.path} without {field} is recorded as the PI by RKA.",
                              f"Set {field} explicitly (executor or brain).")
    except Refusal as r:
        r.template = route.path
        raise
    return ("lead" if lead else route.rule), route.path


# -- server -------------------------------------------------------------------------------

def read_secrets(path: str | None) -> dict[str, str]:
    values = {k: os.environ.get(k, "") for k in ("GATE_PI_PASSWORD", "GATE_LEAD_PASSWORD")}
    if path and Path(path).is_file():
        for line in Path(path).read_text().splitlines():
            k, sep, v = line.strip().partition("=")
            if sep and k in values:
                values[k] = v.strip()
    return {user: values[k] for user, k in (("pi", "GATE_PI_PASSWORD"), ("lead", "GATE_LEAD_PASSWORD"))
            if len(values[k]) >= 16}


class Gate:
    def __init__(self, upstream: str, routes_file: Path, audit_log: Path, mode: str = "enforce",
                 users: dict[str, str] | None = None):
        if mode not in ("enforce", "observe"):
            raise ValueError(f"GATE_MODE must be enforce or observe, not {mode!r}")
        u = urllib.parse.urlsplit(upstream)
        self.upstream = (u.hostname, u.port or 80)
        self.mode = mode
        self.users = users or {}
        try:
            self.routes = load_routes(routes_file)
        except Exception as exc:  # fail closed: run, but refuse every write
            print(f"gate: route table {routes_file} did not load ({exc}); refusing all writes", file=sys.stderr)
            self.routes = None
        self.audit_log = Path(audit_log)
        self.audit_log.parent.mkdir(parents=True, exist_ok=True)
        with open(self.audit_log, "a"):
            pass
        self._lock = threading.Lock()

    def audit(self, **fields) -> None:
        line = json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **fields}, sort_keys=True)
        with self._lock, open(self.audit_log, "a") as fh:
            fh.write(line + "\n")

    def user(self, header: str | None) -> str | None:
        if not header or not header.startswith("Basic "):
            return None
        try:
            name, _, password = base64.b64decode(header[6:], validate=True).decode().partition(":")
        except (ValueError, UnicodeDecodeError):
            return None
        found = None
        for user, secret in self.users.items():   # compare against every user; no early exit
            ok = hmac.compare_digest(name.encode(), user.encode()) & hmac.compare_digest(password.encode(),
                                                                                       secret.encode())
            if ok:
                found = user
        return found


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"      # one request per connection: no pipelining to desynchronise
    server_version = "rka-gate"
    sys_version = ""
    listener = ""
    gate: Gate

    def log_message(self, fmt, *args):   # method and path only; never headers
        sys.stderr.write(f"gate {self.listener} {self.command} {self.path.partition('?')[0]}\n")

    def safe(self):
        try:
            self.handle_any()
        except Exception as exc:    # a bug in the gate refuses; it never forwards by accident
            print(f"gate: {exc.__class__.__name__} on {self.command}", file=sys.stderr)
            try:
                self.send_json(500, Refusal(500, "gate-error", "The gate failed on this request; nothing was "
                                            "forwarded.").body())
            except OSError:
                pass

    do_GET = do_HEAD = do_OPTIONS = do_POST = do_PUT = do_PATCH = do_DELETE = safe

    # -- helpers --
    def read_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding"):
            raise Refusal(411, "body", "Chunked request bodies are refused; send Content-Length.")
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) > 1:
            raise Refusal(400, "body", "More than one Content-Length header.")
        if not lengths:
            return b""
        try:
            n = int(lengths[0])
        except ValueError:
            raise Refusal(400, "body", "Content-Length is not a number.") from None
        if n < 0 or n > MAX_BODY:
            raise Refusal(413, "body", f"Request bodies above {MAX_BODY} bytes are refused.")
        data = self.rfile.read(n)
        if len(data) != n:
            raise Refusal(400, "body", "The body ended before Content-Length.")
        return data

    def send_json(self, status: int, obj: dict, extra: dict | None = None) -> None:
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def forward(self, body: bytes, actor: str | None, target: str | None = None,
                extra_headers: dict | None = None, audit: dict | None = None) -> None:
        """Send the request upstream and stream the answer back. A write's audit line is
        written once RKA has answered, before the answer reaches the caller."""
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() not in HOP_BY_HOP | {"host", "content-length", "authorization", "x-rka-actor"}}
        headers.update(extra_headers or {})
        if actor:
            headers["X-RKA-Actor"] = actor
        if body or self.command in WRITES:
            headers["Content-Length"] = str(len(body))
        conn = http.client.HTTPConnection(*self.gate.upstream, timeout=UPSTREAM_TIMEOUT)
        try:
            try:
                conn.request(self.command, target or self.path, body=body or None, headers=headers)
                resp = conn.getresponse()
            except OSError as exc:
                raise Refusal(502, "upstream", f"RKA is not reachable through the gate ({exc.__class__.__name__}); "
                              "nothing was forwarded.") from None
            if audit is not None:
                self.gate.audit(status=resp.status, **audit)
            self.send_response_only(resp.status, resp.reason)
            for k, v in resp.getheaders():
                if k.lower() not in HOP_BY_HOP:
                    self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                while True:
                    chunk = resp.read1(CHUNK)   # whatever has arrived; never the whole body
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
        finally:
            conn.close()

    def refuse(self, r: Refusal, **audit) -> None:
        if audit:
            self.gate.audit(decision="deny", rule=r.rule, status=r.status, **audit)
        extra = {"WWW-Authenticate": 'Basic realm="RKA", charset="UTF-8"'} if r.status == 401 else None
        self.send_json(r.status, r.body(), extra)


class AgentHandler(Handler):
    listener = "agent"

    def handle_any(self):
        method = self.command
        if method in READS:
            try:
                self.forward(self.read_body(), "executor")
            except Refusal as r:
                self.refuse(r)
            return
        base = {"listener": "agent", "method": method, "path": self.path.partition("?")[0]}
        try:
            body = self.read_body()
        except Refusal as r:
            return self.refuse(r, **base, body_sha256=None)
        base["body_sha256"] = hashlib.sha256(body).hexdigest()
        try:
            rule, base["path"] = write_decision(self.gate.routes, method, self.path, body)
            decision = "allow"
        except Refusal as r:
            base["path"] = r.template or base["path"]
            if self.gate.mode != "observe":
                return self.refuse(r, **base)
            rule, decision = r.rule, "deny"
        if self.gate.mode == "observe":       # step 0: forward everything, record what enforce would do
            base["would"], decision = decision, "observe"
        try:
            self.forward(body, "executor", audit=dict(base, decision=decision, rule=rule))
        except Refusal as r:
            self.refuse(r, **base)


class PIHandler(Handler):
    listener = "pi"

    def handle_any(self):
        method = self.command
        user = self.gate.user(self.headers.get("Authorization"))
        write = method in WRITES
        base = {"listener": "pi", "method": method, "path": self.path.partition("?")[0], "identity": user}
        try:
            body = self.read_body()
        except Refusal as r:
            return self.refuse(r, **base, body_sha256=None) if write else self.refuse(r)
        if write:
            base["body_sha256"] = hashlib.sha256(body).hexdigest()
        if not self.gate.users:
            r = Refusal(503, "credentials", "The gate has no PI credentials configured; run bin/workbench gate-secrets "
                        "on the host and restart the gate.")
            return self.refuse(r, **base) if write else self.refuse(r)
        if user is None:
            r = Refusal(401, "auth", "Sign in as pi (or lead).")
            return self.refuse(r, **base) if write else self.refuse(r)
        if base["path"] == TRANSCRIBE:
            return self.transcribe(body, base)
        if not write:
            try:
                self.forward(body, "executor" if user == "lead" else None)
            except Refusal as r:
                self.refuse(r)
            return
        rule = "pass"
        try:
            if user == "lead":
                rule, base["path"] = write_decision(self.gate.routes, method, self.path, body, lead=True)
            self.forward(body, "executor" if user == "lead" else None, audit=dict(base, decision="allow", rule=rule))
        except Refusal as r:
            base["path"] = r.template or base["path"]
            self.refuse(r, **base)

    def transcribe(self, body: bytes, base: dict) -> None:
        """The PI's own words, as said, recorded as a PI note by whoever is signed in."""
        try:
            if self.command != "POST":
                raise Refusal(405, "transcribe", "POST the PI's words as {\"content\": \"...\"}.")
            project = self.headers.get("X-RKA-Project", "").strip()
            if not project:
                raise Refusal(400, "transcribe", "Name the project in the X-RKA-Project header.")
            doc = parse_json(body)
            fields = dict(doc) if isinstance(doc, _Pairs) else {}
            if not isinstance(doc, _Pairs) or set(fields) - {"content", "type"} or \
                    not isinstance(fields.get("content"), str) or not fields["content"].strip() or \
                    fields.get("type", "note") not in ("note", "directive"):
                raise Refusal(400, "transcribe", "Send exactly {\"content\": \"<the PI's words>\"} and optionally "
                              "\"type\": \"note\" or \"directive\".")
            note = {"content": fields["content"], "verbatim_input": fields["content"], "source": "pi",
                    "capture_mode": "raw_capture", "type": fields.get("type", "note"),
                    "tags": [f"transcribed-by:{base['identity']}"]}
            data = json.dumps(note).encode()
            self.forward(data, None, "/api/notes", {"Content-Type": "application/json"},
                         audit=dict(base, decision="allow", rule="transcribe", transcribed_by=base["identity"]))
        except Refusal as r:
            self.refuse(r, **base)


def serve(gate: Gate, handler: type, host: str, port: int) -> ThreadingHTTPServer:
    cls = type(handler.__name__, (handler,), {"gate": gate})
    server = ThreadingHTTPServer((host, port), cls)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> None:
    users = read_secrets(os.environ.get("GATE_SECRETS", "/run/secrets/gate_secrets"))
    gate = Gate(os.environ.get("GATE_UPSTREAM", "http://rka:9712"), ROUTES_FILE,
                Path(os.environ.get("GATE_AUDIT_LOG", "/var/log/gate/audit.jsonl")),
                os.environ.get("GATE_MODE", "enforce"), users)
    serve(gate, AgentHandler, "0.0.0.0", 9712)
    serve(gate, PIHandler, "0.0.0.0", 9741)
    print(f"gate: mode {gate.mode}, upstream {gate.upstream[0]}:{gate.upstream[1]}, "
          f"{len(gate.routes or [])} routes, PI users: {', '.join(sorted(users)) or 'none'}", file=sys.stderr)
    threading.Event().wait()


if __name__ == "__main__":
    main()
