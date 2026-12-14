"""The gate's rules on RKA writes and its own endpoints.

Route rules (named in routes.json) run after the route table and the identity rule.
Each reads what it needs from RKA itself (as the gate, never through the agent) and
from the gate's store, and either refuses the write or lets it pass, optionally with
an action to take once RKA has accepted it.

  literature   (rule A) a decision, an evidence status, a cluster confidence or a research-
               question answer rests only on papers that are read (rka_aris_bridge.literature)
  bindings     (rule B) which file is a paper's full text lives in the store; an agent that
               changes a paper's title, DOI or URL makes that file unconfirmed
  queue        (rule C) [PIQ], [FULLTEXT and [FULLTEXT-CONFIRM checkpoints are the gate's; a
               queued decision stays as it is until the PI answers, then changes only by supersede

Endpoints: /gate/lit/..., /gate/queue/..., /gate/audit/lit on both listeners;
/gate/pi/import on the PI listener (user pi).
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # rka_aris_bridge beside gate/ (and in the image)
from rka_aris_bridge import literature as lit  # noqa: E402
from rka_aris_bridge import queue as q  # noqa: E402
from rka_aris_bridge.client import RkaClient, RkaError, items  # noqa: E402

import fulltext  # noqa: E402

PAGE = 200
RESERVED = ("[piq]", "[fulltext ", "[fulltext-confirm ")
IDENTIFIERS = ("title", "doi", "url")
QUEUE_HINT = ("If it needs the PI's judgment, queue it and carry on: rka-aris queue add --question ... "
              "--option 'A::..::..' --option 'B::..::..' --recommend A --why ...")
READ_HINT = ("Do not conclude from an abstract. For each paper: (1) rka-aris lit fetch <lit_id> (the gate looks in "
             "the PI's Zotero library, arXiv, OpenAlex and CORE; --file <pdf> --mission mis_... sends a copy you have, "
             "which counts once the PI confirms it); (2) read it and record at least two verbatim passages from its "
             "body with process_paper; (3) rka-aris lit status <lit_id> must say read. If the full text cannot be "
             "obtained: rka-aris lit request <lit_id> --why \"<what it decides>\", then carry on with work that does "
             "not depend on the paper: cite it for existence only, or leave the dependent decision unmade and say so.")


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


class Pairs(list):
    """A JSON object as its (key, value) pairs, so `{"source": "pi", "source": "x"}` cannot hide one."""


def parse_json(body: bytes):
    """Parse a write body the way RKA will (json.loads on the raw bytes). Empty is fine."""
    if not body:
        return None
    try:
        return json.loads(body, object_pairs_hook=Pairs)
    except (ValueError, UnicodeDecodeError):
        raise Refusal(400, "not-json", "The body of a write must be JSON; the gate cannot inspect anything else.",
                      "Send the same request with a JSON body.") from None


def plain(node):
    """What RKA sees: a JSON object with the last of duplicate keys."""
    if isinstance(node, Pairs):
        return {k: plain(v) for k, v in node}
    if isinstance(node, list):
        return [plain(v) for v in node]
    return node


class Ctx:
    """One write as the rules see it."""

    def __init__(self, gate, user: str, method: str, template: str, params: dict, query: dict, doc, project: str,
                 route=None):
        self.gate, self.store, self.user, self.method, self.template = gate, gate.store, user, method, template
        self.params, self.query, self.project, self.route = params, query, project, route
        self.doc = plain(doc)
        self.body = self.doc if isinstance(self.doc, dict) else {}

    @property
    def client(self) -> RkaClient:
        if not self.project:
            raise Refusal(400, "project", "Name the project in the X-RKA-Project header; the gate checks this write "
                          "against the project's records.")
        return self.gate.client(self.project)

    def get(self, path: str, **params):
        try:
            return self.client.get(path, **params)
        except RkaError as exc:
            if exc.status == 404:
                raise Refusal(404, "lookup", f"{path} does not exist in this project; nothing was forwarded.") from None
            raise Refusal(502, "lookup", f"The gate could not read {path} from RKA (HTTP {exc.status}); nothing was "
                          "forwarded.") from None


def ids(value, what: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise Refusal(400, "unclear", f"{what} is not a list of ids, so the gate cannot tell what this write rests on.",
                      "Send a list of ids.")
    return value


def norm(value) -> str:
    return str(value or "").strip().lower()


# -- rule A: the literature behind a judgment is read -----------------------------------
def gate_standing(client: RkaClient, store, project: str, lit_id: str) -> lit.Standing:
    return lit.standing(client, lit_id, store.binding(project, lit_id), store.requests(project, lit_id))


def require_read(c: Ctx, lit_ids, what: str) -> None:
    held = []
    for lit_id in sorted(set(lit_ids)):
        try:
            s = gate_standing(c.client, c.store, c.project, lit_id)
        except RkaError as exc:
            raise Refusal(403, "literature", f"{what} names {lit_id}, which the gate cannot look up (HTTP "
                          f"{exc.status}).", "Name literature that exists in this project.") from None
        if not s.state.passes:
            held.append(s)
    if held:
        raise Refusal(403, "literature", f"{what} rests on literature that has not been read in full: "
                      + "; ".join(s.line() for s in held), READ_HINT)


def body_literature(c: Ctx) -> set[str]:
    b = c.body
    try:
        return set(ids(b.get("related_literature"), "related_literature")) | \
            lit.journal_literature(c.client, ids(b.get("related_journal"), "related_journal"))
    except RkaError as exc:
        raise Refusal(403, "literature", f"A journal entry this write names cannot be looked up (HTTP {exc.status}).",
                      "Name journal entries that exist in this project.") from None


def _no_piq_tags(c: Ctx) -> None:
    if any(q.is_piq_tag(t) for t in ids(c.body.get("tags"), "tags")):
        raise Refusal(403, "queue", "piq tags mark a decision queued for the PI; only the gate sets them.",
                      QUEUE_HINT)


SUPERSEDE_FIELDS = ("supersedes_decision_id", "supersedes", "supersedes_id")   # RKA's DecisionCreate has none today
QUEUED_EDITABLE = {"tags"}          # all a queued decision may change, and its piq tags not even that


def decision_create(c: Ctx):
    _no_piq_tags(c)
    for field in SUPERSEDE_FIELDS:
        if c.body.get(field) is not None:
            _queued_target(c, c.body[field], supersede=True)
    require_read(c, body_literature(c), "A decision")


def decision_supersede(c: Ctx):
    _no_piq_tags(c)
    _queued_target(c, c.params["dec_id"], supersede=True)
    require_read(c, body_literature(c), "A superseding decision")


def decision_update(c: Ctx):
    dec_id, b = c.params["dec_id"], c.body
    cur = c.get(f"/api/decisions/{dec_id}")          # in the project named; then the store
    entry = c.store.queued_decision(c.project, cur.get("id") or dec_id)
    if b.get("tags") is not None:
        old = {norm(t) for t in cur.get("tags") or [] if q.is_piq_tag(t)}
        new = {norm(t) for t in ids(b["tags"], "tags") if q.is_piq_tag(t)}
        if old != new:
            raise Refusal(403, "queue", "piq tags record whether the PI has answered a queued decision; only the gate "
                          "changes them.", "Leave the piq tags as they are; edit the other tags freely.")
    changed = sorted(k for k, v in b.items() if k not in QUEUED_EDITABLE and v is not None and v != cur.get(k))
    if entry and changed:
        raise Refusal(403, "queue", f"{dec_id} is queued for the PI; only its non-piq tags may change "
                      f"(this write changes {', '.join(changed)}). Before the PI answers it stands as it is; after "
                      "the answer it changes only by supersede_decision.",
                      "Carry on with the provisional choice; after the PI's answer, supersede it with a decision "
                      "that follows the PI's words.")
    answered = {f"rq:{s}" for s in lit.GATED_RQ_STATUS}
    rq_answer = b.get("tags") is not None and \
        bool({norm(t) for t in ids(b["tags"], "tags")} & answered - {norm(t) for t in cur.get("tags") or []})
    if any(b.get(k) is not None for k in ("chosen", "rationale", "related_literature", "related_journal")) \
            or norm(b.get("status")) == "active" or rq_answer:
        require_read(c, lit.decision_literature(c.client, dec_id) | body_literature(c),
                     "Marking a research question answered" if rq_answer else "A decision update")


def decision_options(c: Ctx):
    require_read(c, lit.decision_literature(c.client, c.params["dec_id"]), "Presenting a decision")


def _queued_target(c: Ctx, target, supersede: bool = False) -> None:
    """Refuse a write that would bury a queued decision. The target is looked up in RKA
    first, in the project the write names, so the store is asked about that project's record."""
    if not isinstance(target, str) or not target.strip():
        raise Refusal(400, "unclear", "The decision this write targets is not an id.")
    rec = c.get(f"/api/decisions/{target.strip()}")
    entry = c.store.queued_decision(c.project, rec.get("id") or target)
    if entry is None:
        return
    if entry["answer"] is None:
        raise Refusal(403, "queue", f"{str(target).strip()} is a provisional decision queued for the PI, who has not "
                      "answered yet. It stands as it is until then.", "Carry on with other work.")
    if not supersede:
        raise Refusal(403, "queue", "After the PI's answer a queued decision changes only by supersede_decision.",
                      "Supersede it with a decision that follows the PI's words.")


