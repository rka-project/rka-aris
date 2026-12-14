"""PI decision queue: research judgments that do not stop the run.

When the agent meets a fork only the PI should settle, it does not stop. It
records the fork in RKA as a non-blocking checkpoint with the options, what each
gains and costs, and its recommendation; records its own provisional decision
(the recommendation); and carries on. The PI answers later in RKA. At the start
of the next phase `review` reports what the PI ratified or overruled, so the
agent can redo what an overruled choice touched.

Objects in RKA, all ordinary Core records:
  checkpoint  type=decision, blocking=false, description "[PIQ] <question>",
              options, recommendation, context = JSON (see _context)
  decision    decided_by=executor, chosen=<recommended option>,
              tags: piq, provisional-pending-pi  ->  piq-ratified | piq-overruled

Only the PI resolves a [PIQ] checkpoint (the workbench hook refuses the agent).
The agent never writes anything as the PI.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from . import literature as lit
from .client import RkaClient, items

TAG = "[PIQ]"
T_QUEUE, T_PENDING, T_RATIFIED, T_OVERRULED = "piq", "provisional-pending-pi", "piq-ratified", "piq-overruled"
_APPROVALS = ("approve", "approved", "ok", "yes", "agree", "同意", "批准", "可以", "按推荐", "按建议")


@dataclass
class Entry:
    checkpoint: dict
    context: dict

    @property
    def id(self) -> str:
        return self.checkpoint["id"]

    @property
    def question(self) -> str:
        return (self.checkpoint.get("description") or "").removeprefix(TAG).strip()

    @property
    def recommended(self) -> str:
        return self.context.get("recommended") or self.checkpoint.get("recommendation") or ""

    @property
    def decision_id(self) -> str | None:
        return self.context.get("decision_id")

    @property
    def answered(self) -> bool:
        return self.checkpoint.get("status") == "resolved" and self.checkpoint.get("resolved_by") == "pi"

    def verdict(self) -> str:
        """pending | ratified | overruled. Ratified only when the whole answer is the
        recommended option's label or a bare approval word. Anything longer is read as the
        PI's own ruling ("A, but only for the appendix" is not a ratification of A): the
        agent then follows the PI's words and supersedes the provisional decision."""
        if not self.answered:
            return "pending"
        answer = re.sub(r"[\s.。!！]+$", "", (self.checkpoint.get("resolution") or "").strip()).lower()
        if answer == self.recommended.strip().lower() or answer in _APPROVALS:
            return "ratified"
        return "overruled"


def _context(checkpoint: dict) -> dict:
    try:
        ctx = json.loads(checkpoint.get("context") or "{}")
        return ctx if isinstance(ctx, dict) else {}
    except ValueError:
        return {}


def entries(client: RkaClient) -> list[Entry]:
    found = {}
    for status in ("open", "resolved"):      # an unknown status filter silently returns [] (rka-core #276)
        for c in items(client.get("/api/checkpoints", status=status, limit=200)):
            if (c.get("description") or "").startswith(TAG):
                found[c["id"]] = Entry(c, _context(c))
    return sorted(found.values(), key=lambda e: e.checkpoint.get("created_at") or "")


def parse_option(text: str) -> dict:
    """'A::what it is::what it gains and costs'"""
    parts = [p.strip() for p in text.split("::")]
    if len(parts) != 3 or not all(parts):
        raise ValueError(f"option must be 'LABEL::description::gains and costs', got: {text!r}")
    return {"label": parts[0], "description": parts[1], "consequence": parts[2]}


def add(client: RkaClient, mission_id: str, question: str, options: list[dict], recommended: str, why: str,
        phase: str, claims: list[str] | None = None, journal: list[str] | None = None,
        literature: list[str] | None = None, parks: str | None = None) -> tuple[str, str]:
    """Queue a fork and record the provisional decision. Returns (checkpoint id, decision id)."""
    labels = [o["label"] for o in options]
    if len(options) < 2:
        raise ValueError("a queued decision needs at least two options: show the PI the alternative you did not take")
    if recommended not in labels:
        raise ValueError(f"--recommend {recommended!r} is not one of the options {labels}")
    # The provisional decision obeys the same reading gate as any other decision.
    depends = set(literature or []) | lit.journal_literature(client, journal)
    unread = lit.held(client, depends)
    if unread:
        raise ValueError("this decision rests on literature not read in full:\n"
                         + "\n".join("  - " + s.line() for s in unread))
    chosen = next(o for o in options if o["label"] == recommended)
    dec = client.post("/api/decisions", {
        "question": question, "chosen": f"{recommended}: {chosen['description']}", "rationale": why,
        "decided_by": "executor", "phase": phase, "kind": "decision",
        "options": [{"label": o["label"], "description": o["description"]} for o in options],
        "related_journal": journal, "related_literature": literature, "related_missions": [mission_id],
        "tags": [T_QUEUE, T_PENDING]})
    ctx = {"piq": 1, "recommended": recommended, "decision_id": dec["id"], "claims": claims or [],
           "parks": parks, "why": why}
    chk = client.post("/api/checkpoints", {
        "mission_id": mission_id, "type": "decision", "blocking": False,
        "description": f"{TAG} {question}", "options": options, "recommendation": recommended,
        "context": json.dumps(ctx, ensure_ascii=False)})
    # Bind both ways: the checkpoint names the decision (context, immutable in Core), and the
    # decision names the checkpoint in a tag the hook protects.
    client.put(f"/api/decisions/{dec['id']}", {"tags": [T_QUEUE, T_PENDING, f"piq-chk:{chk['id'].lower()}"]})
    return chk["id"], dec["id"]


