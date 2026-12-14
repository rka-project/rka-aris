#!/usr/bin/env python3
"""End-to-end check against a running RKA (use a throwaway instance).

  python3 scripts/e2e.py --api-url http://127.0.0.1:9799 --aris-repo /path/to/aris

Creates a fresh RKA project and ARIS project dir, drives ARIS's own
research_wiki.py through the shim the way ARIS skills do, and asserts what
lands in RKA. Each block below is one behavior; its assertion message names it.

The writing stage stands in for the PI (claim review, a PI decision). Behind the
RKA gate, where nothing is written as the PI, pass --agent-only to skip it; the
gate's own end-to-end checks (e2e_litgate.py, e2e_queue.py, gate_integration.py)
send the PI's acts through the PI listener.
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
RENDER = BRIDGE / "skills" / "research-writing" / "scripts" / "rka_narrative.py"


class Env:
    def __init__(self, base, aris_repo):
        self.base = base
        self.project = self.api("POST", "/api/projects", body={"name": f"rka-aris-bridge e2e {os.getpid()}"},
                                scoped=False)["id"]
        self.work = Path(tempfile.mkdtemp(prefix="aris-e2e-"))
        self.helper = aris_repo / "tools" / "research_wiki.py"
        self.env = {**os.environ, "PYTHONPATH": str(BRIDGE), "ARIS_REPO": str(aris_repo)}

    def api(self, method, path, body=None, scoped=True):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None)
        req.add_header("Content-Type", "application/json")
        if scoped:
            req.add_header("X-RKA-Project", self.project)
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())

    def list(self, path):
        out = self.api("GET", path)
        return out if isinstance(out, list) else out.get("items") or out.get("results") or []

    def run(self, *cmd):
        p = subprocess.run(cmd, cwd=self.work, env=self.env, capture_output=True, text=True)
        if p.returncode:
            sys.exit(f"FAILED {cmd}:\n{p.stdout}\n{p.stderr}")
        return p

    def bridge(self, *args):
        return self.run(sys.executable, "-m", "rka_aris_bridge", *args).stdout.strip()

    def wiki(self, *args):  # what an ARIS skill runs after resolving $WIKI_SCRIPT (the shim)
        return self.run(sys.executable, ".aris/tools/research_wiki.py", *args).stderr.strip()

    def aris_direct(self, *args):  # ARIS's helper without the shim
        return self.run(sys.executable, str(self.helper), *args)

    def ledger(self):
        return json.loads((self.work / ".aris" / "rka-ledger.json").read_text())

    def write_ledger(self, data):
        (self.work / ".aris" / "rka-ledger.json").write_text(json.dumps(data))

    def config(self, **updates):
        path = self.work / ".aris" / "rka.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **updates}))

    def snapshot(self):
        exps = self.list("/api/experiments?limit=200")
        runs = [r for e in exps for r in self.list(f"/api/experiment-runs?experiment_id={e['id']}")]
        return {
            "literature": len(self.list("/api/literature?limit=200")),
            "notes": len(self.list("/api/notes?limit=200&tags=aris")),
            "experiments": len(exps),
            "runs": len(runs),
            "runs_succeeded": sum(r["status"] == "succeeded" for r in runs),
            "observations": sum(len(self.list(f"/api/experiment-observations?run_id={r['id']}")) for r in runs),
            "candidates": len(self.list("/api/interpretations?limit=200")),
            "execution_audits": len(self.list("/api/execution-audits?limit=200")),
        }

    def render(self):
        return subprocess.run([sys.executable, str(RENDER), "--root", str(self.work)],
                              capture_output=True, text=True, check=True).stdout.strip()


def expect(actual, **want):
    diff = {k: (actual[k], v) for k, v in want.items() if actual[k] != v}
    assert not diff, f"got/want: {diff}"


W = "research-wiki"
EXP1 = ["--slug", "exp-001", "--title", "LRA sparse vs dense", "--idea", "idea-sparse"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api-url", required=True)
    ap.add_argument("--aris-repo", required=True, type=Path)
    ap.add_argument("--agent-only", action="store_true", help="skip the writing stage, which acts as the PI")
    a = ap.parse_args()
    e = Env(a.api_url.rstrip("/"), a.aris_repo)
    (e.work / ".aris" / "tools").mkdir(parents=True)
    (e.work / ".aris" / "tools" / "research_wiki.py").symlink_to(e.helper)  # as install_aris.sh does
    e.bridge("init", "--project-id", e.project, "--api-url", e.base)
    e.bridge("install-shim")

    # -- first sync -------------------------------------------------------------
    e.wiki("init", W)
    e.wiki("ingest_paper", W, "--title", "Attention Is All You Need", "--authors", "Ashish Vaswani, Noam Shazeer",
           "--year", "2017", "--venue", "NeurIPS", "--external-id-doi", "10.48550/arXiv.1706.03762",
           "--thesis", "Self-attention alone suffices.")
    e.wiki("upsert_idea", W, "--slug", "idea-sparse", "--title", "Sparse attention for long docs",
           "--thesis", "Top-k sparse attention keeps accuracy at 4x length",
           "--based-on", "paper:vaswani2017_attention_all_you")
    e.wiki("add_claim", W, "--slug", "c1", "--name", "Sparse matches dense",
           "--statement", "Top-k=64 sparse attention is within 0.5 pt of dense on LRA")
    e.wiki("add_experiment", W, *EXP1, "--verdict", "partial", "--date", "2026-12-10",
           "--metrics", "dense 61.2, sparse 60.4", "--reasoning", "Gap 0.8 pt exceeds the 0.5 pt bound")
    e.wiki("add_edge", W, "--from", "exp:exp-001", "--to", "claim:c1", "--type", "supports", "--evidence", "partial: -0.8 pt")
    (e.work / "EXPERIMENT_AUDIT.json").write_text(json.dumps({
        "date": "2026-12-10", "auditor": "gpt-6-astra", "overall_verdict": "warn",
        "checks": {"gt_provenance": {"status": "pass", "details": "real GT"},
                   "scope": {"status": "warn", "details": "2 tasks, text says comprehensive"}}}))
    (e.work / "KILL_ARGUMENT.json").write_text(json.dumps({
        "audit_skill": "kill-argument", "verdict": "BLOCKED", "summary": "reviewer unavailable"}))
    print(e.bridge("sync"))
    first = e.snapshot()
    expect(first, literature=1, notes=4, experiments=1, runs=1, runs_succeeded=1, observations=1,
           candidates=2, execution_audits=1)
    e.bridge("sync")
    assert e.snapshot() == first, "unchanged re-sync must change nothing"

    # -- an edited paper page updates the entry (review #1) -----------------------
    e.wiki("ingest_paper", W, "--title", "Attention Is All You Need", "--authors", "Ashish Vaswani, Noam Shazeer",
           "--year", "2017", "--venue", "NIPS 2017", "--external-id-doi", "10.48550/arXiv.1706.03762",
           "--thesis", "Self-attention alone suffices.", "--update-on-exist")
    lit = e.list("/api/literature?limit=10")
    assert len(lit) == 1 and lit[0]["venue"] == "NIPS 2017", f"paper update: {lit}"

    # -- re-judge on new data: new run; the old 'supports' edge is not carried over
    e.wiki("add_experiment", W, *EXP1, "--verdict", "no", "--date", "2026-12-11",
           "--metrics", "dense 61.2, sparse 59.0 (3 seeds)", "--reasoning", "3 seeds: gap 2.2 pt", "--update-on-exist")
    expect(e.snapshot(), runs=2, runs_succeeded=2, observations=2, candidates=2)
    e.wiki("add_edge", W, "--from", "exp:exp-001", "--to", "claim:c1", "--type", "invalidates", "--evidence", "-2.2 pt")
    expect(e.snapshot(), candidates=3)
    newest = max(e.list("/api/experiment-observations?limit=50"), key=lambda o: o["created_at"])
    staged = [c for c in e.list("/api/interpretations?limit=50") if "invalidates" in c["statement"]]
    assert [c["source_id"] for c in staged] == [newest["id"]], "invalidates edge must sit on the newest result"

    # -- re-judge of the same data (wording only): same run, new observation (#14, #5)
    e.wiki("add_experiment", W, *EXP1, "--verdict", "no", "--date", "2026-12-11",
           "--metrics", "dense 61.2, sparse 59.0 (3 seeds)", "--reasoning", "Gap 2.2 pt; bound is 0.5 pt",
           "--update-on-exist")
    expect(e.snapshot(), runs=2, observations=3, candidates=4)

    # -- crash after RKA created a candidate, before the ledger saved it ----------
    led = e.ledger()
    rec = led["records"]["claim:c1"]
    cand = e.api("GET", f"/api/interpretations/{rec['rka'].pop('candidate')}")
    rec["pending"] = {"step": "candidate", "path": "/api/interpretations",
                      "payload": {k: cand[k] for k in ("source_type", "source_id", "statement")}}
    rec["done"] = False
    e.write_ledger(led)
    before = e.snapshot()
    e.bridge("sync")
    assert e.snapshot() == before, "candidate recovery created a duplicate"

    # -- crash after a run transition, before the ledger finished (#2) -------------
    led = e.ledger()
    led["records"]["exp:exp-001"]["done"] = False
    led["records"]["exp:exp-001"]["rka"].pop("observation")
    led["records"]["exp:exp-001"]["pending"] = {
        "step": "observation", "path": "/api/experiment-observations",
        "payload": {"run_id": led["records"]["exp:exp-001"]["rka"]["run"],
                    "name": f"ARIS verdict for exp:exp-001 (g{led['records']['exp:exp-001']['gen']})"}}
    e.write_ledger(led)
    e.bridge("sync")   # must neither 409 on 'succeed' nor duplicate the observation
    assert e.snapshot() == before, "transition/observation recovery changed RKA"

    # -- A -> B -> A content must not replay an old request id (#3) ----------------
    for title in ("Sparse attention, revised", "Sparse attention for long docs"):
        e.wiki("upsert_idea", W, "--slug", "idea-sparse", "--title", title,
               "--thesis", "Top-k sparse attention keeps accuracy at 4x length",
               "--based-on", "paper:vaswani2017_attention_all_you", "--update-on-exist")
    assert e.ledger()["records"]["idea:idea-sparse"]["gen"] == 3, "A->B->A should be generation 3"

    # -- a negative idea stays current knowledge (#13) -----------------------------
    e.wiki("upsert_idea", W, "--slug", "idea-sparse", "--title", "Sparse attention for long docs",
           "--thesis", "Top-k sparse attention keeps accuracy at 4x length", "--outcome", "negative",
           "--update-on-exist")
    note = e.api("GET", f"/api/notes/{e.ledger()['records']['idea:idea-sparse']['rka']['note']}")
    assert note["confidence"] == "tested" and "aris-outcome:negative" in note["tags"], note

    # -- /result-to-claim edits a page by hand, then rebuilds: the shim syncs (#12)
    page = e.work / W / "ideas" / "idea-sparse.md"
    page.write_text(page.read_text() + "\n## Lessons Learned\nTop-k below 128 loses recall.\n")
    e.wiki("rebuild_query_pack", W)
    note = e.api("GET", f"/api/notes/{e.ledger()['records']['idea:idea-sparse']['rka']['note']}")
    assert "Top-k below 128 loses recall" in note["content"], "hand edit + rebuild was not synced"

    # -- two syncs at once do not duplicate (#4) -------------------------------------
    for author in ("Ann Alpha", "Bo Beta", "Cy Gamma"):   # distinct ARIS slugs
        e.aris_direct("ingest_paper", W, "--title", f"Parallel study by {author}", "--authors", author, "--year", "2025")
    procs = [subprocess.Popen([sys.executable, "-m", "rka_aris_bridge", "sync", "--wiki-only"], cwd=e.work, env=e.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
    assert all(p.wait() == 0 for p in procs), [p.stderr.read() for p in procs]
    expect(e.snapshot(), literature=4)

    # -- experiment audits bind only to named experiments (#7) ---------------------
    e.wiki("add_experiment", W, "--slug", "exp-002", "--title", "Long-range retrieval", "--verdict", "yes",
           "--date", "2026-12-11", "--metrics", "recall 0.91")
    (e.work / "EXPERIMENT_AUDIT.json").write_text(json.dumps({
        "overall_verdict": "pass", "auditor": "gpt-6-astra", "summary": "retrieval eval honest"}))
    audits = e.snapshot()["execution_audits"]
    print(e.bridge("sync"))
    expect(e.snapshot(), execution_audits=audits)          # two experiments: unbound
    e.config(audit_targets={"EXPERIMENT_AUDIT.json": ["exp:exp-002"]})
    e.bridge("sync")
    run2 = e.ledger()["records"]["exp:exp-002"]["rka"]["run"]
    assert len(e.list(f"/api/execution-audits?target_id={run2}")) == 1, "named target was not bound"

    if a.agent_only:
        print("writing stage skipped (--agent-only: it acts as the PI)")
    else:
        writing_stage(e)
    print(e.bridge("status"))
    print(f"E2E PASS  project={e.project}  workdir={e.work}")


def promote_claim(e, key):
    cand = e.ledger()["records"][key]["rka"]["candidate"]
    e.api("POST", f"/api/interpretations/{cand}/triage", {"action": "start_review", "expected_revision": 1, "actor": "pi"})
    out = e.api("POST", f"/api/interpretations/{cand}/triage", {"action": "promote", "expected_revision": 2,
                                                                "actor": "pi", "grounding_verified": True, "reason": "e2e"})
    return out.get("promoted_entity_id") or next(
        c["id"] for c in e.list("/api/claims?limit=200") if c["source_entry_id"] == cand_source(e, cand))


def cand_source(e, cand):
    return e.api("GET", f"/api/interpretations/{cand}")["source_id"]


def set_scope(e, clm, unit_condition=True):
    cur = e.api("GET", f"/api/claims/{clm}/scope")["current_revision"]
    e.api("POST", f"/api/claims/{clm}/scope", {
        "expected_revision": cur, "actor": "pi", "reason": "e2e", "review_status": "reviewed",
        "conditions": [{"kind": "dataset", "key": "benchmark", "operator": "equals", "value": "LRA"},
                       {"kind": "metric", "key": "gap", "operator": "at_most", "value": 0.5, "unit": "pt"}]
        if unit_condition else [{"kind": "dataset", "key": "benchmark", "operator": "equals", "value": "LRA"}],
        "prohibited_extensions": ["claims beyond 4x context length"], "extension_policy": "exact_only",
        "falsifier": "gap > 0.5 pt on 3+ seeds", "falsifier_status": "applicable",
        "uncertainty": "medium", "uncertainty_note": "single seed"})


def writing_stage(e):
    """PI review in RKA, render the claim ledger, write manuscript audits back."""
    clm = promote_claim(e, "claim:c1")
    for key, rec in e.ledger()["records"].items():
        if key.startswith("edge:") and rec["done"]:
            c = rec["rka"]["candidate"]
            e.api("POST", f"/api/interpretations/{c}/triage", {"action": "start_review", "expected_revision": 1, "actor": "pi"})
            e.api("POST", f"/api/interpretations/{c}/triage", {
                "action": "classify_evidence", "expected_revision": 2, "actor": "pi", "target_entity_id": clm,
                "evidence_role": "support" if "|supports|" in key else "counterevidence", "reason": "e2e"})
    e.api("PUT", f"/api/claims/{clm}", {"evidence_status": "partially_supported"})

    e.render()
    assert json.loads((e.work / "CLAIM_MAP.json").read_text()) == [], "unreviewed scope must hold a claim back (#8)"
    assert "scope contract not ready" in (e.work / "NARRATIVE_REPORT.md").read_text()

    set_scope(e, clm)
    e.render()
    narrative = (e.work / "NARRATIVE_REPORT.md").read_text()
    cmap = json.loads((e.work / "CLAIM_MAP.json").read_text())
    assert [(m["label"], m["clm_id"]) for m in cmap] == [("C1", clm)], cmap
    for text in ("[state with its qualifier]", "gap at_most 0.5 pt", "Extension policy: exact_only",
                 "Never claim: claims beyond 4x context length", "[counterevidence, negative]"):
        assert text in narrative, f"narrative lacks {text!r}"

    e.wiki("add_claim", W, "--slug", "c2", "--name", "Retrieval recall", "--statement", "Recall reaches 0.91 on LRA retrieval")
    clm2 = promote_claim(e, "claim:c2")
    e.api("PUT", f"/api/claims/{clm2}", {"evidence_status": "supported"})
    set_scope(e, clm2, unit_condition=False)
    e.api("PUT", f"/api/claims/{clm}", {"evidence_status": "contradicted"})
    e.render()
    cmap = {m["clm_id"]: m for m in json.loads((e.work / "CLAIM_MAP.json").read_text())}
    assert cmap[clm2]["label"] == "C2" and cmap[clm].get("retired"), f"labels must be stable (#15): {cmap}"

    decision = e.api("POST", "/api/decisions", {"question": "Write the LRA paper?", "chosen": "yes", "decided_by": "pi",
                                                "phase": "writing", "kind": "decision",
                                                "related_journal": [e.ledger()["records"]["claim:c1"]["rka"]["note"]]})["id"]
    mission = e.api("POST", "/api/missions", {"objective": "Write the LRA paper", "phase": "writing",
                                              "motivated_by_decision": decision})["id"]
    e.config(writing_mission=mission)
    (e.work / "paper").mkdir(exist_ok=True)
    audit = lambda name, skill, verdict: (e.work / "paper" / name).write_text(json.dumps(  # noqa: E731
        {"audit_skill": skill, "verdict": verdict, "summary": f"{skill} {verdict}", "reviewer_model": "gpt-6-astra"}))
    (e.work / "KILL_ARGUMENT.json").unlink()   # the earlier BLOCKED run would hold the set back
    audit("KILL_ARGUMENT.json", "kill-argument", "NOT_APPLICABLE")
    audit("PAPER_CLAIM_AUDIT.json", "paper-claim-audit", "PASS")
    audit("CITATION_AUDIT.json", "citation-audit", "FAIL")
    e.bridge("sync")
    on_mission = e.list(f"/api/execution-audits?target_id={mission}")
    assert [a["verdict"] for a in on_mission] == ["failed"], f"one aggregate, worst verdict wins (#6): {on_mission}"
    audit("CITATION_AUDIT.json", "citation-audit", "ERROR")
    e.bridge("sync")
    assert len(e.list(f"/api/execution-audits?target_id={mission}")) == 1, "an ERROR audit must not write a verdict"
    print("writing stage: scope gate, units, stable labels, audit aggregate OK")


if __name__ == "__main__":
    main()