def queued_decision(c: Ctx):
    """Outcomes, supersession links and staleness on a queued decision."""
    field = c.route.target
    target = c.params.get(field) if field in c.params else c.body.get(field)
    if not isinstance(target, str):
        raise Refusal(400, "unclear", f"{field} is not an id.")
    if field == "entity_id" and not norm(target).startswith("dec_"):
        return                            # staleness also applies to claims, notes and clusters
    _queued_target(c, target)


def checkpoint_create(c: Ctx):
    if norm(c.body.get("description")).startswith(RESERVED):
        raise Refusal(403, "queue", "[PIQ], [FULLTEXT] and [FULLTEXT-CONFIRM] checkpoints are created only by the "
                      "gate (rka-aris queue add, rka-aris lit request, rka-aris lit fetch --file).", QUEUE_HINT)


def checkpoint_resolve(c: Ctx):
    cp = c.get(f"/api/checkpoints/{c.params['chk_id']}")
    d = norm(cp.get("description"))
    if d.startswith("[piq]"):
        raise Refusal(403, "queue", f"{cp['id']} is a decision queued for the PI. Only the PI answers it, in the RKA "
                      "web UI.", "Do not wait for it: carry on with your provisional choice.")
    if d.startswith("[fulltext-confirm "):
        raise Refusal(403, "queue", f"{cp['id']} asks the PI to confirm that a file is the paper. Only the PI "
                      "resolves it.", "Until then cite the paper for existence only.")
    if d.startswith("[fulltext "):
        raise Refusal(403, "queue", f"{cp['id']} is a full-text request to the PI. Only the PI resolves it.",
                      "Carry on with work that does not depend on the paper.")


