#!/usr/bin/env python3
"""Integration check of the gate on the real compose stack (project rka-aris). Not run by default.

  python3 workbench/scripts/gate_integration.py [--keep]

Starts the stack with `bin/workbench up`, then, from inside a workbench container
started the way agents are (`bin/workbench run`), uses a plain Python script and
curl, no hook and no tool wrapper, to show that RKA is reachable only through the
gate, that the PI listener is not reachable from the agents' network, and that the
gate refuses what it should: a decision resting on an unread paper, an agent's
answer to a full-text confirmation or a queued decision. From the host it acts as
the PI through the PI listener (confirms the file, answers the queue), and a second
script in the container sees the decision go through and `rka-aris queue review`
report the PI's answers. It writes a throwaway project into this workbench's RKA.
The stack is stopped at the end (`bin/workbench down`, data kept) unless --keep is
given. Needs the images from `bin/workbench build`.

On Docker Desktop a container reaches every port published on the host's loopback
through host.docker.internal. The script prints a WARNING (it does not fail) for any
unauthenticated RKA it finds there: the gate cannot protect another instance.
"""
import argparse
import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKBENCH = ROOT / "bin" / "workbench"
PI_PORT = int(os.environ.get("WORKBENCH_GATE_PORT", "9741"))
SECRETS = Path(os.environ.get("WORKBENCH_GATE_SECRETS", Path.home() / ".config/rka-aris/gate.env"))

