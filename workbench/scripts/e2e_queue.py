"""End-to-end rehearsal of the PI decision queue against a throwaway RKA.

  python3 scripts/e2e_queue.py --api-url http://127.0.0.1:9799

A fork is queued and the run does not stop; the PI ratifies one and overrules
another; `review` reports both and leaves the overruled one open for rework;
the agent can neither answer for the PI nor write as the PI.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from e2e_litgate import Env  # noqa: E402  (same harness: project, cli, hook)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api-url", required=True)
    e = Env(ap.parse_args().api_url)
    dec0 = e.api("POST", "/api/decisions", {"question": "Run the study?", "chosen": "yes", "decided_by": "brain",
                                            "phase": "design"})["id"]
    mission = e.api("POST", "/api/missions", {"objective": "Round 1", "phase": "execution", "motivated_by_decision": dec0})["id"]
    cfg = json.loads((e.work / ".aris/rka.json").read_text())
    (e.work / ".aris/rka.json").write_text(json.dumps({**cfg, "mission": mission}))
    claim_src = e.api("POST", "/api/notes", {"content": "Amounts appear in 9 records.", "source": "executor"})["id"]

    def add(question, rec):
        out = e.cli("queue", "add", "--question", question,
                    "--option", "A::count warrant fair values as amounts::headline survives; mixes price with size",
                    "--option", "B::count exposure amounts only::cleaner measure; headline fails",
                    "--recommend", rec, "--why", "the locked plan's wording covers it", "--journal", claim_src,
                    "--claim", "clm_example")
        assert "Carry on" in out and "Do not wait" in out, out
        return out.split("queued for the PI as ")[1].split(";")[0], out.split("provisional decision ")[1].split(" ")[0]

    # -- a fork is queued; nothing blocks ------------------------------------------------
    chk1, dec1 = add("Do warrant fair values count as amounts?", "A")
    chk2, dec2 = add("Is the monetary result a vendor-specific case?", "B")
    cp = e.api("GET", f"/api/checkpoints/{chk1}")
    assert cp["blocking"] is False and cp["status"] == "open" and cp["description"].startswith("[PIQ]"), cp
    d = e.api("GET", f"/api/decisions/{dec1}")
    assert d["decided_by"] == "executor" and "provisional-pending-pi" in d["tags"] and d["chosen"].startswith("A:"), d
    status = e.cli("queue", "status")
    assert status.count("[pending]") == 2, status
    assert "0 newly answered" in e.cli("queue", "review"), "nothing answered yet"

    # -- before the PI answers, the queued decision cannot be superseded, relinked or forged
    for args in (
        {"operation": "supersede_decision", "project_id": e.project, "old_decision_id": dec1, "question": "q",
         "chosen": "c", "rationale": "r", "related_journal": [claim_src]},
        {"operation": "link_supersession", "project_id": e.project, "old_decision_id": dec1, "new_decision_id": dec0,
         "apply": True},
        {"operation": "flag_stale", "project_id": e.project, "entity_id": dec1, "reason": "x"},
        {"operation": "record_decision", "project_id": e.project, "question": "q", "chosen": "c", "rationale": "r",
         "decided_by": "executor", "kind": "decision", "phase": "p", "related_journal": [claim_src],
         "tags": ["piq-ratified"]},
        {"operation": "submit_checkpoint", "project_id": e.project, "mission_id": mission, "type": "decision",
         "description": "[PIQ] forged", "blocking": False},
        {"operation": "supersede_decision", "project_id": e.project, "old_decision_id": " " + dec1 + " ",
         "question": "q", "chosen": "c", "rationale": "r", "related_journal": [claim_src]},
        {"operation": "bulk_update", "project_id": e.project, "updates": [
            {"entity_type": "literature", "id": e.lit("mixed call"), "notes": "x"},
            {"entity_type": "decision", "id": dec1, "data": {"tags": []}}]},
    ):
        code, msg = e.hook("mcp__rka__rka_execute", {"args": args})
        assert code == 2, f"must block before the PI answers: {args['operation']} {msg}"
    assert "piq-chk:" + chk1.lower() in e.api("GET", f"/api/decisions/{dec1}")["tags"]

    # -- malformed requests are refused ---------------------------------------------------
    out = e.cli("queue", "add", "--question", "q", "--option", "A::x::y", "--recommend", "A", "--why", "w", check=False)
    assert "at least two options" in out, out
    out = e.cli("queue", "add", "--question", "q", "--option", "A::x::y", "--option", "B::x::y", "--recommend", "C",
                "--why", "w", check=False)
    assert "not one of the options" in out, out

    # -- the agent cannot answer for the PI or write as the PI ----------------------------
    code, msg = e.hook("mcp__rka__rka_execute", {"args": {"operation": "resolve_checkpoint", "project_id": e.project,
                                                          "id": chk1, "resolution": "A", "resolved_by": "brain"}})
    assert code == 2 and "Only the PI" in msg, msg
    for args in (
        {"operation": "resolve_checkpoint", "project_id": e.project, "id": chk1, "resolution": "A", "resolved_by": "pi"},
        {"operation": "record_note", "project_id": e.project, "content": "go", "source": "pi", "verbatim_input": "go"},
        {"operation": "record_decision", "project_id": e.project, "question": "q", "chosen": "c", "rationale": "r",
         "decided_by": "PI", "kind": "decision", "phase": "p", "related_journal": [claim_src]},
        {"operation": "set_claim_scope", "project_id": e.project, "claim_id": "clm_x", "expected_revision": 0,
         "actor": "pi", "reason": "r"},
    ):
        code, msg = e.hook("mcp__rka__rka_execute", {"args": args})
        assert code == 2 and "nothing is written as the PI" in msg, f"{args['operation']}: {code} {msg}"
    assert e.hook("mcp__rka__rka_execute", {"args": {"operation": "record_note", "project_id": e.project,
                                                     "content": "x", "source": "executor"}})[0] == 0

    # -- the digest lists both, with how to answer ----------------------------------------
    digest = e.cli("digest")
    assert "2 decision(s) were taken on your behalf" in digest and chk1 in digest and "(taken)" in digest, digest

    # -- the PI ratifies one and overrules the other (web UI) -----------------------------
    e.api("PUT", f"/api/checkpoints/{chk1}/resolve", {"resolution": "A.", "resolved_by": "pi"})
    e.api("PUT", f"/api/checkpoints/{chk2}/resolve",
          {"resolution": "Neither: report both vendors separately and drop the label", "resolved_by": "pi"})
    out = e.cli("queue", "review", check=False)
    assert "RATIFIED" in out and "OVERRULED" in out and "2 newly answered; 1 overruled" in out, out
    assert "report both vendors separately" in out and "supersede " + dec2 in out, out
    d1, d2 = e.api("GET", f"/api/decisions/{dec1}"), e.api("GET", f"/api/decisions/{dec2}")
    assert "piq-ratified" in d1["tags"] and "provisional-pending-pi" not in d1["tags"], d1["tags"]
    assert "piq-overruled" in d2["tags"] and d2["status"] == "revisit", d2

    # -- the agent cannot hide the open rework or flip the queue state --------------------
    for args in (
        {"operation": "update_decision", "project_id": e.project, "id": dec2, "status": "active"},
        {"operation": "update_decision", "project_id": e.project, "id": dec2, "tags": ["piq", "piq-ratified"]},
        {"operation": "bulk_update", "project_id": e.project,
         "updates": [{"entity_type": "decision", "id": dec2, "data": {"tags": []}}]},
        {"operation": "record_pi_selection", "project_id": e.project, "decision_id": dec2},
        {"operation": "record_note", "project_id": e.project, "content": "x", "provenance": {"Approved_By": "PI"}},
    ):
        code, msg = e.hook("mcp__rka__rka_execute", {"args": args})
        assert code == 2, f"must block: {args} {msg}"
    assert e.hook("mcp__rka__rka_execute", {"args": {"operation": "update_decision", "project_id": e.project,
                                                     "id": dec2, "rationale": "note for the rework"}})[0] == 0
    e.api("PUT", f"/api/decisions/{dec2}", {"tags": ["piq", "piq-ratified", "piq-chk:" + chk2.lower()],
                                            "status": "active"})   # tampering by another route
    assert "1 overruled" in e.cli("queue", "review", check=False), "open rework is derived from the PI's answer"

    # -- review is idempotent; the overruled one stays open until superseded --------------
    out = e.cli("queue", "review", check=False)
    assert "1 overruled" in out, out
    assert e.hook("mcp__rka__rka_execute", {"args": {
        "operation": "supersede_decision", "project_id": e.project, "old_decision_id": dec2, "question": "q",
        "chosen": "c", "rationale": "r", "related_journal": [claim_src]}})[0] == 0, "after the PI's ruling, supersede passes"
    e.api("POST", f"/api/decisions/{dec2}/supersede", {
        "question": "Is the monetary result a vendor-specific case?", "chosen": "Report both vendors separately",
        "rationale": f"PI ruling in {chk2}", "decided_by": "executor", "phase": "execution",
        "related_journal": [claim_src]})
    out = e.cli("queue", "review")
    assert "0 newly answered; 0 overruled" in out, out
    digest = e.cli("digest")
    assert "None." in digest.split("## Decided on your behalf")[1].split("##")[0], digest
    print(f"QUEUE E2E PASS  project={e.project}")


if __name__ == "__main__":
    main()