def claim_evidence(c: Ctx):
    """An evidence status that commits, or new links on a claim that already commits: the
    union of the claim's current papers and those the write links (RKA's ClaimUpdate takes
    no link fields today; checked so that a later RKA cannot open the path silently)."""
    b, claim_id = c.body, c.params["claim_id"]
    links = [k for k in ("source_entry_id", "related_journal", "related_literature") if b.get(k) is not None]
    status = norm(b.get("evidence_status")) if b.get("evidence_status") is not None else \
        (norm(c.get(f"/api/claims/{claim_id}").get("evidence_status")) if links else "")
    if status not in lit.GATED_EVIDENCE_STATUS:
        return
    new = set(ids(b.get("related_literature"), "related_literature"))
    src = b.get("source_entry_id")
    if src is not None and not isinstance(src, str):
        raise Refusal(400, "unclear", "source_entry_id is not an id.")
    journals = ids(b.get("related_journal"), "related_journal") + ([src] if src and norm(src).startswith("jrn_") else [])
    new |= lit.journal_literature(c.client, journals)
    require_read(c, lit.claim_literature(c.client, claim_id) | new, f"evidence_status={status}")


def cluster_confidence(c: Ctx):
    conf = norm(c.body.get("confidence"))
    if conf in lit.GATED_CLUSTER_CONFIDENCE:
        require_read(c, lit.cluster_literature(c.client, c.params["cluster_id"]), f"A cluster at confidence={conf}")


def _gated_cluster(c: Ctx, cluster_id) -> bool:
    if cluster_id is None:
        return False
    if not isinstance(cluster_id, str):
        raise Refusal(400, "unclear", "cluster_id is not an id.")
    return norm(c.get(f"/api/clusters/{cluster_id}").get("confidence")) in lit.GATED_CLUSTER_CONFIDENCE


def claim_edge(c: Ctx):
    if _gated_cluster(c, c.body.get("cluster_id")):
        src = c.body.get("source_claim_id")
        if not isinstance(src, str):
            raise Refusal(400, "unclear", "source_claim_id is not an id.")
        require_read(c, lit.claim_literature(c.client, src), "A claim joining a cluster at a committed confidence")


def process_paper(c: Ctx):
    anns = c.body.get("annotations")
    if not isinstance(anns, list) or not all(isinstance(a, dict) for a in anns):
        raise Refusal(400, "unclear", "annotations is not a list of objects.")
    if any(_gated_cluster(c, a.get("cluster_id")) for a in anns):
        require_read(c, [str(c.body.get("lit_id"))], "Adding claims to a cluster at a committed confidence")


def rq_advance(c: Ctx):
    status = norm(c.body.get("status"))
    if status in lit.GATED_RQ_STATUS:
        rq = c.body.get("rq_id")
        if not isinstance(rq, str):
            raise Refusal(400, "unclear", "rq_id is not an id.")
        require_read(c, lit.decision_literature(c.client, rq), f"Marking a research question {status}")