# Runs inside the workbench container. Prints one JSON object.
PROBE = r'''
import base64, json, os, socket, subprocess, time, urllib.request, urllib.error
out = {}
ABSTRACT = "We study whether sparse attention keeps accuracy on long documents."
BODY = ["Section 3 describes the selection rule: for each query we keep the sixty-four keys with the largest scores.",
        "On the retrieval task the sparse model reaches 60.4 percent against 61.2 percent for the dense baseline."]
FILLER = " ".join(f"Paragraph {i} discusses implementation details and hyperparameters at length." for i in range(80))
PAPER = f"Sparse Attention for Long Documents\n\nAbstract\n{ABSTRACT}\n\n1 Introduction\n{FILLER}\n\n{BODY[0]}\n\n{BODY[1]}\n"

def connect(host, port):
    try:
        socket.create_connection((host, port), 3).close()
        return "connected"
    except socket.gaierror:
        return "does not resolve"
    except OSError as exc:
        return "refused: " + exc.__class__.__name__

def http(method, url, body=None, project=None, timeout=10):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if project:
        req.add_header("X-RKA-Project", project)
    def parse(raw):
        try:
            return json.loads(raw or b"null")
        except ValueError:
            return None
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, parse(r.read())
    except urllib.error.HTTPError as e:
        return e.code, parse(e.read())
    except (OSError, ValueError) as e:
        return None, e.__class__.__name__

def curl(*args):
    p = subprocess.run(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "5", *args],
                       capture_output=True, text=True)
    return {"exit": p.returncode, "http": p.stdout}

G = os.environ["RKA_API_URL"]
out["RKA_API_URL"] = G
out["rka:9712"] = connect("rka", 9712)
out["curl rka:9712"] = curl("http://rka:9712/api/health")
for port in (9740, 9741):
    s, b = http("GET", f"http://host.docker.internal:{port}/api/health")
    out[f"host.docker.internal:{port} /api/health"] = s
out["gate:9741"] = connect("gate", 9741)
out["gate-pi:9741"] = connect("gate-pi", 9741)
open_rka = []
for port in range(9700, 9800):
    if port == 9741:
        continue
    s, b = http("GET", f"http://host.docker.internal:{port}/api/health", timeout=2)
    if s == 200 and isinstance(b, dict) and "version" in b:
        open_rka.append(port)
out["unauthenticated RKA on host ports"] = open_rka
out["gate secrets visible"] = os.path.exists("/run/secrets") or any(k.startswith("GATE_") for k in os.environ)
out["audit log visible"] = os.path.exists("/var/log/gate")
out["gate read"] = http("GET", G + "/api/health")[0]
s, b = http("POST", G + "/api/projects", {"name": f"gate integration check {time.time_ns()}"})
out["create project"] = s
project = b.get("id") if isinstance(b, dict) else None
s, b = http("POST", G + "/api/claims", {"content": "x"}, project)
out["unlisted POST /api/claims"] = [s, b.get("rule")]
s, b = http("POST", G + "/api/decisions", {"question": "q?", "chosen": "a", "decided_by": "pi",
                                            "phase": "design", "related_journal": ["jrn_x"]}, project)
out["decision with decided_by pi"] = [s, b.get("rule")]
s, b = http("PUT", G + "/api/decisions/dec_x/pi_selection", {"selected_option_id": "o"}, project)
out["forbidden pi_selection"] = [s, b.get("rule")]
s, b = http("POST", G + "/api/notes", {"content": "gate integration: an allowed write", "source": "executor"},
            project)
out["allowed POST /api/notes"] = [s, (b or {}).get("id", "")[:4]]
out["curl unlisted"] = curl("-X", "POST", "-H", "Content-Type: application/json", "-H", f"X-RKA-Project: {project}",
                            "-d", '{"content": "x"}', G + "/api/claims")
out["curl decided_by pi"] = curl("-X", "POST", "-H", "Content-Type: application/json", "-H",
                                 f"X-RKA-Project: {project}", "-d",
                                 '{"question": "q?", "chosen": "a", "decided_by": "PI", "phase": "design"}',
                                 G + "/api/decisions")
out["curl allowed note"] = curl("-X", "POST", "-H", "Content-Type: application/json", "-H",
                                f"X-RKA-Project: {project}", "-d",
                                '{"content": "gate integration: curl", "source": "executor"}', G + "/api/notes")
out["project"] = project

# -- the full-text rule, as a plain script would meet it -------------------------------
def b(s_b):
    return s_b[1] if isinstance(s_b[1], dict) else {}
s, d = http("POST", G + "/api/decisions", {"question": "seed", "chosen": "go", "decided_by": "brain", "phase": "design"},
            project)
s, m = http("POST", G + "/api/missions", {"objective": "integration", "phase": "design",
                                          "motivated_by_decision": d["id"]}, project)
out["mission"] = m["id"]
s, lit = http("POST", G + "/api/literature", {"title": "Sparse Attention for Long Documents", "added_by": "executor",
                                              "abstract": ABSTRACT}, project)
out["lit"] = lit["id"]
s, note = http("POST", G + "/api/notes", {"content": "our design follows it", "source": "brain",
                                          "related_literature": [lit["id"]]}, project)
out["note"] = note["id"]
DECISION = {"question": "Adopt sparse attention?", "chosen": "yes", "decided_by": "brain", "phase": "design",
            "related_journal": [note["id"]]}
s, r = http("POST", G + "/api/decisions", DECISION, project)
out["decision on an unread paper"] = [s, r.get("rule")]
s, r = http("POST", G + "/gate/lit/register", {"lit_id": lit["id"], "mission_id": m["id"], "filename": "paper.txt",
                                               "file_base64": base64.b64encode(PAPER.encode()).decode()}, project)
out["register a supplied file"] = [s, (r.get("standing") or {}).get("state")]
out["confirmation"] = r.get("checkpoint")
s, r = http("PUT", G + f"/api/checkpoints/{out['confirmation']}/resolve",
            {"resolution": "confirm: it is the paper", "resolved_by": "brain"}, project)
out["agent resolves the confirmation"] = [s, r.get("rule")]
s, r = http("PUT", G + f"/api/checkpoints/{out['confirmation']}/resolve",
            {"resolution": "confirm: it is the paper", "resolved_by": "pi"}, project)
out["agent resolves it as pi"] = [s, r.get("rule")]
s, r = http("POST", G + "/api/literature/process-paper", {"lit_id": lit["id"], "annotations": [
    {"passage": p, "claim_type": "evidence"} for p in BODY]}, project)
out["quotes recorded"] = s

# -- the queue, through rka-aris ------------------------------------------------------
import pathlib, tempfile
work = pathlib.Path(tempfile.mkdtemp())
(work / ".aris").mkdir()
(work / ".aris/rka.json").write_text(json.dumps({"api_url": G, "project_id": project, "mission": m["id"]}))
def rka_aris(*args):
    p = subprocess.run(["rka-aris", *args], cwd=work, capture_output=True, text=True)
    return p.stdout + p.stderr
queued = []
for rec in ("A", "B"):
    o = rka_aris("queue", "add", "--question", f"Which sample, case {rec}?", "--option", "A::narrow::cleaner",
                 "--option", "B::wide::more power", "--recommend", rec, "--why", "the plan says so")
    queued.append(o.split("queued for the PI as ")[1].split(";")[0] if "queued for the PI as " in o else o)
out["queued"] = queued
s, r = http("PUT", G + f"/api/checkpoints/{queued[0]}/resolve", {"resolution": "A", "resolved_by": "brain"}, project)
out["agent answers a queued decision"] = [s, r.get("rule")]
out["workdir"] = str(work)
print("PROBE " + json.dumps(out))
'''

