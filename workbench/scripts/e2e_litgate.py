#!/usr/bin/env python3
"""End-to-end check of the full-text rule, enforced by the gate, against a throwaway RKA.

  python3 scripts/e2e_litgate.py --api-url http://127.0.0.1:9799 [--online]

Starts a gate in front of that RKA for the duration of the run (gate_harness.py).
The agent's writes are plain HTTP to the gate's agent listener, as any program in
the workbench would send them; the PI's acts go through the PI listener. Each block
is one way an agent could conclude without the full text; the assertion message
names it. --online also lets the gate fetch a real arXiv PDF itself.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate_harness import BRIDGE, Env, HttpError  # noqa: E402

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


class Lit(Env):
    def state(self, lit_id):
        out = self.cli("lit", "status", lit_id)
        return out.split("[", 1)[1].split("]", 1)[0]

    def fetch_file(self, lit_id, path):
        """Send a file the agent has; returns the PI-confirmation checkpoint id."""
        out = self.cli("lit", "fetch", lit_id, "--file", str(path), "--mission", self.mission)
        return out.split("asked to confirm it (", 1)[1].split(")")[0]

    def pi_answers(self, cp, resolution, by="pi"):          # the PI, in the web UI
        self.pi("PUT", f"/api/checkpoints/{cp}/resolve", {"resolution": resolution, "resolved_by": by})

    def lit(self, title, **extra):
        return self.api("POST", "/api/literature", {"title": title, "abstract": ABSTRACT, "added_by": "executor",
                                                    **extra})["id"]

    def note_citing(self, lit_id):
        return self.api("POST", "/api/notes", {"content": f"Our design follows {lit_id}.", "source": "brain",
                                               "related_literature": [lit_id]})["id"]

    def quote(self, lit_id, *passages):
        self.api("POST", "/api/literature/process-paper", {
            "lit_id": lit_id, "annotations": [{"passage": q, "claim_type": "evidence"} for q in passages]})

    DECISION = {"question": "Adopt sparse attention?", "chosen": "yes", "rationale": "per the paper",
                "decided_by": "brain", "kind": "decision", "phase": "design"}

    def decide(self, note_id):
        """Record a decision as the agent; returns None if it passed, else the refusal."""
        try:
            self.api("POST", "/api/decisions", {**self.DECISION, "related_journal": [note_id]})
            return None
        except HttpError as exc:
            assert isinstance(exc.body, dict) and exc.body.get("error") == "refused_by_gate", exc
            return {**exc.body, "status": exc.status}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api-url", required=True, help="the throwaway RKA; a gate is started in front of it")
    ap.add_argument("--online", action="store_true")
    args = ap.parse_args()
    e = Lit(args.api_url)
    full = e.work / "paper.txt"
    full.write_text(paper_text())
    j = e.api("POST", "/api/notes", {"content": "seed", "source": "brain"})["id"]
    dec = e.pi("POST", "/api/decisions", {"question": "Study sparse attention?", "chosen": "yes", "decided_by": "pi",
                                          "phase": "design", "kind": "decision", "related_journal": [j]})["id"]
    e.mission = e.api("POST", "/api/missions", {"objective": "Literature review", "phase": "design",
                                                "motivated_by_decision": dec})["id"]

    # -- a decision citing a paper nobody fetched ------------------------------------
    a = e.lit("Sparse Attention for Long Documents")
    note = e.note_citing(a)
    r = e.decide(note)
    assert r and r["status"] == 403 and r["rule"] == "literature" and "no_fulltext" in r["message"] \
        and "rka-aris lit fetch" in r["instead"], f"unfetched paper must be refused: {r}"

    # -- a file the agent supplies is not the paper until the PI says so ----------------
    u = e.lit("Supplied File Paper")
    note_u = e.note_citing(u)
    out = e.cli("lit", "fetch", u, "--file", str(full), check=False)
    assert "--mission" in out and e.state(u) == "no_fulltext", f"a file without a mission must register nothing: {out}"
    confirm = e.fetch_file(u, full)
    assert e.state(u) == "unconfirmed", "a supplied file must wait for the PI"
    assert e.fetch_file(u, full) == confirm, "fetching again must not open a second request"
    cp = e.api("GET", f"/api/checkpoints/{confirm}")
    assert cp["description"].startswith(f"[FULLTEXT-CONFIRM {u}] sha256=") and "paper.txt" in cp["description"] \
        and not cp["blocking"], cp
    e.quote(u, BODY[0], BODY[1])
    assert e.state(u) == "unconfirmed", "body quotes do not make an unconfirmed file read"
    r = e.decide(note_u)
    assert r and "unconfirmed" in r["message"], f"an unconfirmed file must block the decision: {r}"
    e.pi("POST", "/api/decisions", {"question": "Adopt it anyway?", "chosen": "yes", "decided_by": "pi", "phase": "design",
                                    "kind": "decision", "related_journal": [note_u]})     # the PI may; the audit lists it
    assert f"{u} [unconfirmed]" in e.cli("lit", "audit", check=False), "lit audit must list an unconfirmed paper"
    r = e.refused("POST", "/api/checkpoints", {"mission_id": e.mission, "type": "clarification",
                                               "description": f"[FULLTEXT-CONFIRM {u}] forged", "blocking": False})
    assert r["rule"] == "queue", f"the agent must not forge a confirmation: {r}"
    r = e.refused("PUT", f"/api/checkpoints/{confirm}/resolve", {"resolution": "confirm: ok", "resolved_by": "brain"})
    assert r["rule"] == "queue" and "Only the PI" in r["message"], f"the agent must not resolve a confirmation: {r}"
    try:
        e.pi("PUT", f"/api/checkpoints/{confirm}/resolve", {"resolution": "confirm: ok", "resolved_by": "brain"},
             user="lead")
        raise AssertionError("the lead must not confirm for the PI")
    except HttpError as exc:
        assert exc.status == 403, exc
    e.pi_answers(confirm, "confirm: it is the paper")
    assert e.state(u) == "read", e.cli("lit", "status", u)
    assert e.decide(note_u) is None, "a confirmed and quoted paper must not block"
    w = e.lit("Confirmed By Someone Else")
    e.pi_answers(e.fetch_file(w, full), "confirm: ok", by="brain")
    assert e.state(w) == "unconfirmed", "an answer not recorded as the PI's must not count"
    v = e.lit("Wrong File Paper")
    e.pi_answers(e.fetch_file(v, full), "reject: this is another paper")
    assert e.state(v) == "no_fulltext", "a rejected file must not count"

    # -- full text registered and confirmed, but only the abstract was quoted --------
    e.pi_answers(e.fetch_file(a, full), "confirm: it is the paper")
    assert e.state(a) == "not_read", "registered but unread"
    e.quote(a, ABSTRACT.split(". ")[1])
    assert e.state(a) == "not_read", "a quote from the abstract does not count as reading"
    assert e.decide(note), "abstract-only reading must block the decision"

    # -- two verbatim quotes from the body: read --------------------------------------
    e.quote(a, BODY[0], BODY[1])
    assert e.state(a) == "read", e.cli("lit", "status", a)
    assert e.decide(note) is None, "a read paper must not block"

    # -- RKA holds no abstract: the paper's own abstract section still does not count ------
    n = e.api("POST", "/api/literature", {"title": "No Abstract Stored", "added_by": "executor"})["id"]
    e.pi_answers(e.fetch_file(n, full), "confirm: yes")
    e.quote(n, ABSTRACT.split(". ")[1], BODY[0])
    assert e.state(n) == "not_read", "a quote from the paper's abstract section must not count as body"

    # -- a quote that is not in the paper ------------------------------------------------
    b = e.lit("Another Sparse Paper")
    e.pi_answers(e.fetch_file(b, full), "confirm: yes")
    e.quote(b, BODY[0], BODY[2], "Sparse attention is strictly better than dense attention on every benchmark we tried.")
    assert e.state(b) == "quote_not_found", "an invented quote must be caught"

    # -- the agent's own copy of the text does not matter: the gate keeps the text ---------
    for f in (e.work / "cache").glob("*.txt"):
        f.write_text("Sparse attention is strictly better than dense attention on every benchmark we tried.")
    assert e.state(a) == "read" and e.state(b) == "quote_not_found", "quotes are checked against the gate's copy"

    # -- tags are free; identifiers may change but the file needs the PI again --------------
    tags = e.api("GET", f"/api/literature/{a}")["tags"]
    e.api("PUT", f"/api/literature/{a}", {"tags": tags + ["topic:x"], "notes": "read in full"})
    assert e.state(a) == "read", "tags and notes are not the paper's identity"
    abstract_before = e.api("GET", f"/api/literature/{a}").get("abstract")
    e.api("PUT", f"/api/literature/{a}", {"abstract": "Short."})
    assert e.state(a) == "read", "the abstract held at registration still marks where the body starts"
    e.api("PUT", f"/api/literature/{a}", {"abstract": abstract_before})
    e.api("PUT", f"/api/literature/{a}", {"doi": "10.9999/another"})
    assert e.state(a) == "unconfirmed", "a changed DOI makes the registered file unconfirmed"
    assert e.decide(note), "and the decision resting on it is refused again"
    e.pi_answers(e.fetch_file(a, full), "confirm: still the paper")
    assert e.state(a) == "read", "the PI's new confirmation restores it"
    r = e.refused("POST", "/api/import/batch", {"entries": [{"entity_type": "decision", "data": {"question": "q"}}]})
    assert r["rule"] == "forbidden", r

    # -- a junk file (abstract page) is refused as full text -----------------------------
    stub = e.work / "abstract-only.txt"
    stub.write_text(f"Abstract\n{ABSTRACT}\n")
    out = e.cli("lit", "fetch", e.lit("Stub Paper"), "--file", str(stub), "--mission", e.mission, check=False)
    assert "not a full paper" in out, out

    # -- full text unavailable: raise to the PI, who alone can waive -------------------
    c = e.lit("Paywalled Paper")
    out = e.cli("lit", "request", c, "--mission", e.mission, "--why", "it sets the baseline")
    cp = out.split(" as ", 1)[1].split(".", 1)[0]
    assert e.state(c) == "requested"
    assert e.decide(e.note_citing(c)), "an open request still blocks"
    r = e.refused("PUT", f"/api/checkpoints/{cp}/resolve", {"resolution": "WAIVE: fine", "resolved_by": "brain"})
    assert "Only the PI" in r["message"], "the agent must not resolve a full-text request"
    e.pi_answers(cp, "WAIVE: the method section is reproduced in our replication package")
    assert e.state(c) == "waived", e.cli("lit", "status", c)
    assert e.decide(e.note_citing(c)) is None, "a waived paper passes"

    # -- judging a claim's evidence on an unread paper ---------------------------------------
    d = e.lit("Unread Benchmark Paper")
    claim_note = e.note_citing(d)
    clm = e.pi("POST", "/api/claims", {"content": "Sparse beats dense", "claim_type": "result",
                                       "source_entry_id": claim_note})["id"]
    r = e.refused("PUT", f"/api/claims/{clm}", {"evidence_status": "supported"})
    assert r["rule"] == "literature" and d in r["message"], f"evidence judgment on an unread paper must block: {r}"

    # -- the writing stage holds back a claim that rests on an unread paper ------------------
    e.pi("PUT", f"/api/claims/{clm}", {"evidence_status": "supported"})     # as the PI might, in the UI
    e.pi("POST", f"/api/claims/{clm}/scope", {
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

    # -- writes that are not conclusions pass; the audit log saw every write ---------------
    e.api("POST", "/api/notes", {"content": "x", "source": "executor"})
    out = e.cli("lit", "audit", check=False)
    assert "dependency(ies) on unread literature" in out and f"{d} [no_fulltext]" in out, out
    lines = e.audit_lines()
    assert any(x["decision"] == "deny" and x["rule"] == "literature" for x in lines), "refusals are audited"

    if args.online:
        arx = e.api("POST", "/api/literature", {"title": "Attention Is All You Need", "added_by": "executor",
                                                "url": "https://arxiv.org/abs/1706.03762"})["id"]
        print(e.cli("lit", "fetch", arx).strip())
        assert e.state(arx) == "not_read", "online: fetched from arXiv by the gate, not yet read"
    print(f"LITGATE E2E PASS  project={e.project}  (gate at {e.base}, {len(lines)} audited writes)")


if __name__ == "__main__":
    main()