def note_literature(c: Ctx):
    """A journal entry that already backs an assessed claim or an active decision gains
    literature only if it is read: otherwise the judgment would come to rest on it unchecked."""
    new = ids(c.body.get("related_literature"), "related_literature")
    if not new:
        return
    note_id = c.params["note_id"]
    added = set(new) - set(c.get(f"/api/notes/{note_id}").get("related_literature") or [])
    if not added:
        return
    for status in sorted(lit.GATED_EVIDENCE_STATUS):
        if items(c.get("/api/claims", source_entry_id=note_id, evidence_status=status, limit=1)):
            return require_read(c, added, f"Literature added to {note_id}, which backs a claim at {status},")
    for d in _all(c.client, "/api/decisions", status="active"):
        if note_id in (d.get("related_journal") or []):
            return require_read(c, added, f"Literature added to {note_id}, which backs decision {d['id']},")


def literature_identifiers(c: Ctx):
    """Rule B: the gate notes when an agent changes how a paper is identified."""
    lit_id = c.params["lit_id"]
    before = c.get(f"/api/literature/{lit_id}")
    if any(k in c.body and c.body[k] != before.get(k) for k in IDENTIFIERS):
        c.store.identifiers_changed(c.project, lit_id)      # before forwarding: fail towards unconfirmed

    def after():
        try:
            now = c.client.get(f"/api/literature/{lit_id}")
        except RkaError:
            now = {}
        if any(now.get(k) != before.get(k) for k in IDENTIFIERS):
            c.store.identifiers_changed(c.project, lit_id)
    return after


def hooks_fire(c: Ctx):
    """Only the call the rka MCP server makes on its own, once per project and session."""
    b = c.doc
    payload = b.get("payload") if isinstance(b, dict) else None
    if not (isinstance(b, dict) and set(b) == {"event", "payload"} and b["event"] == "session_start"
            and isinstance(payload, dict) and set(payload) == {"project_id", "session_start_iso", "actor"}
            and payload["project_id"] == c.project and payload["actor"] == "brain"
            and isinstance(payload["session_start_iso"], str) and len(payload["session_start_iso"]) < 64):
        raise Refusal(403, "hooks-fire", "Firing RKA hooks runs the PI's hook configuration; the gate passes only the "
                      "session_start call the rka MCP server makes itself.")


RULES = {"decision-create": decision_create, "decision-supersede": decision_supersede,
         "decision-update": decision_update, "decision-options": decision_options,
         "queued-decision": queued_decision, "checkpoint-create": checkpoint_create,
         "checkpoint-resolve": checkpoint_resolve, "claim-evidence": claim_evidence,
         "cluster-confidence": cluster_confidence, "claim-edge": claim_edge, "process-paper": process_paper,
         "rq-advance": rq_advance, "note-literature": note_literature,
         "literature-identifiers": literature_identifiers, "hooks-fire": hooks_fire}


def apply(c: Ctx):
    """Run the route's rule; returns an action for after RKA accepted the write, or None.
    Every named rule needs the project: its lookups and the store are scoped by it."""
    fn = RULES.get(c.route.rule)
    if fn is None:
        return None
    c.client                                   # raises unless the write names a project
    return fn(c)


# -- the PI listener: what the PI answers updates the store ------------------------------
def _reserved_kind(store, client: RkaClient | None, chk_id: str) -> str | None:
    if store.queue_entry(chk_id):
        return "piq"
    if store.confirmation(chk_id):
        return "confirm"
    if store.request(chk_id):
        return "request"
    if client is None:
        return None
    try:
        d = norm(client.get(f"/api/checkpoints/{chk_id}").get("description"))
    except RkaError:
        return None
    return "piq" if d.startswith("[piq]") else "confirm" if d.startswith("[fulltext-confirm ") else \
        "request" if d.startswith("[fulltext ") else None


def pi_resolve(gate, user: str, chk_id: str, doc, project: str):
    """PUT /api/checkpoints/{id}/resolve on the PI listener. `lead` may close a full-text
    request but not waive it, and answers no [PIQ] or confirmation; the PI's own answer is
    recorded once RKA has accepted it. Returns the action to run after."""
    body = plain(doc) if isinstance(doc, Pairs) else {}
    resolution = body.get("resolution") if isinstance(body.get("resolution"), str) else ""
    kind = _reserved_kind(gate.store, gate.client(project) if project else None, chk_id)
    if kind is None:
        return None
    if user == "lead" and (kind != "request" or norm(resolution).startswith("waive")):
        raise Refusal(403, "queue", "Only the PI answers a queued decision, confirms a supplied file or waives a "
                      "full text.", "Ask the PI to answer it in the RKA web UI.")
    if user != "pi" or body.get("resolved_by") != "pi":
        return (lambda: gate.store.close_request(chk_id, False, resolution)) if kind == "request" else None

    def after():
        s = gate.store
        if kind == "piq":
            s.answer(chk_id, resolution)
            _mirror_verdict(gate, project, s.queue_entry(chk_id))
        elif kind == "confirm":
            word = norm(resolution)
            s.answer_confirmation(chk_id, "confirm" if word.startswith("confirm") else
                                  "reject" if word.startswith("reject") else "other", resolution)
        else:
            s.close_request(chk_id, norm(resolution).startswith("waive"), resolution)
    return after


