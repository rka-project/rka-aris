#!/usr/bin/env python3
"""Tests of the RKA gate (workbench/gate/gate.py) against a stub upstream. No Docker, no RKA.

  python3 scripts/test_gate.py        (Python 3.9 or later)

Each test sends raw HTTP to a gate listener and asserts what the agent got back,
what reached the stub upstream, and what the audit log says.
"""
import base64
import hashlib
import http.client
import json
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

GATE_DIR = Path(__file__).resolve().parent.parent / "gate"
sys.path.insert(0, str(GATE_DIR))
import gate  # noqa: E402

PI_PW, LEAD_PW = "pi-password-0123456789", "lead-password-0123456789"


class Upstream:
    """Records every request; answers 200 with a JSON echo, or streams /stream in two parts."""

    def __init__(self):
        self.seen, self.release = [], threading.Event()
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def handle_one(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.seen.append({"method": self.command, "path": self.path, "headers": dict(self.headers),
                                   "body": body})
                if self.path == "/stream":
                    self.send_response(200)
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for part in (b"first\n", b"second\n"):
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
                        self.wfile.flush()
                        outer.release.wait(5)
                    self.wfile.write(b"0\r\n\r\n")
                    return
                data = json.dumps({"ok": True, "path": self.path}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = handle_one

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class GateCase(unittest.TestCase):
    mode = "enforce"
    routes_file = GATE_DIR / "routes.json"
    upstream_up = True

    def setUp(self):
        self.up = Upstream()
        upstream = self.up.url if self.upstream_up else f"http://127.0.0.1:{free_port()}"
        self.tmp = Path(tempfile.mkdtemp(prefix="gate-test-"))
        self.audit = self.tmp / "audit.jsonl"
        self.gate = gate.Gate(upstream, self.routes_file, self.audit, self.mode, {"pi": PI_PW, "lead": LEAD_PW})
        self.agent = gate.serve(self.gate, gate.AgentHandler, "127.0.0.1", 0)
        self.pi = gate.serve(self.gate, gate.PIHandler, "127.0.0.1", 0)

    def tearDown(self):
        for s in (self.agent, self.pi):
            s.shutdown()
            s.server_close()
        self.up.close()

    def send(self, method, path, body=None, headers=None, listener="agent", raw=None):
        server = self.agent if listener == "agent" else self.pi
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        conn.request(method, path, body=data, headers={"Content-Type": "application/json", **(headers or {})})
        resp = conn.getresponse()
        out = resp.read()
        conn.close()
        try:
            parsed = json.loads(out) if out else None
        except ValueError:
            parsed = out
        return resp.status, parsed, resp

    def audit_lines(self):
        return [json.loads(l) for l in self.audit.read_text().splitlines()] if self.audit.exists() else []

    def basic(self, user, password):
        return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


class RouteTable(unittest.TestCase):
    def test_table_loads_and_every_route_is_a_write(self):
        routes = gate.load_routes(GATE_DIR / "routes.json")
        self.assertGreater(len(routes), 50)
        self.assertTrue(all(r.method in gate.WRITES for r in routes))

    def test_templates_match_one_segment_and_literals_win(self):
        routes = gate.load_routes(GATE_DIR / "routes.json")
        self.assertEqual(gate.match(routes, "PUT", "/api/decisions/dec_1").path, "/api/decisions/{dec_id}")
        self.assertEqual(gate.match(routes, "POST", "/api/clusters/merge").path, "/api/clusters/merge")
        self.assertEqual(gate.match(routes, "POST", "/api/decisions/link-supersession").path,
                         "/api/decisions/link-supersession")
        self.assertIsNone(gate.match(routes, "PUT", "/api/decisions/a/b"), "a placeholder is one segment")
        self.assertIsNone(gate.match(routes, "POST", "/api/notes/"), "trailing slash is another route")
        self.assertIsNone(gate.match(routes, "GET", "/api/notes"))

    def test_every_route_has_a_named_rule_or_a_reason(self):
        routes = gate.load_routes(GATE_DIR / "routes.json")
        self.assertFalse([r.path for r in routes if r.rule not in ("allow", "forbidden") and r.rule not in gate.rules.RULES])
        self.assertTrue(all(r.reason for r in routes if r.rule in ("allow", "forbidden")))

    def test_bad_tables_do_not_load(self):
        tmp = Path(tempfile.mkdtemp())
        for routes in ([{"method": "POST", "path": "/a", "rule": "allow"}],
                       [{"method": "POST", "path": "/a", "rule": "pending-gate", "reason": "r"}],
                       [{"method": "GET", "path": "/a", "rule": "allow", "reason": "r"}],
                       [{"method": "POST", "path": "/a", "rule": "forbidden"}],
                       [{"method": "POST", "path": "/a", "rule": "queued-decision"}],
                       [{"method": "POST", "path": "/a", "rule": "allow", "reason": "r"}] * 2):
            (tmp / "r.json").write_text(json.dumps({"routes": routes}))
            with self.assertRaises(ValueError, msg=routes):
                gate.load_routes(tmp / "r.json")

    def test_identity_at_any_depth(self):
        def hit(doc):
            return gate.pi_field(gate.parse_json(json.dumps(doc).encode()))
        self.assertEqual(hit({"a": [{"b": {"decided_by": " PI "}}]}), "a[0].b.decided_by")
        self.assertEqual(hit({"updates": [{"Resolved_By": "Pi"}]}), "updates[0].Resolved_By")
        self.assertEqual(hit({"payload": {"actor": "pi"}}), "payload.actor")
        self.assertEqual(hit({"entry": {"source": ["executor", "pi"]}}), "entry.source")
        self.assertEqual(hit({"x": {"created_actor": "pi"}}), "x.created_actor")
        self.assertIsNone(hit({"source": "pip", "content": "pi", "decided_by": "brain", "pi": "source"}))
        self.assertEqual(hit({"type": "Directive"}), "type")
        self.assertEqual(hit({"default_type": "pi_instruction"}), "default_type")
        self.assertEqual(hit({"origin": "human"}), "origin")
        self.assertEqual(hit({"resolved_by": "web_ui"}), "resolved_by")
        self.assertEqual(hit({"conditions": json.dumps([{"decided_by": "pi"}])}), "conditions(json)[0].decided_by")
        self.assertEqual(hit({"a": json.dumps({"b": json.dumps({"origin": "human"})})}), "a(json).b(json).origin")
        self.assertIsNone(hit({"type": "decision", "origin": "host_agent", "content": "{not json", "kind": "directive"}))
        dup = gate.parse_json(b'{"source": "pi", "source": "executor"}')
        self.assertEqual(gate.pi_field(dup), "source", "a duplicate key must not hide the first value")
        self.assertEqual(gate.pi_field(gate.parse_json(b'{"source": "p\\u0069"}')), "source")


class AgentListener(GateCase):
    def test_reads_pass_and_carry_executor(self):
        status, body, _ = self.send("GET", "/api/notes?limit=1", headers={"X-RKA-Actor": "web_ui"})
        self.assertEqual(status, 200)
        self.assertEqual(self.up.seen[-1]["headers"].get("X-RKA-Actor"), "executor")
        self.assertEqual(self.audit_lines(), [], "reads are not audited")

    def test_allowed_write_is_forwarded_and_audited(self):
        payload = {"content": "a finding", "source": "executor"}
        status, body, _ = self.send("POST", "/api/notes", payload, headers={"X-RKA-Actor": "web_ui"})
        self.assertEqual(status, 200)
        seen = self.up.seen[-1]
        self.assertEqual((seen["method"], seen["path"]), ("POST", "/api/notes"))
        self.assertEqual(seen["headers"]["X-RKA-Actor"], "executor", "an agent cannot pose as the web UI")
        line = self.audit_lines()[-1]
        self.assertEqual({k: line[k] for k in ("listener", "method", "path", "decision", "rule", "status")},
                         {"listener": "agent", "method": "POST", "path": "/api/notes", "decision": "allow",
                          "rule": "allow", "status": 200})
        self.assertEqual(line["body_sha256"], hashlib.sha256(json.dumps(payload).encode()).hexdigest())

    def test_path_template_in_audit(self):
        self.send("PUT", "/api/decisions/dec_9", {"status": "active"})
        self.assertEqual(self.audit_lines()[-1]["path"], "/api/decisions/{dec_id}")

    def test_unlisted_write_is_refused(self):
        status, body, _ = self.send("POST", "/api/claims", {"content": "x"})
        self.assertEqual((status, body["rule"]), (403, "default-deny"))
        self.assertIn("instead", body)
        self.assertEqual(self.up.seen, [])
        self.assertEqual(self.audit_lines()[-1]["decision"], "deny")

    def test_forbidden_zone_names_its_reason(self):
        for method, path in (("PUT", "/api/decisions/dec_1/pi_selection"), ("POST", "/api/hooks"),
                             ("DELETE", "/api/projects/prj_1"), ("PUT", "/api/llm/config"),
                             ("POST", "/api/notes/jrn_1/attribution-corrections"), ("POST", "/api/eviction-sweep")):
            status, body, _ = self.send(method, path, {})
            self.assertEqual((status, body["rule"]), (403, "forbidden"), path)
            self.assertNotIn("not on the gate's list", body["message"], path)
        self.assertEqual(self.up.seen, [])
        self.assertEqual(self.audit_lines()[0]["path"], "/api/decisions/{dec_id}/pi_selection")

    def test_identity_rule_in_body_and_query(self):
        status, body, _ = self.send("PUT", "/api/checkpoints/chk_1/resolve",
                                    {"resolution": "ok", "resolved_by": "PI"})
        self.assertEqual((status, body["rule"]), (403, "identity"))
        self.assertIn("resolved_by", body["message"])
        status, body, _ = self.send("PUT", "/api/decisions/dec_1?actor=%20pi", {"status": "active"})
        self.assertEqual((status, body["rule"]), (403, "identity"))
        status, _, _ = self.send("POST", "/api/notes", {"content": "x", "related": [{"note": {"source": "pi"}}]})
        self.assertEqual(status, 403)
        self.assertEqual(self.up.seen, [])

    def test_required_identity_field(self):
        status, body, _ = self.send("POST", "/api/literature", {"title": "A paper"})
        self.assertEqual((status, body["rule"]), (403, "identity"), "RKA would record added_by=pi")
        status, _, _ = self.send("POST", "/api/literature", {"title": "A paper", "added_by": "executor"})
        self.assertEqual(status, 200)

    def test_not_json_is_refused(self):
        status, body, _ = self.send("POST", "/api/notes", raw=b"content=x&source=pi")
        self.assertEqual((status, body["rule"]), (400, "not-json"))
        status, body, _ = self.send("POST", "/api/notes", raw=b"\x1f\x8b\x08gzip", headers={"Content-Encoding": "gzip"})
        self.assertEqual(status, 400)
        self.assertEqual(self.up.seen, [])

    def test_path_tricks_are_refused(self):
        for path in ("/api/n%6Ftes", "/api//notes", "/api/notes/../hooks", "/api/./notes"):
            status, body, _ = self.send("POST", path, {"content": "x"})
            self.assertEqual(status, 403, path)
        status, body, _ = self.send("POST", "http://rka:9712/api/notes", {"content": "x"})
        self.assertEqual(status, 400)
        self.assertEqual(self.up.seen, [])

    def test_chunked_and_conflicting_lengths_are_refused(self):
        for headers, data in (({"Transfer-Encoding": "chunked"}, b"5\r\n{\"a\"}\r\n0\r\n\r\n"),):
            conn = http.client.HTTPConnection("127.0.0.1", self.agent.server_port, timeout=10)
            conn.putrequest("POST", "/api/notes")
            for k, v in headers.items():
                conn.putheader(k, v)
            conn.endheaders()
            conn.send(data)
            self.assertEqual(conn.getresponse().status, 411)
            conn.close()
        s = socket.create_connection(("127.0.0.1", self.agent.server_port))
        s.sendall(b"POST /api/notes HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\nContent-Length: 40\r\n\r\n{}")
        self.assertIn(b" 400 ", s.recv(200))
        s.close()
        self.assertEqual(self.up.seen, [])

    def test_responses_stream(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.agent.server_port, timeout=10)
        conn.request("GET", "/stream")
        resp = conn.getresponse()
        self.assertEqual(resp.readline(), b"first\n", "the first part arrives while upstream is still sending")
        self.up.release.set()
        self.assertEqual(resp.read(), b"second\n")
        conn.close()


class Observe(GateCase):
    mode = "observe"

    def test_observe_forwards_everything_and_records_the_verdict(self):
        self.assertEqual(self.send("POST", "/api/claims", {"content": "x"})[0], 200)
        self.assertEqual(self.send("POST", "/api/notes", {"content": "x", "source": "pi"})[0], 200)
        self.assertEqual(self.send("POST", "/api/notes", {"content": "x"})[0], 200)
        lines = self.audit_lines()
        self.assertEqual([(l["decision"], l["would"], l["rule"]) for l in lines],
                         [("observe", "deny", "default-deny"), ("observe", "deny", "identity"),
                          ("observe", "allow", "allow")])


class MissingTable(GateCase):
    routes_file = Path("/nonexistent/routes.json")

    def test_writes_refused_reads_pass(self):
        status, body, _ = self.send("POST", "/api/notes", {"content": "x"})
        self.assertEqual((status, body["rule"]), (503, "route-table"))
        self.assertEqual(self.send("GET", "/api/health")[0], 200)
        self.assertEqual([s["method"] for s in self.up.seen], ["GET"])


class UpstreamDown(GateCase):
    upstream_up = False

    def test_unreachable_upstream_is_502(self):
        status, body, _ = self.send("POST", "/api/notes", {"content": "x"})
        self.assertEqual((status, body["rule"]), (502, "upstream"))
        self.assertEqual(self.audit_lines()[-1]["decision"], "deny")
        self.assertEqual(self.send("GET", "/api/health")[0], 502)


class PIListener(GateCase):
    def test_missing_or_wrong_password(self):
        status, body, resp = self.send("GET", "/", listener="pi")
        self.assertEqual(status, 401)
        self.assertIn("Basic", resp.getheader("WWW-Authenticate"))
        for headers in (self.basic("pi", "wrong-password-000000"), self.basic("lead", PI_PW),
                        self.basic("admin", PI_PW), {"Authorization": "Basic !!!"},
                        {"Authorization": "Bearer " + PI_PW}):
            status, _, _ = self.send("POST", "/api/notes", {"content": "x"}, headers=headers, listener="pi")
            self.assertEqual(status, 401, headers)
        self.assertEqual(self.up.seen, [])
        self.assertEqual({l["identity"] for l in self.audit_lines()}, {None})

    def test_pi_passes_through_and_may_write_as_pi(self):
        status, _, _ = self.send("PUT", "/api/decisions/dec_1/pi_selection", {"selected_option_id": "o", "decided_by": "pi"},
                                 headers=self.basic("pi", PI_PW), listener="pi")
        self.assertEqual(status, 200)
        seen = self.up.seen[-1]
        self.assertNotIn("Authorization", seen["headers"], "the password never reaches RKA")
        self.assertNotIn("X-RKA-Actor", seen["headers"], "the PI is RKA's web UI user")
        line = self.audit_lines()[-1]
        self.assertEqual((line["listener"], line["identity"], line["decision"]), ("pi", "pi", "allow"))
        self.assertEqual(self.send("GET", "/", headers=self.basic("pi", PI_PW), listener="pi")[0], 200)

    def test_lead_cannot_write_as_pi(self):
        status, body, _ = self.send("POST", "/api/decisions", {"question": "q", "decided_by": "pi"},
                                    headers=self.basic("lead", LEAD_PW), listener="pi")
        self.assertEqual((status, body["rule"]), (403, "identity"))
        status, _, _ = self.send("PUT", "/api/checkpoints/chk_1/resolve?resolved_by=pi", {"resolution": "x"},
                                 headers=self.basic("lead", LEAD_PW), listener="pi")
        self.assertEqual(status, 403)
        status, body, _ = self.send("PUT", "/api/decisions/dec_1/pi_selection", {"selected_option_id": "o"},
                                    headers=self.basic("lead", LEAD_PW), listener="pi")
        self.assertEqual((status, body["rule"]), (403, "forbidden"), "a PI selection names nobody but is the PI's act")
        status, body, _ = self.send("POST", "/api/literature", {"title": "t"}, headers=self.basic("lead", LEAD_PW),
                                    listener="pi")
        self.assertEqual((status, body["rule"]), (403, "identity"), "RKA would record added_by=pi")
        self.assertEqual(self.up.seen, [])
        status, _, _ = self.send("POST", "/api/claims", {"content": "x"}, headers=self.basic("lead", LEAD_PW),
                                 listener="pi")
        self.assertEqual(status, 200, "lead may use routes agents do not")
        status, _, _ = self.send("PUT", "/api/checkpoints/chk_1/resolve", {"resolution": "x", "resolved_by": "brain"},
                                 headers={**self.basic("lead", LEAD_PW), "X-RKA-Actor": "web_ui"}, listener="pi")
        self.assertEqual(status, 200)
        self.assertEqual(self.up.seen[-1]["headers"]["X-RKA-Actor"], "executor")
        line = self.audit_lines()[-1]
        self.assertEqual((line["identity"], line["path"], line["rule"]),
                         ("lead", "/api/checkpoints/{chk_id}/resolve", "lead"))

    def test_lead_transcribes_the_pis_words(self):
        words = "Use the narrower sample; the wide one mixes two regimes."
        status, _, _ = self.send("POST", "/gate/pi/transcribe", {"content": words},
                                 headers={**self.basic("lead", LEAD_PW), "X-RKA-Project": "prj_test"}, listener="pi")
        self.assertEqual(status, 200)
        seen = self.up.seen[-1]
        note = json.loads(seen["body"])
        self.assertEqual((seen["method"], seen["path"], seen["headers"]["X-RKA-Project"]),
                         ("POST", "/api/notes", "prj_test"))
        self.assertEqual({k: note[k] for k in ("content", "verbatim_input", "source", "capture_mode")},
                         {"content": words, "verbatim_input": words, "source": "pi", "capture_mode": "raw_capture"})
        line = self.audit_lines()[-1]
        self.assertEqual((line["path"], line["rule"], line["identity"], line["transcribed_by"]),
                         ("/gate/pi/transcribe", "transcribe", "lead", "lead"))

    def test_transcribe_takes_only_the_words(self):
        auth = {**self.basic("lead", LEAD_PW), "X-RKA-Project": "prj_test"}
        for body in ({"content": "x", "source": "executor"}, {"content": ""}, {"text": "x"}, ["x"],
                     {"content": "x", "type": "decision"}):
            self.assertEqual(self.send("POST", "/gate/pi/transcribe", body, headers=auth, listener="pi")[0], 400, body)
        self.assertEqual(self.send("POST", "/gate/pi/transcribe", {"content": "x"},
                                   headers=self.basic("lead", LEAD_PW), listener="pi")[0], 400, "no project")
        self.assertEqual(self.send("POST", "/gate/pi/transcribe", {"content": "x"}, listener="pi")[0], 401)
        self.assertEqual(self.send("POST", "/gate/pi/transcribe", {"content": "x"}, headers=auth)[0], 403,
                         "the agent listener has no transcribe endpoint")
        self.assertEqual(self.up.seen, [])

    def test_no_credentials_configured(self):
        self.gate.users = {}
        status, body, _ = self.send("GET", "/", headers=self.basic("pi", PI_PW), listener="pi")
        self.assertEqual((status, body["rule"]), (503, "credentials"))

    def test_passwords_never_logged(self):
        self.send("POST", "/api/notes", {"content": "x"}, headers=self.basic("pi", PI_PW), listener="pi")
        self.send("POST", "/api/notes", {"content": "x"}, headers=self.basic("pi", "x" + PI_PW), listener="pi")
        text = self.audit.read_text()
        self.assertNotIn(PI_PW, text)
        self.assertNotIn(base64.b64encode(f"pi:{PI_PW}".encode()).decode(), text)


# -- rules A, B, C against an in-memory RKA ----------------------------------------------------

class FakeRka:
    """An in-memory RKA with the routes the gate's rules read and write."""

    def __init__(self):
        self.t = {k: {} for k in ("literature", "notes", "decisions", "claims", "clusters", "checkpoints", "sources")}
        self.quotes, self.members, self.n, self.writes = {}, {}, 0, []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def handle_one(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path, _, query = self.path.partition("?")
                params = dict(__import__("urllib.parse").parse.parse_qsl(query))
                body = json.loads(raw) if raw else None
                if self.command != "GET":
                    outer.writes.append((self.command, path, body, dict(self.headers)))
                outer.project = self.headers.get("X-RKA-Project")
                status, out = outer.route(self.command, path, params, body)
                data = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = handle_one

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def new(self, _kind, _prefix, **fields):
        self.n += 1
        rec = {"id": f"{_prefix}_{self.n:04d}", **fields}
        self.t[_kind][rec["id"]] = rec
        return rec

    def route(self, method, path, params, body):
        p = path.removeprefix("/api/").split("/")
        kind = {"literature": "literature", "notes": "notes", "decisions": "decisions", "claims": "claims",
                "clusters": "clusters", "checkpoints": "checkpoints", "sources": "sources"}.get(p[0])
        if p == ["graph", "ego", p[-1]]:
            lit_id = p[-1]
            edges = [{"source": "jrn_read", "target": lit_id, "link_type": "informed_by"}] + [
                {"source": c, "target": "jrn_read", "link_type": "derived_from"} for c in self.quotes.get(lit_id, [])]
            return 200, {"edges": edges}
        if p[:2] == ["research-map", "cluster"]:
            return 200, [{"id": c} for c in self.members.get(p[2], [])]
        if p[:2] == ["graph", "staleness-impact"]:
            return 200, {"impacted": []}
        if p == ["literature", "process-paper"] and method == "POST":
            for a in body["annotations"]:
                c = self.new("claims", "clm", content=a["passage"], source_entry_id="jrn_read")
                self.quotes.setdefault(body["lit_id"], []).append(c["id"])
            return 200, {"ok": True}
        if kind and method == "GET" and len(p) == 1:
            rows = list(self.t[kind].values())
            for k, v in params.items():
                if k not in ("limit", "offset"):
                    rows = [r for r in rows if str(r.get(k)) == v]
            return 200, rows[int(params.get("offset", 0)):][:int(params.get("limit", 50))]
        if kind and method == "GET" and len(p) == 2:
            rec = self.t[kind].get(p[1])
            if rec and rec.get("_project") not in (None, getattr(self, "project", None)):
                rec = None                           # another project's record
            return (200, rec) if rec else (404, {"detail": "not found"})
        if kind and method == "POST" and len(p) == 1:
            prefix = {"literature": "lit", "notes": "jrn", "decisions": "dec", "claims": "clm", "clusters": "cl",
                      "checkpoints": "chk", "sources": "src"}[kind]
            rec = self.new(kind, prefix, **({"status": "open"} if kind == "checkpoints" else
                                            {"status": "active", "_project": self.project} if kind == "decisions"
                                            else {}), **body)
            return 201, ({"source": rec, "duplicate": False} if kind == "sources" else rec)
        if kind and method == "PUT" and len(p) == 2:
            self.t[kind][p[1]].update(body)
            return 200, self.t[kind][p[1]]
        if kind == "checkpoints" and method == "PUT" and p[2] == "resolve":
            self.t[kind][p[1]].update(status="resolved", resolution=body["resolution"], resolved_by=body["resolved_by"])
            return 200, self.t[kind][p[1]]
        if kind == "decisions" and method == "POST" and p[2] == "supersede":
            new = self.new("decisions", "dec", status="active", **body)
            self.t[kind][p[1]].update(status="superseded", superseded_by=new["id"])
            return 201, new
        return 200, {"ok": True, "path": path}


class Rules(unittest.TestCase):
    ABSTRACT = "We study whether sparse attention keeps accuracy on long documents."
    BODY = ["Section 3 describes the selection rule: for each query we keep the sixty-four keys with the largest scores.",
            "On the retrieval task the sparse model reaches 60.4 percent against 61.2 percent for the dense baseline."]

    def setUp(self):
        self.rka = FakeRka()
        self.tmp = Path(tempfile.mkdtemp(prefix="gate-rules-"))
        self.audit = self.tmp / "audit.jsonl"
        self.gate = gate.Gate(self.rka.url, GATE_DIR / "routes.json", self.audit, "enforce",
                              {"pi": PI_PW, "lead": LEAD_PW})
        self.agent = gate.serve(self.gate, gate.AgentHandler, "127.0.0.1", 0)
        self.pi = gate.serve(self.gate, gate.PIHandler, "127.0.0.1", 0)
        self.lit = self.rka.new("literature", "lit", title="Sparse Attention for Long Documents",
                                abstract=self.ABSTRACT, doi="10.1/x", url=None, tags=[])["id"]
        self.note = self.rka.new("notes", "jrn", content="cites", related_literature=[self.lit])["id"]
        self.mission = "mis_1"
        filler = " ".join(f"Paragraph {i} discusses implementation details and hyperparameters at length."
                          for i in range(80))
        self.paper = (f"Sparse Attention for Long Documents\n\nAbstract\n{self.ABSTRACT}\n\n1 Introduction\n{filler}\n\n"
                      f"{self.BODY[0]}\n\n{self.BODY[1]}\n").encode()

    def tearDown(self):
        for srv in (self.agent, self.pi):
            srv.shutdown()
            srv.server_close()
        self.rka.close()

    def call(self, method, path, body=None, who="agent", project="prj_t"):
        server = self.agent if who == "agent" else self.pi
        headers = {"Content-Type": "application/json", "X-RKA-Project": project}
        if who in ("pi", "lead"):
            headers.update(GateCase.basic(None, who, PI_PW if who == "pi" else LEAD_PW))
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
        resp = conn.getresponse()
        out = resp.read()
        conn.close()
        return resp.status, (json.loads(out) if out else None)

    def state(self, lit_id=None):
        status, body = self.call("GET", f"/gate/lit/status/{lit_id or self.lit}")
        self.assertEqual(status, 200, body)
        return body["state"]

    def register(self, lit_id=None, data=None, mission="mis_1", name="paper.txt"):
        body = {"lit_id": lit_id or self.lit, "mission_id": mission}
        if data is not False:
            body.update(filename=name, file_base64=base64.b64encode(data or self.paper).decode())
        return self.call("POST", "/gate/lit/register", body)

    def quote(self, lit_id, *passages):
        self.rka.route("POST", "/api/literature/process-paper", {},
                       {"lit_id": lit_id, "annotations": [{"passage": q} for q in passages]})

    def decide(self, **extra):
        return self.call("POST", "/api/decisions", {"question": "Adopt it?", "chosen": "yes", "decided_by": "brain",
                                                    "phase": "design", "related_journal": [self.note], **extra})

    def resolve(self, chk, resolution, who="pi", by="pi"):
        return self.call("PUT", f"/api/checkpoints/{chk}/resolve", {"resolution": resolution, "resolved_by": by}, who)

    def read_paper(self):
        status, out = self.register()
        self.assertEqual(self.resolve(out["checkpoint"], "confirm: it is the paper")[0], 200)
        self.quote(self.lit, *self.BODY)
        self.assertEqual(self.state(), "read")

    # -- rule A and B: the full text --
    def test_a_supplied_file_waits_for_the_pi_to_confirm_it_is_the_paper(self):
        status, body = self.register(mission=None)
        self.assertEqual(status, 400, "no mission: nothing is registered")
        self.assertEqual((self.rka.t["sources"], self.rka.t["checkpoints"]), ({}, {}))
        status, out = self.register()
        self.assertEqual((status, out["standing"]["state"]), (200, "unconfirmed"), out)
        self.assertEqual(self.register()[1]["checkpoint"], out["checkpoint"], "registering again asks once")
        (cp,) = self.rka.t["checkpoints"].values()
        sha = hashlib.sha256(self.paper).hexdigest()
        self.assertTrue(cp["description"].startswith(f"[FULLTEXT-CONFIRM {self.lit}] sha256={sha} "), cp)
        self.assertIn("paper.txt", cp["description"])
        self.assertFalse(cp["blocking"])
        src = self.rka.t["sources"][out["source_id"]]
        self.assertEqual(src["provenance"]["sha256"], sha, "the gate hashed the bytes itself")
        self.quote(self.lit, *self.BODY)
        self.assertEqual(self.state(), "unconfirmed", "quoting does not make an unconfirmed file read")
        status, body = self.decide()
        self.assertEqual((status, body["rule"]), (403, "literature"))
        self.assertIn(f"{self.lit} [unconfirmed]", body["message"])
        self.assertIn("rka-aris lit fetch", body["instead"])
        self.assertEqual(self.resolve(cp["id"], "confirm: ok", "agent", "brain")[0], 403, "the agent cannot confirm")
        self.assertEqual(self.resolve(cp["id"], "confirm: ok", "lead", "brain")[0], 403, "nor can the lead")
        self.resolve(cp["id"], "confirm", "pi", "brain")
        self.assertEqual(self.state(), "unconfirmed", "only an answer recorded as the PI's counts")
        self.resolve(cp["id"], "I confirm it is the paper")
        self.assertEqual(self.state(), "unconfirmed", "a resolution must start with confirm")
        self.resolve(cp["id"], "Confirm: it is the paper")
        self.assertEqual(self.state(), "read")
        self.assertEqual(self.decide()[0], 201, "a confirmed and quoted paper lets the decision through")
        status, text = self.call("GET", f"/gate/lit/text/{self.lit}")
        self.assertEqual((status, text["sha256"]), (200, sha))
        self.assertIn(self.BODY[0], text["text"])

    def test_a_file_the_pi_rejects_is_no_full_text(self):
        self.resolve(self.register()[1]["checkpoint"], "reject: another paper")
        self.assertEqual(self.state(), "no_fulltext")

    def test_an_abstract_page_is_not_a_full_text(self):
        status, body = self.register(data=f"Abstract\n{self.ABSTRACT}\n".encode())
        self.assertEqual((status, body["rule"]), (422, "fulltext"))
        self.assertIn("not a full paper", body["message"])

    def test_a_file_the_gate_finds_itself_needs_no_confirmation_if_it_carries_the_title(self):
        from unittest import mock
        with mock.patch.object(gate.rules.fulltext, "find", lambda rec: (self.paper, "arxiv:1706.03762")):
            status, out = self.register(data=False, mission=None)
            self.assertEqual((status, out["checkpoint"], out["standing"]["state"]), (200, None, "not_read"), out)
            self.quote(self.lit, *self.BODY)
            self.assertEqual(self.state(), "read")
            other = self.rka.new("literature", "lit", title="A Different Paper Entirely", abstract="", tags=[])["id"]
            status, out = self.register(other, data=False)
            self.assertEqual(out["standing"]["state"], "unconfirmed", "the title is not in the text")
            self.assertIn("title is not in the text", out["standing"]["detail"])
        with mock.patch.object(gate.rules.fulltext, "find", lambda rec: None):
            fresh = self.rka.new("literature", "lit", title="Nowhere To Be Found", tags=[])["id"]
            self.assertEqual(self.register(fresh, data=False)[1]["registered"], False)

    def test_quotes_from_the_abstract_or_invented_do_not_count(self):
        status, out = self.register()
        self.resolve(out["checkpoint"], "confirm")
        self.assertEqual(self.state(), "not_read")
        self.quote(self.lit, self.ABSTRACT, self.BODY[0])
        self.assertEqual(self.state(), "not_read", "an abstract quote is not body")
        self.quote(self.lit, self.BODY[0])
        self.assertEqual(self.state(), "not_read", "the same passage twice counts once")
        self.quote(self.lit, "Sparse attention is strictly better than dense attention on every benchmark.")
        self.assertEqual(self.state(), "quote_not_found")

    def test_editing_the_abstract_only_makes_the_judgment_stricter(self):
        self.read_paper()
        self.assertEqual(self.call("PUT", f"/api/literature/{self.lit}", {"abstract": ""})[0], 200)
        self.assertEqual(self.state(), "read", "the abstract held at registration still counts")
        self.rka.t["literature"][self.lit]["abstract"] = self.ABSTRACT + " " + self.BODY[0]
        self.assertEqual(self.state(), "not_read", "a longer abstract moves the body start later")

    def test_identifiers_may_change_but_the_file_needs_the_pi_again(self):
        self.read_paper()
        status, _ = self.call("PUT", f"/api/literature/{self.lit}", {"notes": "read", "tags": ["topic:x"]})
        self.assertEqual((status, self.state()), (200, "read"), "other fields and tags are free")
        status, _ = self.call("PUT", f"/api/literature/{self.lit}", {"doi": "10.9/other"})
        self.assertEqual(status, 200, "the edit itself passes")
        self.assertEqual(self.state(), "unconfirmed")
        self.assertEqual(self.decide()[0], 403)
        status, out = self.register()        # the same file again: a new question to the PI
        self.assertIsNotNone(out["checkpoint"])
        self.resolve(out["checkpoint"], "confirm")
        self.assertEqual(self.state(), "read")
        from unittest import mock
        other = self.rka.new("literature", "lit", title="Some Other Title", tags=[])["id"]
        self.call("PUT", f"/api/literature/{other}", {"title": "Sparse Attention for Long Documents"})
        with mock.patch.object(gate.rules.fulltext, "find", lambda rec: (self.paper, "arxiv:x")):
            out = self.register(other, data=False)[1]
        self.assertEqual(out["standing"]["state"], "unconfirmed", "once edited, a found file also needs the PI")
        self.assertIn("changed by an agent", out["standing"]["detail"])

    def test_judgments_resting_on_an_unread_paper_are_refused(self):
        r = self.rka
        clm = r.new("claims", "clm", content="c", source_entry_id=self.note, evidence_status="unassessed")["id"]
        dec = r.new("decisions", "dec", question="q", related_journal=[self.note], status="active", tags=[])["id"]
        rq = r.new("decisions", "dec", question="rq", related_literature=[self.lit], kind="research_question")["id"]
        strong = r.new("clusters", "cl", confidence="strong")["id"]
        r.members["cl_member"] = [clm]
        weak = r.new("clusters", "cl", confidence="emerging")["id"]
        r.members[weak] = [clm]
        refused = [("POST", "/api/decisions", {"question": "q", "decided_by": "brain", "phase": "p",
                                               "related_literature": [self.lit]}),
                   ("POST", f"/api/decisions/{dec}/supersede", {"question": "q", "decided_by": "brain",
                                                                "related_journal": [self.note]}),
                   ("PUT", f"/api/decisions/{dec}", {"rationale": "new"}),
                   ("PUT", f"/api/decisions/{dec}", {"status": "active"}),
                   ("POST", f"/api/decisions/{dec}/options/bulk", []),
                   ("PUT", f"/api/claims/{clm}", {"evidence_status": "Supported"}),
                   ("PUT", f"/api/clusters/{weak}", {"confidence": "strong"}),
                   ("POST", "/api/research-questions/advance", {"rq_id": rq, "status": "answered"}),
                   ("POST", "/api/claims/edges", {"source_claim_id": clm, "cluster_id": strong, "relation": "member_of"}),
                   ("POST", "/api/literature/process-paper", {"lit_id": self.lit, "annotations": [
                       {"passage": "x", "claim_type": "evidence", "cluster_id": strong}]})]
        for method, path, body in refused:
            status, out = self.call(method, path, body)
            self.assertEqual((status, out["rule"]), (403, "literature"), (path, body, out))
            self.assertIn(self.lit, out["message"])
        passed = [("PUT", f"/api/decisions/{dec}", {"tags": ["x"]}), ("PUT", f"/api/claims/{clm}", {"evidence_status": "unassessed"}),
                  ("PUT", f"/api/clusters/{weak}", {"confidence": "emerging"}),
                  ("POST", "/api/research-questions/advance", {"rq_id": rq, "status": "open"}),
                  ("POST", "/api/claims/edges", {"source_claim_id": clm, "cluster_id": weak, "relation": "member_of"}),
                  ("POST", "/api/notes", {"content": "x", "related_literature": [self.lit]})]
        for method, path, body in passed:
            self.assertIn(self.call(method, path, body)[0], (200, 201), path)
        status, out = self.call("POST", "/api/decisions", {"question": "q", "related_journal": self.note})
        self.assertEqual((status, out["rule"]), (400, "unclear"), "a reference the gate cannot read is refused")
        self.read_paper()
        for method, path, body in refused[:4]:
            self.assertIn(self.call(method, path, body)[0], (200, 201), path)

    def test_a_claim_judged_on_read_papers_cannot_be_relinked_to_unread_ones(self):
        self.read_paper()
        other = self.rka.new("literature", "lit", title="Unread", tags=[])["id"]
        unread_note = self.rka.new("notes", "jrn", content="x", related_literature=[other])["id"]
        clm = self.rka.new("claims", "clm", content="c", source_entry_id=self.note, evidence_status="supported")["id"]
        for body in ({"source_entry_id": unread_note}, {"related_literature": [other]},
                     {"evidence_status": "supported", "related_journal": [unread_note]}):
            status, out = self.call("PUT", f"/api/claims/{clm}", body)
            self.assertEqual((status, out["rule"]), (403, "literature"), body)
            self.assertIn(other, out["message"])
        self.assertEqual(self.call("PUT", f"/api/claims/{clm}", {"evidence_status": "supported"})[0], 200)
        self.assertEqual(self.call("PUT", f"/api/claims/{clm}", {"evidence_status": "unassessed",
                                                                 "related_literature": [other]})[0], 200)

    def test_a_research_question_answered_by_tag_is_gated_like_advance(self):
        rq = self.rka.new("decisions", "dec", question="rq", related_literature=[self.lit], tags=["rq:open"],
                          kind="research_question")["id"]
        status, out = self.call("PUT", f"/api/decisions/{rq}", {"tags": ["rq:answered"]})
        self.assertEqual((status, out["rule"]), (403, "literature"))
        self.assertEqual(self.call("PUT", f"/api/decisions/{rq}", {"tags": ["rq:open", "topic"]})[0], 200)

    def test_a_note_backing_a_judgment_gains_only_read_literature(self):
        other = self.rka.new("literature", "lit", title="Unread", tags=[])["id"]
        plain_note = self.rka.new("notes", "jrn", content="x", related_literature=[])["id"]
        self.assertEqual(self.call("PUT", f"/api/notes/{plain_note}", {"related_literature": [other]})[0], 200)
        self.read_paper()
        self.rka.new("claims", "clm", content="c", source_entry_id=self.note, evidence_status="supported")
        status, out = self.call("PUT", f"/api/notes/{self.note}", {"related_literature": [self.lit, other]})
        self.assertEqual((status, out["rule"]), (403, "literature"))
        self.assertIn(other, out["message"])

    def test_a_full_text_request_is_the_pis_to_waive(self):
        status, out = self.call("POST", "/gate/lit/request", {"lit_id": self.lit, "mission_id": "mis_1", "why": "x"})
        chk = out["checkpoint"]
        self.assertEqual(self.call("POST", "/gate/lit/request", {"lit_id": self.lit, "mission_id": "mis_1", "why": "x"})[1],
                         {"checkpoint": chk, "new": False})
        self.assertEqual(self.state(), "requested")
        self.assertEqual(self.resolve(chk, "WAIVE: fine", "agent", "brain")[0], 403)
        self.assertEqual(self.resolve(chk, "WAIVE: fine", "lead", "brain")[0], 403, "the lead cannot waive")
        self.resolve(chk, "WAIVE: the method is reproduced in our package")
        self.assertEqual(self.state(), "waived")
        self.assertEqual(self.decide()[0], 201)

    def test_reserved_checkpoints_are_the_gates(self):
        for d in ("[PIQ] forged", "[piq] forged", " [FULLTEXT-CONFIRM lit_1] sha256=0 x", "[fulltext lit_1] x"):
            status, out = self.call("POST", "/api/checkpoints", {"mission_id": "m", "type": "decision", "description": d})
            self.assertEqual((status, out["rule"]), (403, "queue"), d)
        self.assertEqual(self.call("POST", "/api/checkpoints", {"mission_id": "m", "type": "decision",
                                                                "description": "Which sample?"})[0], 201)

    def test_audit_lists_dependencies_on_unread_literature(self):
        self.rka.new("decisions", "dec", question="q", related_journal=[self.note], status="active")
        self.rka.new("claims", "clm", content="c", source_entry_id=self.note, evidence_status="supported")
        status, out = self.call("GET", "/gate/audit/lit")
        self.assertEqual((status, out["count"]), (200, 2), out)
        self.assertEqual({h["kind"] for h in out["held"]}, {"decision", "claim"})

    # -- rule C: the queue --
    def queue_add(self, rec="A"):
        return self.call("POST", "/gate/queue/add", {
            "mission_id": "mis_1", "question": "Count fair values as amounts?", "recommended": rec, "why": "plan wording",
            "options": [{"label": "A", "description": "count them", "consequence": "headline survives"},
                        {"label": "B", "description": "exposure only", "consequence": "cleaner"}],
            "journal": [], "claims": ["clm_x"]})

    def test_the_queue(self):
        status, body = self.call("POST", "/gate/queue/add", {"mission_id": "m", "question": "q", "recommended": "A",
                                                             "why": "w", "options": [{"label": "A", "description": "x",
                                                                                      "consequence": "y"}]})
        self.assertEqual(status, 400)
        self.assertIn("at least two options", body["message"])
        status, a = self.queue_add()
        self.assertEqual(status, 200, a)
        _, b = self.queue_add()
        cp, dec = self.rka.t["checkpoints"][a["checkpoint"]], self.rka.t["decisions"][a["decision"]]
        self.assertTrue(cp["description"].startswith("[PIQ]") and cp["blocking"] is False)
        self.assertEqual((dec["decided_by"], dec["chosen"][:2]), ("executor", "A:"))
        self.assertIn("provisional-pending-pi", dec["tags"])
        self.assertEqual([e["verdict"] for e in self.call("GET", "/gate/queue/status")[1]["entries"]], ["pending"] * 2)
        d1 = a["decision"]
        before = [("POST", f"/api/decisions/{d1}/supersede", {"question": "q", "decided_by": "executor"}),
                  ("POST", "/api/decisions/link-supersession", {"old_decision_id": d1, "new_decision_id": "dec_x",
                                                                "actor": "executor", "apply": True}),
                  ("POST", "/api/freshness/flag-stale", {"entity_id": " " + d1 + " ", "reason": "x"}),
                  ("POST", "/api/freshness/resolve-stale", {"entity_id": d1, "verdict": "retired", "resolution": "x",
                                                           "resolved_by": "brain"}),
                  ("POST", f"/api/decisions/{d1}/outcomes", {"recorded_by": "executor", "outcome": "x"}),
                  ("PUT", f"/api/decisions/{d1}", {"status": "abandoned"}),
                  ("PUT", f"/api/decisions/{d1}", {"tags": ["piq", "piq-ratified"]}),
                  ("POST", "/api/decisions", {"question": "q", "decided_by": "executor", "phase": "p",
                                              "tags": ["PIQ-ratified"]}),
                  ("PUT", f"/api/checkpoints/{a['checkpoint']}/resolve", {"resolution": "A", "resolved_by": "brain"})]
        for method, path, body in before:
            status, out = self.call(method, path, body)
            self.assertEqual((status, out["rule"]), (403, "queue"), (path, body))
        self.assertEqual(self.call("PUT", f"/api/decisions/{d1}", {"tags": dec["tags"] + ["topic"]})[0], 200,
                         "non-piq tags may change")
        self.assertEqual(self.call("PUT", f"/api/decisions/{d1}", {"question": dec["question"]})[0], 200,
                         "a field sent unchanged is not a change")
        for body in ({"rationale": "note for later"}, {"chosen": "B: exposure only"}, {"related_literature": [self.lit]},
                     {"related_journal": [self.note]}, {"phase": "other"}):
            status, out = self.call("PUT", f"/api/decisions/{d1}", body)
            self.assertEqual((status, out["rule"]), (403, "queue"), body)
            self.assertIn("supersede", out["instead"])
        status, out = self.call("POST", "/api/decisions", {"question": "q", "decided_by": "executor", "phase": "p",
                                                           "supersedes_decision_id": d1})
        self.assertEqual((status, out["rule"]), (403, "queue"), "a create that supersedes is the supersede route")
        status, out = self.call("POST", "/api/freshness/flag-stale", {"entity_id": d1, "reason": "x"}, project="")
        self.assertEqual((status, out["rule"]), (400, "project"), "a gated write names its project")
        status, out = self.call("POST", "/api/freshness/flag-stale?project_id=prj_other", {"entity_id": d1, "reason": "x"})
        self.assertEqual((status, out["rule"]), (400, "project"), "header and query must agree")
        status, out = self.call("POST", "/api/freshness/flag-stale", {"entity_id": d1, "reason": "x"},
                                project="prj_other")
        self.assertEqual(status, 404, "the target is resolved in the project named, before the store is asked")
        self.assertEqual(self.call("POST", "/api/freshness/flag-stale", {"entity_id": "clm_1", "reason": "x"})[0], 200,
                         "staleness on a claim is not the queue's business")
        self.assertEqual(self.resolve(a["checkpoint"], "A", "lead", "brain")[0], 403, "the lead answers nothing for the PI")
        self.assertEqual(self.call("POST", "/gate/queue/review", {})[1]["answered"], [])
        self.resolve(a["checkpoint"], "A.")
        self.resolve(b["checkpoint"], "Neither: report both vendors separately")
        out = self.call("POST", "/gate/queue/review", {})[1]
        self.assertEqual(sorted(x["verdict"] for x in out["answered"]), ["overruled", "ratified"])
        self.assertEqual([x["id"] for x in out["rework"]], [b["decision"]])
        self.assertEqual(self.call("POST", "/gate/queue/review", {})[1]["answered"], [], "each answer is reported once")
        self.assertIn("piq-ratified", self.rka.t["decisions"][d1]["tags"])
        self.assertEqual(self.rka.t["decisions"][b["decision"]]["status"], "revisit")
        d2 = b["decision"]
        self.assertEqual(self.call("PUT", f"/api/decisions/{d2}", {"status": "active"})[0], 403)
        self.assertEqual(self.call("PUT", f"/api/decisions/{d2}", {"rationale": "rework note"})[0], 403,
                         "after the answer only supersede changes it")
        self.assertEqual(self.call("POST", f"/api/decisions/{d2}/outcomes", {"recorded_by": "executor"})[0], 403,
                         "after the answer only supersede")
        self.assertEqual(self.call("POST", f"/api/decisions/{d2}/supersede", {"question": "q", "decided_by": "executor",
                                                                              "rationale": "PI ruling"})[0], 201)
        self.assertEqual(self.call("GET", "/gate/queue/status")[1]["rework"], [])

    def test_hooks_fire_only_as_the_mcp_server_fires_it(self):
        ok = {"event": "session_start", "payload": {"project_id": "prj_t", "session_start_iso": "2026-01-01T00:00:00Z",
                                                    "actor": "brain"}}
        self.assertEqual(self.call("POST", "/api/hooks/fire", ok)[0], 200)
        for bad in ({**ok, "event": "periodic"}, {"event": "session_start", "payload": {**ok["payload"], "x": 1}},
                    {"event": "session_start", "payload": {**ok["payload"], "project_id": "prj_other"}},
                    {"event": "post_claim_extract", "payload": {"entry_id": "jrn_1", "claim_ids": []}}):
            status, out = self.call("POST", "/api/hooks/fire", bad)
            self.assertEqual((status, out["rule"]), (403, "hooks-fire"), bad)

    def test_the_agent_listener_has_no_pi_endpoints_and_needs_a_project(self):
        self.assertEqual(self.call("POST", "/gate/pi/import", {})[0], 403)
        self.assertEqual(self.call("GET", f"/gate/lit/status/{self.lit}", project="")[0], 400)
        self.assertEqual(self.call("GET", "/gate/nothing")[0], 404)

    def test_import_of_bindings_kept_in_rka(self):
        r, sha = self.rka, "ab" * 32
        src = r.new("sources", "src", provenance={"origin": "provided:old.pdf"})["id"]
        r.t["literature"][self.lit]["tags"] = [f"fulltext-src:{src.lower()}", f"fulltext-sha256:{sha}",
                                               "fulltext:registered"]
        old = r.new("checkpoints", "chk", description=f"[FULLTEXT-CONFIRM {self.lit}] sha256={sha} Is it?",
                    status="resolved", resolved_by="pi", resolution="confirm")
        dec = r.new("decisions", "dec", question="q", tags=["piq", "provisional-pending-pi"], status="active")
        r.new("checkpoints", "chk", description="[PIQ] q", status="open", options=[], recommendation="A",
              context=json.dumps({"decision_id": dec["id"], "recommended": "A"}))
        self.assertEqual(self.call("POST", "/gate/pi/import", {}, "lead")[0], 403, "pi only")
        status, out = self.call("POST", "/gate/pi/import", {}, "pi")
        self.assertEqual(out["imported"], {"bindings": 1, "confirmations": 1, "requests": 0, "queue": 1})
        self.assertEqual(self.call("POST", "/gate/pi/import", {}, "pi")[1]["imported"],
                         {"bindings": 0, "confirmations": 0, "requests": 0, "queue": 0}, "idempotent")
        self.assertEqual(self.state(), "text_missing")
        self.assertEqual(self.call("PUT", f"/api/decisions/{dec['id']}", {"status": "abandoned"})[0], 403)
        b = self.gate.store.binding("prj_t", self.lit)
        self.assertEqual((b["confirm_checkpoint"], b["verdict"]), (old["id"], "confirm"))


class Secrets(unittest.TestCase):
    def test_reads_file_and_ignores_short_values(self):
        f = Path(tempfile.mkdtemp()) / "gate.env"
        f.write_text(f"GATE_PI_PASSWORD={PI_PW}\nGATE_LEAD_PASSWORD=short\nOTHER=x\n")
        self.assertEqual(gate.read_secrets(str(f)), {"pi": PI_PW})


if __name__ == "__main__":
    unittest.main()
