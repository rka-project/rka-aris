"""Reconcile ARIS artifacts into RKA.

Each ARIS item is one ledger record. A record is skipped when its content hash
is unchanged and done; otherwise its steps run in order and each step's RKA id
is saved before the next starts.

Every create goes through `_create`, which writes the exact request (path and
payload) into the ledger as `pending` before sending it. An interrupted create
is settled from that frozen request on the next run: notes replay their
request_id, other records are found by the fields that identify them. Run
transitions are idempotent by state, so they need no recovery.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from . import mapping
from .artifacts import Audit, Edge, Node, load_audits, load_edges, load_nodes
from .client import RkaClient, RkaError, items
from .ledger import Ledger

PAGE = 200


class Sync:
    def __init__(self, client: RkaClient, ledger: Ledger, project_root: Path,
                 writing_mission: str | None = None, audit_targets: dict | None = None):
        self.c = client
        self.ledger = ledger
        self.root = project_root
        self.writing_mission = writing_mission
        self.audit_targets = audit_targets or {}
        self.counts: Counter[str] = Counter()
        self.nodes: dict[str, Node] = {}

    # -- create with recorded intent ------------------------------------------
    def _create(self, rec: dict, name: str, path: str, payload: dict) -> str:
        if name in rec["rka"]:
            return rec["rka"][name]
        pending = rec.get("pending")
        value = None
        if pending and pending["step"] == name:
            payload = pending["payload"]          # the intent of the interrupted attempt
            value = self._recover(pending)
        if value is None:
            rec["pending"] = {"step": name, "path": path, "payload": payload}
            self.ledger.save()
            value = self._post_create(path, payload)
        rec["rka"][name] = value
        rec.pop("pending", None)
        self.ledger.save()
        return value

    def _post_create(self, path: str, payload: dict) -> str:
        try:
            return self.c.post(path, payload)["id"]
        except RkaError as exc:
            if path == "/api/literature" and exc.status == 409:
                existing = exc.json().get("existing_id")
                if existing:
                    self.counts["adopted_existing_literature"] += 1
                    return existing
            raise

    def _all(self, path: str, **params) -> list[dict]:
        out, offset = [], 0
        while True:
            page = items(self.c.get(path, limit=PAGE, offset=offset, **params))
            out += page
            if len(page) < PAGE:
                return out
            offset += PAGE

    def _recover(self, pending: dict) -> str | None:
        """Find what an interrupted create produced, from its frozen request."""
        path, p = pending["path"], pending["payload"]
        if path == "/api/notes":
            return self.c.post(path, p)["id"]     # request_id replay returns the original
        if path == "/api/literature":
            hits = self._all(path, query=p["title"])
            match = [x for x in hits if (p.get("doi") and x.get("doi") == p["doi"]) or x.get("title") == p["title"]]
        elif path == "/api/experiments":
            match = [x for x in self._all(path) if x["title"] == p["title"]]
        elif path == "/api/experiment-runs":
            match = [x for x in self._all(path, experiment_id=p["experiment_id"]) if x["label"] == p["label"]]
        elif path == "/api/experiment-observations":
            match = [x for x in self._all(path, run_id=p["run_id"]) if x["name"] == p["name"]]
        elif path == "/api/interpretations":
            match = [x for x in self._all(path, source_type=p["source_type"], source_id=p["source_id"])
                     if x["statement"] == p["statement"]]
        elif path == "/api/execution-audits":
            match = [x for x in self._all(path, target_id=p["target_id"])
                     if x.get("summary") == p["summary"] and x.get("verdict") == p["verdict"]]
        else:
            raise ValueError(f"no recovery rule for {path}")
        return match[0]["id"] if match else None

    # -- record lifecycle ------------------------------------------------------
    def _begin(self, key: str, kind: str, content_hash: str) -> dict | None:
        old = self.ledger.record(key)
        rec = self.ledger.start(key, kind, content_hash)
        if rec["done"]:
            self.counts["unchanged"] += 1
            return None
        if rec.get("unresolved"):   # previous generation died mid-create: settle it first
            found = self._recover(rec["unresolved"])
            if found:
                rec["previous"][rec["unresolved"]["step"]] = found
            rec.pop("unresolved")
            self.ledger.save()
        self.counts["new" if not old else "updated" if old["hash"] != content_hash else "resumed"] += 1
        return rec

    def _finish(self, rec: dict) -> None:
        rec["done"] = True
        self.ledger.save()

    def _ids(self, key: str) -> dict:
        rec = self.ledger.record(key)
        return rec["rka"] if rec and rec["done"] else {}

    def _note(self, rec: dict, key: str, payload: dict) -> str:
        payload = {**payload, "request_id": mapping.request_id(key, rec["gen"])}
        return self._create(rec, "note", "/api/notes", payload)

    # -- entry point ----------------------------------------------------------
    def run(self, wiki: Path | None, audits: bool = True) -> Counter[str]:
        if wiki and wiki.is_dir():
            nodes = load_nodes(wiki)
            self.nodes = {n.key: n for n in nodes}
            order = {"paper": 0, "idea": 1, "claim": 2, "exp": 3}
            for node in sorted(nodes, key=lambda n: order[n.kind]):
                getattr(self, f"_sync_{node.kind}")(node)
            for edge in load_edges(wiki):
                self._sync_edge(edge)
        if audits:
            found = load_audits(self.root)
            for audit in found:
                self._sync_audit(audit)
            self._sync_paper_aggregate([a for a in found if a.file.rsplit("/", 1)[-1] in mapping.PAPER_AUDITS])
        return self.counts

    # -- per kind -------------------------------------------------------------
    def _sync_paper(self, node: Node) -> None:
        rec = self._begin(node.key, "paper", node.hash)
        if rec is None:
            return
        previous = rec.get("previous", {}).get("lit")
        if previous:
            self.c.put(f"/api/literature/{previous}", mapping.literature_update(node))
            rec["rka"]["lit"] = previous
        else:
            self._create(rec, "lit", "/api/literature", mapping.literature(node))
        self._finish(rec)

    def _sync_idea(self, node: Node) -> None:
        rec = self._begin(node.key, "idea", node.hash)
        if rec is None:
            return
        lit_ids = [self._ids(p).get("lit") for p in node.fm.get("based_on") or []]
        self._note(rec, node.key, mapping.idea_note(node, [i for i in lit_ids if i],
                                                    rec.get("previous", {}).get("note")))
        self._finish(rec)

    def _sync_claim(self, node: Node) -> None:
        rec = self._begin(node.key, "claim", node.hash)
        if rec is None:
            return
        payload, statement = mapping.claim_note(node, rec.get("previous", {}).get("note"))
        note_id = self._note(rec, node.key, payload)
        candidate = mapping.claim_candidate(node, note_id, payload["content"], statement)
        if candidate:
            self._create(rec, "candidate", "/api/interpretations", candidate)
        self._finish(rec)

    def _sync_exp(self, node: Node) -> None:
        rec = self._begin(node.key, "exp", node.hash)
        if rec is None:
            return
        previous = rec.get("previous", {})
        exp_id = previous.get("experiment") or self._create(
            rec, "experiment", "/api/experiments", mapping.experiment(node, self.nodes.get(node.fm.get("idea_id") or "")))
        rec["rka"]["experiment"] = exp_id

        exec_id = mapping.execution_identity(node)
        if previous.get("run") and previous.get("exec_id") == exec_id:
            run_id = previous["run"]            # same execution, new judgment: no new run
            self.counts["rejudged_same_run"] += 1
        else:
            plan_version = self.c.get(f"/api/experiments/{exp_id}")["current_plan_version"]
            run_id = self._create(rec, "run", "/api/experiment-runs", mapping.run(node, exp_id, plan_version))
            self._advance(run_id, "running")
        rec["rka"].update(run=run_id, exec_id=exec_id)
        self.ledger.save()
        self._create(rec, "observation", "/api/experiment-observations", mapping.observation(node, run_id, rec["gen"]))
        self._advance(run_id, "succeeded")
        self._finish(rec)

    def _advance(self, run_id: str, target: str) -> None:
        """Move a run forward to `target` from wherever it is. Safe to repeat."""
        steps = {"running": [("queued", "start")], "succeeded": [("queued", "start"), ("running", "succeed")]}
        for state, action in steps[target]:
            run = self.c.get(f"/api/experiment-runs/{run_id}")
            if run["status"] == state:
                self.c.post(f"/api/experiment-runs/{run_id}/transition", {
                    "expected_revision": run["revision"], "action": action, "actor": mapping.ACTOR,
                    "reason": f"{mapping.TOOL}: ARIS run imported"})
        status = self.c.get(f"/api/experiment-runs/{run_id}")["status"]
        if status != target and not (target == "running" and status == "succeeded"):
            raise RuntimeError(f"run {run_id} is {status}, expected {target}")

    def _sync_edge(self, edge: Edge) -> None:
        if edge.type not in mapping.EVIDENCE_EDGES or not edge.dst.startswith("claim:"):
            self.counts["edge_not_mapped"] += 1
            return
        exp, claim = self.nodes.get(edge.src), self.nodes.get(edge.dst)
        obs_id = self._ids(edge.src).get("observation")
        if not obs_id or claim is None or exp is None:
            self.counts["edge_waiting_for_endpoints"] += 1
            return
        if not mapping.edge_agrees(edge, exp.fm.get("verdict")):
            self.counts["edge_disagrees_with_current_verdict"] += 1   # quarantined, not staged
            return
        rec = self._begin(f"{edge.key}@{obs_id}", "edge", edge.hash)
        if rec is None:
            return
        self._create(rec, "candidate", "/api/interpretations", mapping.evidence_candidate(edge, obs_id, claim))
        self._finish(rec)

    def _experiment_audit_targets(self, audit: Audit) -> list[str]:
        """EXPERIMENT_AUDIT.json names no run. Bind it only to the ARIS
        experiments the config names for that file, or to the single synced
        experiment if there is just one; otherwise it stays a note."""
        exps = sorted(k for k, r in self.ledger.data["records"].items() if r["kind"] == "exp" and r["done"])
        named = self.audit_targets.get(audit.file)
        if named:
            return [k for k in named if k in exps]
        return exps if len(exps) == 1 else []

    def _sync_audit(self, audit: Audit) -> None:
        target_type = mapping.audit_target(audit)
        exp_keys = self._experiment_audit_targets(audit) if target_type == "experiment_run" else []
        # The bound experiments are part of the record's identity, so naming a
        # target later re-attaches the audit. Runs are resolved once, at binding:
        # a later run of the same experiment was not covered by this audit.
        rec = self._begin(audit.key, "audit", f"{audit.hash}:{','.join(exp_keys)}")
        if rec is None:
            return
        self._note(rec, audit.key, mapping.audit_note(audit))
        if target_type == "experiment_run" and not exp_keys:
            self.counts["experiment_audit_unbound"] += 1
        runs = rec.setdefault("bound_runs", [self._ids(k)["run"] for k in exp_keys])
        self.ledger.save()
        for run_id in runs:
            self._create(rec, f"execution_audit:{run_id}", "/api/execution-audits",
                         mapping.execution_audit(audit, "experiment_run", run_id))
        self._finish(rec)

    def _sync_paper_aggregate(self, audits: list[Audit]) -> None:
        # NOT_APPLICABLE leaves the set (kill-argument on an empirical paper);
        # BLOCKED or ERROR means a required audit reached no verdict, so no
        # aggregate is written until it does.
        audits = [a for a in audits if a.verdict != "NOT_APPLICABLE"]
        if not audits:
            return
        if not self.writing_mission:
            self.counts["paper_audits_without_writing_mission"] += 1
            return
        if any(a.verdict not in mapping.AUDIT_VERDICT for a in audits):
            self.counts["paper_audits_incomplete"] += 1    # an audit reached no verdict
            return
        fingerprint = ",".join(sorted(f"{a.file}:{a.hash}" for a in audits))
        rec = self._begin(f"audit:paper@{self.writing_mission}", "audit", fingerprint)
        if rec is None:
            return
        self._create(rec, "execution_audit", "/api/execution-audits",
                     mapping.paper_audit_aggregate(audits, self.writing_mission))
        self._finish(rec)