def checkpoint_for(client: RkaClient, decision_id: str) -> Entry | None:
    """The queue entry a decision belongs to, by the checkpoint's own (immutable) context."""
    want = str(decision_id).strip().lower()
    return next((e for e in entries(client) if str(e.decision_id or "").strip().lower() == want), None)


def review(client: RkaClient) -> list[dict]:
    """Apply the PI's answers that have not been processed yet. Idempotent: the state
    lives in the decision's tags. Returns one record per newly processed entry."""
    out = []
    for e in entries(client):
        verdict = e.verdict()
        if verdict == "pending" or not e.decision_id:
            continue
        dec = client.get(f"/api/decisions/{e.decision_id}")
        tags = [t for t in dec.get("tags") or []]
        if T_PENDING not in tags:
            continue                      # already processed
        tags = [t for t in tags if t != T_PENDING]
        answer = (e.checkpoint.get("resolution") or "").strip()
        if verdict == "ratified":
            client.put(f"/api/decisions/{e.decision_id}", {"tags": tags + [T_RATIFIED]})
            out.append({"checkpoint": e.id, "decision": e.decision_id, "verdict": verdict, "question": e.question,
                        "pi_answer": answer})
            continue
        # Overruled: the provisional decision stands open for rework. The agent supersedes it
        # with a decision that cites the PI's ruling, then redoes what depended on it.
        client.put(f"/api/decisions/{e.decision_id}", {"tags": tags + [T_OVERRULED], "status": "revisit"})
        try:
            impact = client.get(f"/api/graph/staleness-impact/{e.decision_id}")
        except Exception:                 # impact is advice; the ruling itself must still be reported
            impact = None
        out.append({"checkpoint": e.id, "decision": e.decision_id, "verdict": verdict, "question": e.question,
                    "pi_answer": answer, "provisional_choice": dec.get("chosen"), "claims": e.context.get("claims") or [],
                    "impact": impact})
    return out


def pending_rework(client: RkaClient) -> list[dict]:
    """Provisional decisions the PI overruled that have not been superseded yet. Derived from
    the PI-resolved checkpoints each time, not from tags or status the agent could edit."""
    out = []
    for e in entries(client):
        if e.verdict() != "overruled" or not e.decision_id:
            continue
        d = client.get(f"/api/decisions/{e.decision_id}")
        bound = f"piq-chk:{e.id.lower()}" in [str(t).lower() for t in d.get("tags") or []]
        if not bound or d.get("status") != "superseded" or not d.get("superseded_by"):
            out.append(d)             # an unbound pair counts as open: fail closed
    return out


# -- digest ---------------------------------------------------------------------------------

def digest(client: RkaClient, web_url: str | None = None) -> str:
    """One page for the PI: what was decided on their behalf, what is parked on them,
    what they overruled that is not reworked yet. Nothing here blocks the run."""
    es = entries(client)
    pending = [e for e in es if e.verdict() == "pending"]
    rework = pending_rework(client)
    parked_fulltext, parked_other = [], []
    for c in items(client.get("/api/checkpoints", status="open", limit=200)):
        d = c.get("description") or ""
        if d.startswith(TAG):
            continue
        (parked_fulltext if d.startswith("[FULLTEXT ") else parked_other).append(c)

    L = ["# PI digest", ""]
    L.append(f"Nothing below stops the work. {len(pending)} decision(s) were taken on your behalf and wait for "
             f"your answer; {len(parked_fulltext) + len(parked_other)} item(s) are parked on you.")
    if web_url:
        L.append(f"Answer in RKA: {web_url}")
    L += ["", "## Decided on your behalf (provisional until you answer)", ""]
    if not pending:
        L.append("None.")
    for e in pending:
        L.append(f"### {e.question}")
        L.append(f"- Checkpoint `{e.id}`, provisional decision `{e.decision_id}`")
        for o in e.checkpoint.get("options") or []:
            mark = " (taken)" if o.get("label") == e.recommended else ""
            L.append(f"- **{o.get('label')}{mark}**: {o.get('description')}. {o.get('consequence')}")
        if e.context.get("why"):
            L.append(f"- Why {e.recommended}: {e.context['why']}")
        if e.context.get("claims"):
            L.append(f"- Claims resting on it: {', '.join(e.context['claims'])}")
        L.append(f"- To answer: resolve `{e.id}` with the option label, or your own ruling in words.")
        L.append("")
    L += ["## Overruled, rework not finished", ""]
    L += [f"- `{d['id']}` {d.get('question')}" for d in rework] or ["None."]
    L += ["", "## Parked on you", ""]
    if not parked_fulltext and not parked_other:
        L.append("None.")
    if parked_fulltext:
        L.append(f"Full texts the agent could not obtain ({len(parked_fulltext)}); the papers are cited for existence "
                 "only until you supply a PDF or waive:")
        L += [f"- `{c['id']}` {(c.get('description') or '').split(']', 1)[-1].strip()[:140]}" for c in parked_fulltext]
    if parked_other:
        L.append("")
        L.append("Other open checkpoints:")
        L += [f"- `{c['id']}` ({c.get('type')}{', blocking' if c.get('blocking') else ''}) "
              f"{(c.get('description') or '')[:140]}" for c in parked_other]
    return "\n".join(L) + "\n"
