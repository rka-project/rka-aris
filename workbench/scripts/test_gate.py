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

    def test_bad_tables_do_not_load(self):
        tmp = Path(tempfile.mkdtemp())
        for routes in ([{"method": "POST", "path": "/a", "rule": "allow"}],
                       [{"method": "GET", "path": "/a", "rule": "pending-gate"}],
                       [{"method": "POST", "path": "/a", "rule": "forbidden"}],
                       [{"method": "POST", "path": "/a", "rule": "pending-gate"}] * 2):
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
                          "rule": "pending-gate", "status": 200})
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
                          ("observe", "allow", "pending-gate")])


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


class Secrets(unittest.TestCase):
    def test_reads_file_and_ignores_short_values(self):
        f = Path(tempfile.mkdtemp()) / "gate.env"
        f.write_text(f"GATE_PI_PASSWORD={PI_PW}\nGATE_LEAD_PASSWORD=short\nOTHER=x\n")
        self.assertEqual(gate.read_secrets(str(f)), {"pi": PI_PW})


if __name__ == "__main__":
    unittest.main()
