#!/usr/bin/env python3
"""RKA gate: the only way from the workbench to RKA Core. Standard library only
(the full-text extraction in fulltext.py runs pdftotext, or pypdf).

Two listeners in front of one RKA:

  agent  :9712  what the workbench's RKA_API_URL points at. Reads pass. A write
                passes only if its route is on the allowlist in routes.json, never
                in the PI's name, and only if the route's rule (rules.py) passes.
                Everything else is refused with a JSON body that names the rule and
                says what to do instead. /gate/... are the gate's own endpoints.
  pi     :9741  HTTP Basic auth, published on the host's 127.0.0.1 only, from a
                container that is not on the agents' network. `pi` passes through,
                and the PI's answers to [PIQ] and full-text checkpoints update the
                gate's store. `lead` passes through except that it cannot write in
                the PI's name, use the forbidden routes or answer for the PI; it may
                record the PI's own words with POST /gate/pi/transcribe.

Every write on either listener is one JSON line in the audit log.

Environment: GATE_UPSTREAM (default http://rka:9712), GATE_MODE (enforce |
observe), GATE_AUDIT_LOG, GATE_STATE (the store), GATE_LISTENERS (agent,pi),
GATE_AGENT_PORT, GATE_PI_PORT, GATE_BIND, GATE_SECRETS (a file of
GATE_PI_PASSWORD= and GATE_LEAD_PASSWORD= lines; the same names in the
environment also work).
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rules  # noqa: E402
from rules import Ctx, Pairs, Refusal, parse_json  # noqa: E402
from store import Store  # noqa: E402

READS = {"GET", "HEAD", "OPTIONS"}
WRITES = {"POST", "PUT", "PATCH", "DELETE"}
HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
              "trailers", "transfer-encoding", "upgrade", "proxy-connection"}
MAX_BODY = 64 << 20          # larger than any JSON write an agent makes; refused above this
CHUNK = 64 << 10
UPSTREAM_TIMEOUT = 300       # RKA's workspace scan takes up to 120 s
ROUTES_FILE = Path(__file__).with_name("routes.json")
TRANSCRIBE, IMPORT = "/gate/pi/transcribe", "/gate/pi/import"
QUEUE_HINT = rules.QUEUE_HINT
CHECKPOINT_RESOLVE = re.compile(r"^/api/checkpoints/(?P<chk_id>[^/?]+)/resolve$")


# -- identity ---------------------------------------------------------------------------

def is_actor_field(key) -> bool:
    k = str(key).strip().lower()
    return k in ("source", "actor") or k.endswith("_by") or k.endswith("_actor")


PI_ACTORS = {"pi", "web_ui"}                 # web_ui: RKA's own web UI, which is the PI's
PI_TYPES = {"pi_instruction", "directive"}   # journal types RKA files as a PI instruction


def says_pi(key, value) -> bool:
    """Whether `key: value` writes in the PI's name: an actor field that is the PI or the
    web UI, an origin of "human", or a journal type RKA records as a PI instruction."""
    if isinstance(value, list) and not isinstance(value, Pairs):
        return any(says_pi(key, v) for v in value)
    k = str(key).strip().lower()
    if isinstance(value, Pairs):
        return is_actor_field(k) and any(says_pi(key, v) for _, v in value)
    if not isinstance(value, str):
        return False
    v = value.strip().lower()
    if is_actor_field(k):
        return v in PI_ACTORS
    if k == "origin":
        return v == "human"
    if k == "type" or k.endswith("_type"):
        return v in PI_TYPES
    return False


def _embedded(value):
    """A string that holds JSON. RKA parses some such fields itself (manuscript conditions
    and snapshots), so the gate looks inside every one."""
    if isinstance(value, str) and value.lstrip()[:1] in ("{", "["):
        try:
            return json.loads(value, object_pairs_hook=Pairs)
        except ValueError:
            return None
    return None


def pi_field(node, where: str = "", depth: int = 0) -> str | None:
    """The first field, at any depth and inside JSON carried in strings, that writes in the
    PI's name. `node` comes from parse_json, so an object is a list of (key, value) pairs
    and duplicate keys are all seen."""
    if depth > 64:
        raise Refusal(400, "identity", "The body is nested too deeply for the gate to inspect.")
    if isinstance(node, Pairs):
        for k, v in node:
            here = f"{where}.{k}" if where else str(k)
            if says_pi(k, v):
                return here
            hit = pi_field(v, here, depth + 1)
            if hit:
                return hit
    elif isinstance(node, list):
        for i, v in enumerate(node):
            hit = pi_field(v, f"{where}[{i}]", depth + 1)
            if hit:
                return hit
    else:
        inner = _embedded(node)
        if inner is not None:
            return pi_field(inner, where + "(json)", depth + 1)
    return None


def identity_check(query: str, doc) -> None:
    for k, v in urllib.parse.parse_qsl(query, keep_blank_values=True):
        if says_pi(k, v) or pi_field(_embedded(v), k):
            raise Refusal(403, "identity", f"Query parameter {k}={v.strip()} writes in the PI's name. Nothing from "
                          "the workbench is written as the PI.", "Record it as executor or brain. " + QUEUE_HINT)
    field = pi_field(doc)
    if field:
        raise Refusal(403, "identity", f"{field} writes in the PI's name (an actor of pi or web_ui, an origin of "
                      "human, or a journal type of directive or pi_instruction). Nothing from the workbench is "
                      "written as the PI; the PI's words enter RKA only through the PI.",
                      "Record it as executor or brain, as a note. " + QUEUE_HINT)


# -- the route table --------------------------------------------------------------------

class Route:
    def __init__(self, method: str, path: str, rule: str, reason: str = "", require=(), target: str = "", **_):
        if method not in WRITES:
            raise ValueError(f"{method} {path}: only write methods belong in the route table")
        if rule not in ("allow", "forbidden") and rule not in rules.RULES:
            raise ValueError(f"{method} {path}: unknown rule {rule!r}")
        if rule in ("allow", "forbidden") and not reason:
            raise ValueError(f"{method} {path}: an {rule} route needs a reason")
        if (rule == "queued-decision") != bool(target):
            raise ValueError(f"{method} {path}: target goes with rule queued-decision, and only with it")
        self.method, self.path, self.rule, self.reason, self.require = method, path, rule, reason, tuple(require)
        self.target = target
        parts = path.strip("/").split("/")
        self.literal = sum(1 for p in parts if not p.startswith("{"))
        self.regex = re.compile("^/" + "/".join(f"(?P<{p[1:-1]}>[^/]+)" if p.startswith("{") else re.escape(p)
                                                  for p in parts) + "$")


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


def project_of(headers, query: str) -> str:
    """The project RKA will write into: the X-RKA-Project header, else ?project_id=."""
    given = headers.get_all("X-RKA-Project") or []
    asked = [v for k, v in urllib.parse.parse_qsl(query, keep_blank_values=True) if k == "project_id"]
    if len(given) > 1 or len(asked) > 1:
        raise Refusal(400, "project", "Name the project once (one X-RKA-Project header, at most one project_id).")
    header, param = (given[0] if given else "").strip(), (asked[0] if asked else "").strip()
    if header and param and header != param:
        raise Refusal(400, "project", "The X-RKA-Project header and ?project_id= name different projects.")
    return header or param


class Write:
    """A write the table lets through: the rule it carries, its route and what the rule needs."""

    def __init__(self, rule: str, template: str, route: Route | None = None, params: dict | None = None,
                 query: str = "", doc=None):
        self.rule, self.template, self.route, self.params, self.query, self.doc = \
            rule, template, route, params or {}, query, doc


def write_decision(routes: list[Route] | None, method: str, target: str, body: bytes,
                   lead: bool = False) -> Write:
    """The table's verdict on a write, or raise Refusal. Agents get every rule; `lead`
    may also use routes that are not listed, but not forbidden ones and never as the PI.
    The route's own rule (rules.py) runs after this, in the handler."""
    if method not in WRITES:
        raise Refusal(405, "method", f"{method} is not a method the gate forwards.")
    path, query = check_path(target)
    if routes is None:
        raise Refusal(503, "route-table", "The gate's route table did not load, so no write can pass.",
                      "Tell the PI; nothing in the workbench can fix this.")
    route = match(routes, method, path)
    if route is None and lead:
        doc = parse_json(body)
        identity_check(query, doc)
        return Write("lead", path, query=query, doc=doc)
    if route is None:
        raise Refusal(403, "default-deny", f"{method} {path} is not on the gate's list of writes agents make.",
                      "Use the rka MCP tools or rka-aris; if they need this route, the PI adds it to "
                      "workbench/gate/routes.json.")
    try:
        if route.rule == "forbidden":
            raise Refusal(403, "forbidden", f"{method} {route.path}: {route.reason}", QUEUE_HINT)
        doc = parse_json(body)
        identity_check(query, doc)
        given = {k for k, _ in urllib.parse.parse_qsl(query)} | ({k for k, _ in doc} if isinstance(doc, Pairs) else set())
        for field in route.require:
            if field not in given:
                raise Refusal(403, "identity", f"{method} {route.path} without {field} is recorded as the PI by RKA.",
                              f"Set {field} explicitly (executor or brain; an origin of host_agent).")
    except Refusal as r:
        r.template = route.path
        raise
    return Write("lead" if lead else route.rule, route.path, route, route.regex.match(path).groupdict(), query, doc)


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
                 users: dict[str, str] | None = None, state: Path | None = None):
        if mode not in ("enforce", "observe"):
            raise ValueError(f"GATE_MODE must be enforce or observe, not {mode!r}")
        u = urllib.parse.urlsplit(upstream)
        self.upstream = (u.hostname, u.port or 80)
        self.upstream_url = f"http://{u.hostname}:{u.port or 80}"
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
        self.store = Store(Path(state) if state else self.audit_log.with_name("state.sqlite3"))
        self._lock = threading.Lock()

    def client(self, project: str) -> rules.RkaClient:
        """The gate's own connection to RKA, for the rules' lookups and its own writes."""
        return rules.RkaClient(self.upstream_url, project, timeout=UPSTREAM_TIMEOUT,
                               headers={"X-RKA-Actor": "executor"})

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
            print(f"gate: {exc.__class__.__name__} on {self.command}: {exc}", file=sys.stderr)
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
                extra_headers: dict | None = None, audit: dict | None = None, after=None) -> int:
        """Send the request upstream and stream the answer back. A write's audit line is
        written once RKA has answered, before the answer reaches the caller; so is the
        rule's follow-up (`after`), and only when RKA accepted the write."""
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
            if after is not None and 200 <= resp.status < 300:
                try:
                    after()
                except Exception as exc:   # the write is done; say so, and keep the store fail-closed
                    print(f"gate: follow-up after {self.command} failed: {exc.__class__.__name__}: {exc}",
                          file=sys.stderr)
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
            return resp.status
        finally:
            conn.close()

    def refuse(self, r: Refusal, **audit) -> None:
        if audit:
            self.gate.audit(decision="deny", rule=r.rule, status=r.status, **audit)
        extra = {"WWW-Authenticate": 'Basic realm="RKA", charset="UTF-8"'} if r.status == 401 else None
        self.send_json(r.status, r.body(), extra)

    def endpoint(self, user: str, body: bytes, base: dict) -> None:
        """The gate's own endpoints (/gate/lit, /gate/queue, /gate/audit). A POST is audited."""
        write = self.command in WRITES
        try:
            path, query = check_path(self.path)
            result = rules.endpoint(self.gate, user, self.command, path, project_of(self.headers, query),
                                    parse_json(body))
        except Refusal as r:
            return self.refuse(r, **base) if write else self.refuse(r)
        if write:
            self.gate.audit(decision="allow", rule="endpoint", status=200, **base)
        self.send_json(200, result)

    def apply_rule(self, w: Write, user: str):
        """The route's rule (rules.py); returns its follow-up for after RKA accepted the write."""
        if w.route is None or w.route.rule in ("allow", "forbidden"):
            return None
        ctx = Ctx(self.gate, user, self.command, w.template, w.params, w.query, w.doc,
                  project_of(self.headers, w.query), w.route)
        return rules.apply(ctx)