def _mirror_verdict(gate, project: str, entry: dict | None) -> None:
    """The PI-visible mirror on the decision: piq-ratified or piq-overruled (and status revisit)."""
    if not entry or not project:
        return
    v = q.verdict(entry["answer"], entry["recommended"])
    client = gate.client(project)
    try:
        dec = client.get(f"/api/decisions/{entry['decision_id']}")
        tags = [t for t in dec.get("tags") or [] if norm(t) != q.T_PENDING]
        tags.append(q.T_RATIFIED if v == "ratified" else q.T_OVERRULED)
        client.put(f"/api/decisions/{entry['decision_id']}?actor=executor",
                   {"tags": tags, **({"status": "revisit"} if v == "overruled" else {})})
    except RkaError as exc:
        print(f"gate: could not mirror the PI's answer on {entry['decision_id']} (HTTP {exc.status})", file=sys.stderr)


# -- endpoints ------------------------------------------------------------------------------
def _all(client: RkaClient, path: str, **params) -> list[dict]:
    out, offset = [], 0
    while True:
        page = items(client.get(path, limit=PAGE, offset=offset, **params))
        out += page
        if len(page) < PAGE:
            return out
        offset += PAGE


def _field(doc: dict, name: str, required: bool = True):
    v = doc.get(name)
    if v is None and not required:
        return None
    if not isinstance(v, str) or not v.strip():
        raise Refusal(400, "endpoint", f"{name} is required (a non-empty string).")
    return v.strip()


def _ids_of(lit_rec: dict) -> str:
    return ", ".join(x for x in [lit_rec.get("doi") and f"DOI {lit_rec['doi']}", lit_rec.get("url")] if x) \
        or "no identifier"


def lit_register(gate, project: str, doc: dict) -> dict:
    client = gate.client(project)
    lit_id, mission = _field(doc, "lit_id"), _field(doc, "mission_id", required=False)
    try:
        rec = client.get(f"/api/literature/{lit_id}")
    except RkaError as exc:
        raise Refusal(404 if exc.status == 404 else 502, "endpoint", f"{lit_id}: cannot read it (HTTP {exc.status}).")
    if doc.get("file_base64") is not None:
        filename = _field(doc, "filename")
        if not mission:
            raise Refusal(400, "endpoint", "A file you supply must be confirmed by the PI as the paper: pass "
                          "--mission mis_... (the confirmation is a checkpoint, and checkpoints belong to a mission).")
        try:
            data = base64.b64decode(doc["file_base64"], validate=True)
        except (binascii.Error, TypeError, ValueError):
            raise Refusal(400, "endpoint", "file_base64 is not base64.") from None
        origin, needs = f"provided:{filename}", "supplied by an agent"
    else:
        found = fulltext.find(rec)
        if not found:
            s = gate_standing(client, gate.store, project, lit_id)
            return {"registered": False, "how": "no full text found (Zotero, arXiv, OpenAlex, CORE)",
                    "standing": s.to_dict()}
        data, origin = found
        filename, needs = None, None
    if len(data) > fulltext.MAX_FILE:
        raise Refusal(413, "endpoint", f"Files above {fulltext.MAX_FILE} bytes are refused.")
    try:
        text = fulltext.extract(data)
    except (ValueError, OSError) as exc:
        raise Refusal(422, "fulltext", f"{filename or origin}: {exc}") from None
    abstract = rec.get("abstract") or ""
    if len(text.strip()) < max(lit.MIN_FULLTEXT_CHARS, 3 * len(abstract)):
        raise Refusal(422, "fulltext", f"{filename or origin} yields {len(text.strip())} characters of text: not a "
                      "full paper (an abstract page, a paywall, or a scanned PDF without text).")
    if needs is None and gate.store.identifiers_edited(project, lit_id):
        needs = "the entry's title, DOI or URL was changed by an agent"
    if needs is None and not lit.title_in_text(rec.get("title") or "", text):
        needs = "the entry's title is not in the text"
    sha = hashlib.sha256(data).hexdigest()
    src = client.post("/api/sources", {
        "source_kind": "file", "filename": filename or "fulltext.pdf",
        "content_base64": base64.b64encode(data).decode(),
        "mime": "application/pdf" if data.startswith(b"%PDF-") else "text/plain",
        "title": f"Full text: {rec.get('title')}", "registered_by": "executor",
        "provenance": {"literature_id": lit_id, "kind": "fulltext", "origin": origin, "sha256": sha}})
    src = src.get("source", src)
    old = gate.store.binding(project, lit_id)
    keep = old["confirm_checkpoint"] if old and old["sha256"] == sha else None
    gate.store.bind(project, lit_id, sha256=sha, text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                    source_id=src["id"], origin=origin, filename=filename, text=text, abstract=abstract,
                    needs_confirmation=needs, confirm_checkpoint=keep)
    chk = keep
    if needs and not keep and mission:
        tag = lit.CONFIRM_TAG.format(lit=lit_id)
        chk = client.post("/api/checkpoints", {
            "mission_id": mission, "type": "clarification", "blocking": False,   # parks the paper, not the run
            # the hash sits right after the tag; the agent-controlled text comes after it
            "description": f"{tag} sha256={sha} Is this file the paper? {rec.get('title')} ({_ids_of(rec)}): "
                           f"{filename or origin}",
            "context": f"Confirmation needed because {needs}. Open the file (RKA source {src['id']}) and check that it "
                       "is this paper and not another one or an abstract page. Until you confirm, no decision or "
                       "claim may rest on the paper.",
            "options": [{"label": "Confirm", "description": "Resolve with a resolution starting 'confirm'."},
                        {"label": "Reject", "description": "Resolve with a resolution starting 'reject: <why>'."}],
            "recommendation": "Open the file, then confirm or reject."})["id"]
        gate.store.set_confirmation_request(project, lit_id, sha, chk)
    s = gate_standing(client, gate.store, project, lit_id)
    how = f"registered {filename or 'from ' + origin}" + (f"; the PI is asked to confirm it ({chk})" if chk else "")
    return {"registered": True, "how": how, "checkpoint": chk, "source_id": src["id"], "standing": s.to_dict()}