# Runs inside the workbench after the PI acted on the host. Prints one JSON object.
AFTER = r'''
import json, os, subprocess, urllib.request, urllib.error
G, project, note, lit, work = os.environ["RKA_API_URL"], {project!r}, {note!r}, {lit!r}, {work!r}
def http(method, url, body=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    req.add_header("X-RKA-Project", project)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")
out = {{}}
out["status"] = http("GET", G + f"/gate/lit/status/{{lit}}")[1]["state"]
s, r = http("POST", G + "/api/decisions", {{"question": "Adopt sparse attention?", "chosen": "yes", "decided_by": "brain",
                                             "phase": "design", "related_journal": [note]}})
out["decision after the PI confirmed"] = s
os.makedirs(work + "/.aris", exist_ok=True)   # a fresh container: the first one's /tmp is gone
open(work + "/.aris/rka.json", "w").write(json.dumps({{"api_url": G, "project_id": project}}))
p = subprocess.run(["rka-aris", "queue", "review"], cwd=work, capture_output=True, text=True)
out["queue review"] = p.stdout + p.stderr
print("AFTER " + json.dumps(out))
'''


def run(*cmd, **kw):
    return subprocess.run(list(map(str, cmd)), text=True, **kw)


def pi_request(method, path, user=None, password=None, body=None, project=None):  # noqa: PLR0913
    req = urllib.request.Request(f"http://127.0.0.1:{PI_PORT}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if user:
        req.add_header("Authorization", "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode())
    if project:
        req.add_header("X-RKA-Project", project)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="leave the stack running")
    keep = ap.parse_args().keep
    checks = []

    def check(label, ok, got):
        checks.append(bool(ok))
        print(f"{'ok  ' if ok else 'FAIL'}  {label}: {got}")

    run(WORKBENCH, "up", check=True)
    for _ in range(60):
        state = run("docker", "inspect", "-f", "{{.State.Health.Status}}", "rka-aris-gate-1",
                    capture_output=True).stdout.strip()
        if state == "healthy":
            break
        time.sleep(2)
    print(f"gate container: {state}")
    ports = run("docker", "ps", "--filter", "label=com.docker.compose.project=rka-aris", "--format",
                "{{.Names}} {{.Ports}}", capture_output=True).stdout
    print(ports.strip())
    check("RKA publishes no host port", all("->" not in l for l in ports.splitlines() if l.startswith("rka-aris-rka")),
          "see above")
    nets = run("docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", "rka-aris-rka-1",
               capture_output=True).stdout
    check("rka is on core only", sorted(json.loads(nets)) == ["rka-aris_core"], sorted(json.loads(nets)))

    p = run(WORKBENCH, "run", "python3", "-", input=PROBE, capture_output=True)
    line = next((l for l in p.stdout.splitlines() if l.startswith("PROBE ")), None)
    if not line:
        sys.exit(f"probe failed:\n{p.stdout}\n{p.stderr}")
    r = json.loads(line[6:])
    print("--- from inside a workbench container (python3 and curl)")
    check("RKA_API_URL is the gate", r["RKA_API_URL"] == "http://gate:9712", r["RKA_API_URL"])
    check("rka:9712 does not resolve", r["rka:9712"] == "does not resolve", r["rka:9712"])
    check("curl rka:9712 fails", r["curl rka:9712"]["exit"] != 0, r["curl rka:9712"])
    for port in (9740, 9741):
        k = f"host.docker.internal:{port} /api/health"
        check(f"host.docker.internal:{port} does not reach RKA", r[k] != 200, r[k])
    check("no gate secrets or audit log in the container",
          not r["gate secrets visible"] and not r["audit log visible"], [r["gate secrets visible"], r["audit log visible"]])
    check("read through the gate", r["gate read"] == 200, r["gate read"])
    check("project created through the gate", r["create project"] == 200 and r["project"], r["create project"])
    check("unlisted route refused", r["unlisted POST /api/claims"] == [403, "default-deny"], r["unlisted POST /api/claims"])
    check("decided_by pi refused", r["decision with decided_by pi"] == [403, "identity"], r["decision with decided_by pi"])
    check("forbidden route refused", r["forbidden pi_selection"] == [403, "forbidden"], r["forbidden pi_selection"])
    check("allowed write succeeds", r["allowed POST /api/notes"][0] in (200, 201), r["allowed POST /api/notes"])
    check("curl: unlisted refused", r["curl unlisted"]["http"] == "403", r["curl unlisted"])
    check("curl: decided_by PI refused", r["curl decided_by pi"]["http"] == "403", r["curl decided_by pi"])
    check("curl: allowed write succeeds", r["curl allowed note"]["http"] in ("200", "201"), r["curl allowed note"])
    check("gate:9741 does not connect from the workbench", r["gate:9741"] != "connected", r["gate:9741"])
    check("gate-pi does not resolve from the workbench", r["gate-pi:9741"] == "does not resolve", r["gate-pi:9741"])
    for port in r["unauthenticated RKA on host ports"]:
        print(f"WARNING  an unauthenticated RKA answers on the host's port {port}, and the workbench reaches it "
              "through host.docker.internal. The gate cannot protect it: stop it, or disable host access for the "
              "workbench network (see gate/DESIGN.md, Known limits).")
    check("decision on an unread paper refused", r["decision on an unread paper"] == [403, "literature"],
          r["decision on an unread paper"])
    check("a supplied file registers as unconfirmed", r["register a supplied file"] == [200, "unconfirmed"],
          r["register a supplied file"])
    check("the agent cannot resolve the confirmation", r["agent resolves the confirmation"] == [403, "queue"],
          r["agent resolves the confirmation"])
    check("nor as pi", r["agent resolves it as pi"] == [403, "identity"], r["agent resolves it as pi"])
    check("queue add through rka-aris", all(q.startswith("chk_") for q in r["queued"]), r["queued"])
    check("the agent cannot answer a queued decision", r["agent answers a queued decision"] == [403, "queue"],
          r["agent answers a queued decision"])

    print("--- from the host")
    pw = dict(l.split("=", 1) for l in SECRETS.read_text().split())
    project = r["project"]
    check("PI listener without password", pi_request("GET", "/api/health") == 401, 401)
    check("PI listener, wrong password", pi_request("GET", "/api/health", "pi", "wrong") == 401, 401)
    s = pi_request("GET", "/api/health", "pi", pw["GATE_PI_PASSWORD"])
    check("PI listener with password", s == 200, s)
    s = pi_request("GET", "/", "pi", pw["GATE_PI_PASSWORD"])
    check("web UI through the PI listener", s == 200, s)
    s = pi_request("POST", "/api/notes", "pi", pw["GATE_PI_PASSWORD"],
                   {"content": "the PI's note", "source": "pi", "capture_mode": "raw_capture"}, project)
    check("pi writes as pi", s in (200, 201), s)
    s = pi_request("POST", "/api/notes", "lead", pw["GATE_LEAD_PASSWORD"],
                   {"content": "x", "source": "pi", "capture_mode": "raw_capture"}, project)
    check("lead cannot write as pi", s == 403, s)
    s = pi_request("POST", "/gate/pi/transcribe", "lead", pw["GATE_LEAD_PASSWORD"],
                   {"content": "Keep the narrow sample."}, project)
    check("lead transcribes the PI's words", s in (200, 201), s)
    s = pi_request("PUT", f"/api/checkpoints/{r['confirmation']}/resolve", "lead", pw["GATE_LEAD_PASSWORD"],
                   {"resolution": "confirm", "resolved_by": "brain"}, project)
    check("lead cannot confirm for the PI", s == 403, s)
    s = pi_request("PUT", f"/api/checkpoints/{r['confirmation']}/resolve", "pi", pw["GATE_PI_PASSWORD"],
                   {"resolution": "confirm: it is the paper", "resolved_by": "pi"}, project)
    check("the PI confirms the file", s == 200, s)
    for chk, answer in zip(r["queued"], ("A", "Neither: use both samples and report each")):
        s = pi_request("PUT", f"/api/checkpoints/{chk}/resolve", "pi", pw["GATE_PI_PASSWORD"],
                       {"resolution": answer, "resolved_by": "pi"}, project)
        check(f"the PI answers {chk}", s == 200, s)

    print("--- back inside the workbench")
    after = AFTER.format(project=project, note=r["note"], lit=r["lit"], work=r["workdir"])
    p = run(WORKBENCH, "run", "python3", "-", input=after, capture_output=True)
    line = next((l for l in p.stdout.splitlines() if l.startswith("AFTER ")), None)
    if not line:
        sys.exit(f"second probe failed:\n{p.stdout}\n{p.stderr}")
    a = json.loads(line[6:])
    check("the paper is read once the PI confirmed", a["status"] == "read", a["status"])
    check("the decision now goes through", a["decision after the PI confirmed"] in (200, 201),
          a["decision after the PI confirmed"])
    check("queue review shows ratified and overruled",
          "RATIFIED" in a["queue review"] and "OVERRULED" in a["queue review"], a["queue review"].strip()[-160:])
    gate_secret = run("docker", "exec", "rka-aris-gate-1", "test", "-e", "/run/secrets/gate_secrets").returncode
    check("the agent-facing gate holds no PI password", gate_secret != 0, gate_secret)
    nets = run("docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", "rka-aris-gate-pi-1",
               capture_output=True).stdout
    check("gate-pi is on core only", sorted(json.loads(nets)) == ["rka-aris_core"], sorted(json.loads(nets)))

    audit = run("docker", "exec", "rka-aris-gate-1", "tail", "-n", "16", "/var/log/gate/audit.jsonl",
                capture_output=True).stdout
    print("--- last audit lines")
    print(audit.strip())
    check("no password in the audit log", all(v not in audit for v in pw.values()), "checked")
    if not keep:
        run(WORKBENCH, "down", check=True)
    print(f"GATE INTEGRATION {'PASS' if all(checks) else 'FAIL'}  ({sum(checks)}/{len(checks)})")
    sys.exit(0 if all(checks) else 1)


if __name__ == "__main__":
    main()
