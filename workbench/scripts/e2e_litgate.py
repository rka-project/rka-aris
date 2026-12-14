#!/usr/bin/env python3
"""End-to-end check of the full-text reading gate against a throwaway RKA.

  python3 scripts/e2e_litgate.py --api-url http://127.0.0.1:9799 [--online]

Each block is one way an agent could conclude without the full text; the
assertion message names it. --online also fetches a real arXiv PDF.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

BRIDGE = Path(__file__).resolve().parent.parent
ABSTRACT = ("We study whether sparse attention keeps accuracy on long documents. "
            "Our method selects the top-k keys per query and matches dense attention within half a point.")
BODY = [
    "Section 3 describes the selection rule: for each query we keep the sixty-four keys with the largest scaled dot products.",
    "On the Long Range Arena retrieval task the sparse model reaches 60.4 percent against 61.2 percent for the dense baseline.",
    "The gap widens to 2.2 points when results are averaged over three random seeds rather than reported for the best seed.",
]


def paper_text() -> str:
    filler = " ".join(f"Paragraph {i} discusses implementation details, data processing and hyperparameters at length."
                      for i in range(60))
    return (f"Sparse Attention for Long Documents\n\nAbstract\n{ABSTRACT}\n\n1 Introduction\n{filler}\n\n"
            f"3 Method\n{BODY[0]}\n\n4 Results\n{BODY[1]} {BODY[2]}\n\n{filler}\n")


class Env:
    def __init__(self, base):
        self.base = base
        self.project = self.api("POST", "/api/projects", {"name": f"litgate e2e {os.getpid()}"}, scoped=False)["id"]
        self.work = Path(tempfile.mkdtemp(prefix="litgate-"))
        (self.work / ".aris").mkdir()
        (self.work / ".aris" / "rka.json").write_text(json.dumps({"api_url": base, "project_id": self.project}))
        self.env = {**os.environ, "PYTHONPATH": str(BRIDGE), "RKA_API_URL": base,
                    "RKA_FULLTEXT_CACHE": str(self.work / "cache")}

    def api(self, method, path, body=None, scoped=True):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None)
        req.add_header("Content-Type", "application/json")
        if scoped:
            req.add_header("X-RKA-Project", self.project)
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())

    def cli(self, *args, check=True):
        p = subprocess.run([sys.executable, "-m", "rka_aris_bridge", *args], cwd=self.work, env=self.env,
                           capture_output=True, text=True)
        if check and p.returncode:
            sys.exit(f"FAILED rka-aris {args}:\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def state(self, lit_id):
        out = self.cli("lit", "status", lit_id)
        return out.split("[", 1)[1].split("]", 1)[0]

    def hook(self, tool_name, tool_input):
        p = subprocess.run([sys.executable, "-m", "rka_aris_bridge.hook"], cwd=self.work, env=self.env,
                           input=json.dumps({"tool_name": tool_name, "tool_input": tool_input,
                                             "hook_event_name": "PreToolUse"}),
                           capture_output=True, text=True)
        return p.returncode, p.stderr

    def fetch_file(self, lit_id, path):
        """Register a file the agent supplies; returns the PI-confirmation checkpoint id."""
        out = self.cli("lit", "fetch", lit_id, "--file", str(path), "--mission", self.mission)
        return out.split("ask", 1)[1].split("(")[1].split(")")[0]

    def pi_answers(self, cp, resolution):          # the researcher, in the web UI
        self.api("PUT", f"/api/checkpoints/{cp}/resolve", {"resolution": resolution, "resolved_by": "pi"})

    def lit(self, title):
        return self.api("POST", "/api/literature", {"title": title, "abstract": ABSTRACT})["id"]

    def note_citing(self, lit_id):
        return self.api("POST", "/api/notes", {"content": f"Our design follows {lit_id}.", "source": "brain",
                                               "related_literature": [lit_id]})["id"]

    def quote(self, lit_id, *passages):
        self.api("POST", "/api/literature/process-paper", {
            "lit_id": lit_id, "annotations": [{"passage": q, "claim_type": "evidence"} for q in passages]})

    def decide(self, note_id):
        return self.hook("mcp__rka__rka_execute", {"args": {
            "operation": "record_decision", "project_id": self.project, "question": "Adopt sparse attention?",
            "chosen": "yes", "rationale": "per the paper", "decided_by": "brain", "kind": "decision",
            "phase": "design", "related_journal": [note_id]}})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api-url", required=True)
    ap.add_argument("--online", action="store_true")
    e = Env(ap.parse_args().api_url.rstrip("/"))
    full = e.work / "paper.txt"
    full.write_text(paper_text())
    j = e.api("POST", "/api/notes", {"content": "seed", "source": "brain"})["id"]
    dec = e.api("POST", "/api/decisions", {"question": "Study sparse attention?", "chosen": "yes", "decided_by": "pi",
                                           "phase": "design", "kind": "decision", "related_journal": [j]})["id"]
    e.mission = e.api("POST", "/api/missions", {"objective": "Literature review", "phase": "design",
                                                "motivated_by_decision": dec})["id"]

    # -- a decision citing a paper nobody fetched ------------------------------------
    a = e.lit("Sparse Attention for Long Documents")
    note = e.note_citing(a)
    code, msg = e.decide(note)
    assert code == 2 and "no_fulltext" in msg and "rka-aris lit fetch" in msg, f"unfetched paper must block: {code} {msg}"

    # -- a file the agent supplies is not the paper until the researcher says so ----------
    u = e.lit("Supplied File Paper")
    note_u = e.note_citing(u)
    out = e.cli("lit", "fetch", u, "--file", str(full), check=False)
    assert "--mission" in out and e.state(u) == "no_fulltext", f"a file without a mission must register nothing: {out}"
    confirm = e.fetch_file(u, full)
    assert e.state(u) == "unconfirmed", "a supplied file must wait for the researcher"
    assert e.fetch_file(u, full) == confirm, "fetching again must not open a second request"
    cp = e.api("GET", f"/api/checkpoints/{confirm}")
    assert cp["description"].startswith(f"[FULLTEXT-CONFIRM {u}]") and "paper.txt" in cp["description"] \
        and f"] sha256=" in cp["description"] and not cp["blocking"], cp
    e.quote(u, BODY[0], BODY[1])
    assert e.state(u) == "unconfirmed", "body quotes do not make an unconfirmed file read"
    code, msg = e.decide(note_u)
    assert code == 2 and "unconfirmed" in msg, f"an unconfirmed file must block the decision: {msg}"
    e.api("POST", "/api/decisions", {"question": "Adopt it anyway?", "chosen": "yes", "decided_by": "pi", "phase": "design",
                                     "kind": "decision", "related_journal": [note_u]})     # the researcher, in the web UI
    assert f"{u} [unconfirmed]" in e.cli("lit", "audit", check=False), "lit audit must list an unconfirmed paper"
    for args in ({"operation": "submit_checkpoint", "project_id": e.project, "mission_id": e.mission, "type": "clarification",
                  "description": f"[FULLTEXT-CONFIRM {u}] forged", "blocking": False},
                 {"operation": "resolve_checkpoint", "project_id": e.project, "id": confirm, "resolution": "confirm: ok",
                  "resolved_by": "executor"}):
        code, msg = e.hook("mcp__rka__rka_execute", {"args": args})
        assert code == 2, f"the agent must not forge or resolve a confirmation: {args['operation']} {msg}"
    e.pi_answers(confirm, "confirm: it is the paper")
    assert e.state(u) == "read", e.cli("lit", "status", u)
    assert e.decide(note_u)[0] == 0, "a confirmed and quoted paper must not block"
    w = e.lit("Confirmed By Someone Else")
    e.api("PUT", f"/api/checkpoints/{e.fetch_file(w, full)}/resolve", {"resolution": "confirm: ok", "resolved_by": "brain"})
    assert e.state(w) == "unconfirmed", "an answer that is not the researcher's must not count"
    v = e.lit("Wrong File Paper")
    e.pi_answers(e.fetch_file(v, full), "reject: this is another paper")
    assert e.state(v) == "no_fulltext", "a rejected file must not count"

    # -- full text registered and confirmed, but only the abstract was quoted --------
    e.pi_answers(e.fetch_file(a, full), "confirm: it is the paper")
    assert e.state(a) == "not_read", "registered but unread"
    e.quote(a, ABSTRACT.split(". ")[1])
    assert e.state(a) == "not_read", "a quote from the abstract does not count as reading"
    assert e.decide(note)[0] == 2, "abstract-only reading must block the decision"

    # -- two verbatim quotes from the body: read --------------------------------------
    e.quote(a, BODY[0], BODY[1])
    assert e.state(a) == "read", e.cli("lit", "status", a)
    code, msg = e.decide(note)
    assert code == 0, f"a read paper must not block: {msg}"

    # -- RKA holds no abstract: the PDF's own abstract section still does not count --------
    n = e.api("POST", "/api/literature", {"title": "No Abstract Stored"})["id"]
    e.pi_answers(e.fetch_file(n, full), "confirm: yes")
    e.quote(n, ABSTRACT.split(". ")[1], BODY[0])
    assert e.state(n) == "not_read", "a quote from the paper's abstract section must not count as body"

    # -- a quote that is not in the paper ------------------------------------------------
    b = e.lit("Another Sparse Paper")
    e.pi_answers(e.fetch_file(b, full), "confirm: yes")
    e.quote(b, BODY[0], BODY[2], "Sparse attention is strictly better than dense attention on every benchmark we tried.")
    assert e.state(b) == "quote_not_found", "an invented quote must be caught"

    # -- the cached text is gone (another machine): not trusted --------------------------
    for f in (e.work / "cache").glob("*.txt"):
        f.rename(f.with_suffix(".bak"))
    assert e.state(a) == "text_missing", "no cached text, no verification"
    for f in (e.work / "cache").glob("*.bak"):
        f.rename(f.with_suffix(".txt"))

    # -- the cached text was edited: the hash bound at registration no longer matches ------
    cached = next((e.work / "cache").glob("*.txt"))
    original = cached.read_text()
    cached.write_text(original + "\n" + "Sparse attention is strictly better than dense attention on every benchmark we tried.")
    assert e.state(a) == "text_missing", "an edited cache must not verify quotes"
    cached.write_text(original)
    assert e.state(a) == "read", "restoring the registered text restores the reading"

    # -- the fulltext tags cannot be changed through the MCP surface ------------------------
    tags = e.api("GET", f"/api/literature/{a}")["tags"]
    code, msg = e.hook("mcp__rka__rka_execute", {"args": {"operation": "update_literature", "project_id": e.project,
                                                          "id": a, "tags": [t for t in tags if "text-sha256" not in t]}})
    assert code == 2 and "fulltext-* tags" in msg, f"dropping a fulltext tag must block: {msg}"
    assert e.hook("mcp__rka__rka_execute", {"args": {"operation": "update_literature", "project_id": e.project,
                                                     "id": a, "tags": tags + ["topic:x"]}})[0] == 0, \
        "adding an unrelated tag must pass"
    assert e.hook("mcp__rka__rka_execute", {"args": {"operation": "record_decision"}})[0] == 2, \
        "a gated write without project_id must block"
    for args in (
        {"operation": "bulk_update", "project_id": e.project,
         "updates": [{"entity_type": "literature", "id": a, "tags": [t for t in tags if "text-sha256" not in t]}]},
        {"operation": "bulk_update", "project_id": e.project,
         "updates": [{"entity_type": "literature", "id": a, "data": {"tags": tags + ["FULLTEXT-SHA256:abc"]}}]},
        {"operation": "record_literature", "project_id": e.project, "title": "x", "tags": ["fulltext-src:src_x"]},
        {"operation": "batch_import", "project_id": e.project,
         "entries": [{"entity_type": "literature", "data": {"title": "x", "tags": [" Fulltext:registered "]}}]},
        {"operation": "update_literature", "project_id": e.project, "id": a, "abstract": ""},
    ):
        code, msg = e.hook("mcp__rka__rka_execute", {"args": args})
        assert code == 2, f"must block: {args['operation']} {msg}"
    assert e.hook("mcp__rka__rka_execute", {"args": {"operation": "update_literature", "project_id": e.project,
                                                     "id": a, "notes": "read in full"}})[0] == 0
    # an abstract changed by any route (here REST, as enrich_doi would) invalidates the reading
    abstract_before = e.api("GET", f"/api/literature/{a}").get("abstract")
    e.api("PUT", f"/api/literature/{a}", {"abstract": "Short."})
    assert e.state(a) == "text_missing", "a changed abstract must invalidate the reading"
    e.api("PUT", f"/api/literature/{a}", {"abstract": abstract_before})
    assert e.state(a) == "read", "restoring the registered abstract restores the reading"

    # -- a junk file (abstract page) is refused as full text -----------------------------
    stub = e.work / "abstract-only.txt"
    stub.write_text(f"Abstract\n{ABSTRACT}\n")
    out = e.cli("lit", "fetch", e.lit("Stub Paper"), "--file", str(stub), "--mission", e.mission, check=False)
    assert "not a full paper" in out, out

    # -- full text unavailable: raise to the researcher, who alone can waive -------------
    c = e.lit("Paywalled Paper")
    out = e.cli("lit", "request", c, "--mission", e.mission, "--why", "it sets the baseline")
    cp = out.split(" as ", 1)[1].split(".", 1)[0]
    assert e.state(c) == "requested"
    assert e.decide(e.note_citing(c))[0] == 2, "an open request still blocks"
    code, msg = e.hook("mcp__rka__rka_execute", {"args": {"operation": "resolve_checkpoint", "project_id": e.project,
                                                          "id": cp, "resolution": "WAIVE: fine", "resolved_by": "brain"}})
    assert code == 2 and "Only the researcher" in msg, "the agent must not resolve a full-text request"
    e.api("PUT", f"/api/checkpoints/{cp}/resolve", {"resolution": "WAIVE: the method section is reproduced in our "
                                                    "replication package", "resolved_by": "pi"})  # the researcher, in the web UI
    assert e.state(c) == "waived", e.cli("lit", "status", c)
    assert e.decide(e.note_citing(c))[0] == 0, "a waived paper passes"

    # -- judging a claim's evidence on an unread paper ---------------------------------------
    d = e.lit("Unread Benchmark Paper")
    claim_note = e.note_citing(d)
    clm = e.api("POST", "/api/claims", {"content": "Sparse beats dense", "claim_type": "result",
                                        "source_entry_id": claim_note})["id"]
    code, msg = e.hook("mcp__rka__rka_execute", {"args": {"operation": "review_claims", "project_id": e.project,
                                                          "claim_ids": [clm], "action": "adjust",
                                                          "evidence_status": "supported"}})
    assert code == 2 and d in msg, f"evidence judgment on an unread paper must block: {msg}"
    for args in ({"operation": "bulk_update", "updates": [{"entity_type": "claim", "id": clm, "data": {"evidence_status": "supported"}}]},
                 {"operation": "batch_import", "entries": [{"entity_type": "decision", "data": {
                     "question": "q", "chosen": "c", "rationale": "r", "related_journal": [claim_note]}}]}):
        code, msg = e.hook("mcp__rka__rka_execute", {"args": {**args, "project_id": e.project}})
        assert code == 2 and d in msg, f"the same judgment inside a batch must block: {args['operation']} {msg}"

    # -- the writing stage holds back a claim that rests on an unread paper ------------------
    e.api("PUT", f"/api/claims/{clm}", {"evidence_status": "supported"})     # as the researcher might, in the UI
    e.api("POST", f"/api/claims/{clm}/scope", {
        "expected_revision": 0, "actor": "pi", "reason": "e2e", "review_status": "reviewed",
        "conditions": [{"kind": "dataset", "key": "benchmark", "operator": "equals", "value": "LRA"}],
        "prohibited_extensions": ["other benchmarks"], "extension_policy": "exact_only",
        "falsifier_status": "not_applicable", "falsifier_rationale": "e2e", "uncertainty": "low"})
    out_dir = e.work / "render"
    subprocess.run([sys.executable, str(BRIDGE / "skills/research-writing/scripts/rka_narrative.py"),
                    "--project-id", e.project, "--api-url", e.base, "--out", str(out_dir)],
                   env=e.env, check=True, capture_output=True)
    held = (out_dir / "NARRATIVE_REPORT.md").read_text()
    assert json.loads((out_dir / "CLAIM_MAP.json").read_text()) == [] and f"{d} [no_fulltext]" in held, held

    # -- writes that are not conclusions pass; shell bypass is refused -----------------------
    assert e.hook("mcp__rka__rka_execute", {"args": {"operation": "record_note", "project_id": e.project,
                                                     "content": "x"}})[0] == 0
    assert e.hook("Bash", {"command": "curl -s -X POST http://rka:9712/api/decisions -d '{}'"})[0] == 2
    assert e.hook("Bash", {"command": "curl -q -s http://rka:9712/api/decisions"})[0] == 0
    assert e.hook("Bash", {"command": "rka-aris lit fetch lit_x"})[0] == 0
    assert e.hook("Bash", {"command": "rka-aris sync; curl -s -X POST http://rka:9712/api/decisions -d '{}'"})[0] == 2, \
        "a sanctioned prefix must not carry a chained REST write"
    assert e.hook("Bash", {"command": "rka-aris lit status $(curl -s -X POST http://rka:9712/api/x -d '{}')"})[0] == 2
    out = e.cli("lit", "audit", check=False)
    assert "dependency(ies) on unread literature" in out

    if e.__dict__ and ap.parse_args().online:
        arx = e.api("POST", "/api/literature", {"title": "Attention Is All You Need",
                                                "url": "https://arxiv.org/abs/1706.03762"})["id"]
        print(e.cli("lit", "fetch", arx).strip())
        assert e.state(arx) == "not_read", "online: fetched from arXiv, not yet read"
    print(f"LITGATE E2E PASS  project={e.project}")


if __name__ == "__main__":
    main()