def lit_request(gate, project: str, doc: dict) -> dict:
    client = gate.client(project)
    lit_id, mission, why = _field(doc, "lit_id"), _field(doc, "mission_id"), _field(doc, "why")
    for r in gate.store.requests(project, lit_id):
        if r["status"] == "open":
            return {"checkpoint": r["checkpoint_id"], "new": False}
    rec = client.get(f"/api/literature/{lit_id}")
    chk = client.post("/api/checkpoints", {
        "mission_id": mission, "type": "clarification", "blocking": False,   # parks the paper, not the run
        "description": f"{lit.REQUEST_TAG.format(lit=lit_id)} Full text needed: {rec.get('title')} ({_ids_of(rec)})",
        "context": f"Why it matters: {why}\nNo copy found in the PI's Zotero library, arXiv, OpenAlex or CORE. "
                   "Until answered the paper is cited for existence only; no conclusion is drawn from the abstract.",
        "options": [{"label": "Provide the PDF", "description": "Put it in the project's fulltext/ folder; the agent "
                     f"runs `rka-aris lit fetch {lit_id} --file <pdf> --mission ...`."},
                    {"label": "WAIVE", "description": "Resolve with a resolution starting 'WAIVE: <reason>' to allow "
                     "use without the full text. Only the PI can."}],
        "recommendation": "Provide the PDF."})["id"]
    gate.store.add_request(project, lit_id, chk)
    return {"checkpoint": chk, "new": True}


def lit_text(gate, project: str, lit_id: str) -> dict:
    gate.client(project).get(f"/api/literature/{lit_id}")     # the entry exists in the project named
    b = gate.store.binding(project, lit_id)
    if not b or not b.get("text"):
        raise Refusal(404, "endpoint", f"No full text of {lit_id} is registered with the gate.",
                      f"rka-aris lit fetch {lit_id}")
    return {"lit_id": lit_id, "sha256": b["sha256"], "source_id": b["source_id"], "text": b["text"]}


def audit_lit(gate, project: str) -> dict:
    """Every active decision and every assessed claim, with the papers it rests on that are not read."""
    client, out, seen = gate.client(project), [], {}

    def held(lit_ids):
        res = []
        for i in sorted(lit_ids):
            if i not in seen:
                seen[i] = gate_standing(client, gate.store, project, i)
            if not seen[i].state.passes:
                res.append(seen[i])
        return res
    for d in _all(client, "/api/decisions", status="active"):
        for s in held(lit.decision_literature(client, d["id"])):
            out.append({"kind": "decision", "id": d["id"], "label": (d.get("question") or "")[:60], "line": s.line()})
    for status in sorted(lit.GATED_EVIDENCE_STATUS):
        for cl in _all(client, "/api/claims", evidence_status=status):
            for s in held(lit.claim_literature(client, cl["id"])):
                out.append({"kind": "claim", "id": cl["id"], "label": status, "line": s.line()})
    return {"held": out, "count": len(out)}