class AgentHandler(Handler):
    listener = "agent"

    def handle_any(self):
        method = self.command
        base = {"listener": "agent", "method": method, "path": self.path.partition("?")[0]}
        if method in READS and not base["path"].startswith("/gate/"):
            try:
                self.forward(self.read_body(), "executor")
            except Refusal as r:
                self.refuse(r)
            return
        try:
            body = self.read_body()
        except Refusal as r:
            return self.refuse(r, **base, body_sha256=None) if method in WRITES else self.refuse(r)
        base["body_sha256"] = hashlib.sha256(body).hexdigest()
        if base["path"].startswith("/gate/"):
            if base["path"].startswith("/gate/pi/"):
                return self.refuse(Refusal(403, "pi-only", "This endpoint is on the PI listener only."), **base)
            return self.endpoint("agent", body, base)
        after = None
        try:
            w = write_decision(self.gate.routes, method, self.path, body)
            rule, base["path"] = w.rule, w.template
            try:
                after = self.apply_rule(w, "agent")
            except Refusal as r:
                r.template = w.template
                raise
            decision = "allow"
        except Refusal as r:
            base["path"] = r.template or base["path"]
            if self.gate.mode != "observe":
                return self.refuse(r, **base)
            rule, decision = r.rule, "deny"
        if self.gate.mode == "observe":       # step 0: forward everything, record what enforce would do
            base["would"], decision = decision, "observe"
        try:
            self.forward(body, "executor", audit=dict(base, decision=decision, rule=rule), after=after)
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
        if base["path"] == IMPORT:
            return self.pi_import(base)
        if base["path"].startswith("/gate/"):
            return self.endpoint(user, body, base)
        if not write:
            try:
                self.forward(body, "executor" if user == "lead" else None)
            except Refusal as r:
                self.refuse(r)
            return
        rule, after = "pass", None
        try:
            if user == "lead":
                w = write_decision(self.gate.routes, method, self.path, body, lead=True)
                rule, base["path"] = w.rule, w.template
                if w.route is not None and w.route.rule != "checkpoint-resolve":
                    try:
                        after = self.apply_rule(w, "lead")
                    except Refusal as r:
                        r.template = w.template
                        raise
            resolve = CHECKPOINT_RESOLVE.match(self.path.partition("?")[0]) if method == "PUT" else None
            if resolve:
                query = self.path.partition("?")[2]
                after = rules.pi_resolve(self.gate, user, resolve["chk_id"], parse_json(body),
                                         project_of(self.headers, query))
            self.forward(body, "executor" if user == "lead" else None, audit=dict(base, decision="allow", rule=rule),
                         after=after)
        except Refusal as r:
            base["path"] = r.template or base["path"]
            self.refuse(r, **base)

    def pi_import(self, base: dict) -> None:
        try:
            if self.command != "POST" or base["identity"] != "pi":
                raise Refusal(403, "import", "POST, as pi: the import trusts records an earlier version kept in RKA.")
            project = project_of(self.headers, self.path.partition("?")[2])
            if not project:
                raise Refusal(400, "import", "Name the project in the X-RKA-Project header.")
            result = rules.pi_import(self.gate, project)
        except Refusal as r:
            return self.refuse(r, **base)
        self.gate.audit(decision="allow", rule="import", status=200, **base, imported=result["imported"])
        self.send_json(200, result)

    def transcribe(self, body: bytes, base: dict) -> None:
        """The PI's own words, as said, recorded as a PI note by whoever is signed in."""
        try:
            if self.command != "POST":
                raise Refusal(405, "transcribe", "POST the PI's words as {\"content\": \"...\"}.")
            project = self.headers.get("X-RKA-Project", "").strip()
            if not project:
                raise Refusal(400, "transcribe", "Name the project in the X-RKA-Project header.")
            doc = parse_json(body)
            fields = dict(doc) if isinstance(doc, Pairs) else {}
            if not isinstance(doc, Pairs) or set(fields) - {"content", "type"} or \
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
                os.environ.get("GATE_MODE", "enforce"), users,
                Path(os.environ.get("GATE_STATE", "/var/lib/gate/state.sqlite3")))
    listeners = {x.strip() for x in os.environ.get("GATE_LISTENERS", "agent,pi").split(",") if x.strip()}
    bind = os.environ.get("GATE_BIND", "0.0.0.0")
    ports = {}
    if "agent" in listeners:
        ports["agent"] = serve(gate, AgentHandler, bind, int(os.environ.get("GATE_AGENT_PORT", "9712"))).server_port
    if "pi" in listeners:
        ports["pi"] = serve(gate, PIHandler, bind, int(os.environ.get("GATE_PI_PORT", "9741"))).server_port
    print(f"gate: mode {gate.mode}, upstream {gate.upstream[0]}:{gate.upstream[1]}, {len(gate.routes or [])} routes, "
          f"listeners {ports}, PI users: {', '.join(sorted(users)) or 'none'}", file=sys.stderr, flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