def queue_add(gate, project: str, doc: dict) -> dict:
    client = gate.client(project)
    mission, question = _field(doc, "mission_id"), _field(doc, "question")
    recommended, why = _field(doc, "recommended"), _field(doc, "why")
    options = doc.get("options")
    try:
        q.check_options(options, recommended)
    except ValueError as exc:
        raise Refusal(400, "endpoint", str(exc)) from None
    journal, literature = ids(doc.get("journal"), "journal"), ids(doc.get("literature"), "literature")
    claims = ids(doc.get("claims"), "claims")
    c = Ctx(gate, "agent", "POST", "/gate/queue/add", {}, {}, {}, project)
    require_read(c, set(literature) | lit.journal_literature(client, journal), "This provisional decision")
    chosen = next(o for o in options if o["label"] == recommended)
    dec = client.post("/api/decisions", {
        "question": question, "chosen": f"{recommended}: {chosen['description']}", "rationale": why,
        "decided_by": "executor", "phase": _field(doc, "phase", required=False) or "execution", "kind": "decision",
        "options": [{"label": o["label"], "description": o["description"]} for o in options],
        "related_journal": journal or None, "related_literature": literature or None, "related_missions": [mission],
        "tags": [q.T_QUEUE, q.T_PENDING]})
    ctx = {"piq": 1, "recommended": recommended, "decision_id": dec["id"], "claims": claims,
           "parks": doc.get("parks"), "why": why}
    chk = client.post("/api/checkpoints", {
        "mission_id": mission, "type": "decision", "blocking": False, "description": f"{q.TAG} {question}",
        "options": options, "recommendation": recommended, "context": json.dumps(ctx, ensure_ascii=False)})
    gate.store.queue_add(project, chk["id"], dec["id"], question, options, recommended, why, claims, doc.get("parks"))
    client.put(f"/api/decisions/{dec['id']}?actor=executor",
               {"tags": [q.T_QUEUE, q.T_PENDING, f"piq-chk:{chk['id'].lower()}"]})
    return {"checkpoint": chk["id"], "decision": dec["id"]}


def _public(entry: dict) -> dict:
    return {"checkpoint": entry["checkpoint_id"], "decision": entry["decision_id"], "question": entry["question"],
            "options": entry["options"], "recommended": entry["recommended"], "why": entry["why"],
            "claims": entry["claims"], "parks": entry["parks"], "pi_answer": entry["answer"],
            "verdict": q.verdict(entry["answer"], entry["recommended"])}


def _rework(client: RkaClient, entries: list[dict]) -> list[dict]:
    """Overruled decisions not yet superseded: derived from the PI's answer, not from tags."""
    out = []
    for e in entries:
        if q.verdict(e["answer"], e["recommended"]) != "overruled":
            continue
        d = client.get(f"/api/decisions/{e['decision_id']}")
        if d.get("status") != "superseded" or not d.get("superseded_by"):
            out.append({"id": d["id"], "question": d.get("question"), "checkpoint": e["checkpoint_id"]})
    return out


def queue_status(gate, project: str) -> dict:
    entries = gate.store.queue(project)
    return {"entries": [_public(e) for e in entries], "rework": _rework(gate.client(project), entries)}


def queue_review(gate, project: str) -> dict:
    client, entries = gate.client(project), gate.store.queue(project)
    fresh = [e for e in entries if e["answer"] is not None and not e["seen"]]
    out = []
    for e in fresh:
        r = _public(e)
        if r["verdict"] == "overruled":
            r["provisional_choice"] = client.get(f"/api/decisions/{e['decision_id']}").get("chosen")
            try:
                r["impact"] = client.get(f"/api/graph/staleness-impact/{e['decision_id']}")
            except RkaError:      # impact is advice; the ruling itself must still be reported
                r["impact"] = None
        out.append(r)
    gate.store.mark_seen([e["checkpoint_id"] for e in fresh])
    return {"answered": out, "rework": _rework(client, entries)}


def pi_import(gate, project: str) -> dict:
    """Once per project, idempotent: bindings, confirmations, requests and queue pairs that an
    earlier version kept in RKA tags and checkpoints. Texts are not imported: RKA does not
    serve a source's bytes back, and the old text copies lived where agents could write. A
    paper imported this way is text_missing until its file is registered again; the same
    file keeps the PI's confirmation."""
    client, s, n = gate.client(project), gate.store, {"bindings": 0, "confirmations": 0, "requests": 0, "queue": 0}
    for rec in _all(client, "/api/literature"):
        tags = rec.get("tags") or []
        tag = {p: next((t[len(p):] for t in tags if t.startswith(p)), None)
               for p in ("fulltext-src:", "fulltext-sha256:")}
        if not tag["fulltext-sha256:"] or s.binding(project, rec["id"]):
            continue
        src_id = "src_" + (tag["fulltext-src:"] or "").removeprefix("src_").upper()
        try:
            src = client.get(f"/api/sources/{src_id}")
            origin = ((src.get("source", src).get("provenance") or {}).get("origin")) or "imported"
        except RkaError:
            origin = "imported"
        provided = origin.startswith("provided:")
        s.bind(project, rec["id"], sha256=tag["fulltext-sha256:"], source_id=src_id, origin=origin,
               filename=origin.removeprefix("provided:") if provided else None, text=None,
               abstract=rec.get("abstract") or "", needs_confirmation="supplied by an agent" if provided else None)
        n["bindings"] += 1
    checkpoints = {c["id"]: c for st in ("open", "resolved") for c in _all(client, "/api/checkpoints", status=st)}
    for c in sorted(checkpoints.values(), key=lambda c: c.get("created_at") or ""):
        d, by_pi = c.get("description") or "", c.get("status") == "resolved" and c.get("resolved_by") == "pi"
        res = c.get("resolution") or ""
        m = re.match(r"\[FULLTEXT-CONFIRM (\S+)\] sha256=([0-9a-f]{64}) ", d)
        if m and not s.confirmation(c["id"]):
            s.set_confirmation_request(project, m.group(1), m.group(2), c["id"])
            if by_pi:
                s.answer_confirmation(c["id"], "confirm" if norm(res).startswith("confirm") else
                                      "reject" if norm(res).startswith("reject") else "other", res)
            n["confirmations"] += 1
            continue
        m = re.match(r"\[FULLTEXT (\S+)\]", d)
        if m and not s.request(c["id"]):
            s.add_request(project, m.group(1), c["id"], "resolved" if c.get("status") == "resolved" else "open",
                          by_pi and norm(res).startswith("waive"), res or None)
            n["requests"] += 1
            continue
        if d.startswith(q.TAG) and not s.queue_entry(c["id"]):
            try:
                ctx = json.loads(c.get("context") or "{}")
            except ValueError:
                continue
            if not isinstance(ctx, dict) or not ctx.get("decision_id"):
                continue
            try:
                tags = client.get(f"/api/decisions/{ctx['decision_id']}").get("tags") or []
            except RkaError:
                continue
            s.queue_add(project, c["id"], ctx["decision_id"], d.removeprefix(q.TAG).strip(), c.get("options") or [],
                        ctx.get("recommended") or c.get("recommendation") or "", ctx.get("why") or "",
                        ctx.get("claims") or [], ctx.get("parks"), res if by_pi else None,
                        seen=q.T_PENDING not in tags)
            n["queue"] += 1
    return {"imported": n}


def endpoint(gate, user: str, method: str, path: str, project: str, doc) -> dict:
    """Dispatch /gate/... (not /gate/pi/...). Raises Refusal for anything unknown."""
    if not project:
        raise Refusal(400, "project", "Name the project in the X-RKA-Project header.")
    body = plain(doc) if isinstance(doc, Pairs) else ({} if doc is None else None)
    if method == "POST" and body is None:
        raise Refusal(400, "endpoint", "Send a JSON object.")
    parts = path.strip("/").split("/")
    routes = {("POST", "lit/register"): lambda: lit_register(gate, project, body),
              ("POST", "lit/request"): lambda: lit_request(gate, project, body),
              ("POST", "queue/add"): lambda: queue_add(gate, project, body),
              ("GET", "queue/status"): lambda: queue_status(gate, project),
              ("POST", "queue/review"): lambda: queue_review(gate, project),
              ("GET", "audit/lit"): lambda: audit_lit(gate, project)}
    if len(parts) == 4 and parts[1] == "lit" and parts[2] in ("status", "text") and method == "GET":
        lit_id = urllib.parse.unquote(parts[3])
        if parts[2] == "text":
            return lit_text(gate, project, lit_id)
        return gate_standing(gate.client(project), gate.store, project, lit_id).to_dict()
    fn = routes.get((method, "/".join(parts[1:])))
    if fn is None:
        raise Refusal(404, "endpoint", f"{method} {path} is not a gate endpoint.")
    try:
        return fn()
    except RkaError as exc:
        raise Refusal(502 if exc.status in (0, 500, 502, 503) else 409, "upstream",
                      f"RKA refused a write the gate made for this request: {exc}") from None
