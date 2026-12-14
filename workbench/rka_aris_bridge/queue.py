"""PI decision queue: research judgments that do not stop the run.

When the agent meets a fork only the PI should settle, it does not stop. It
asks the gate to queue the fork (`/gate/queue/add`): the gate records a
non-blocking checkpoint with the options, what each gains and costs, and the
recommendation; records the agent's provisional decision (the recommendation);
and keeps the pair in its own store. The agent carries on. The PI answers
later by resolving the checkpoint in the RKA web UI; the gate sees that answer
pass its PI listener and records the verdict. At the start of the next phase
`review` reports what the PI ratified or overruled, so the agent can redo what
an overruled choice touched.

Objects in RKA, all ordinary Core records (the PI-visible record):
  checkpoint  type=decision, blocking=false, description "[PIQ] <question>",
              options, recommendation, context = JSON
  decision    decided_by=executor, chosen=<recommended option>,
              tags: piq, provisional-pending-pi -> piq-ratified | piq-overruled

Only the PI resolves a [PIQ] checkpoint; the gate refuses anyone else. The
agent never writes anything as the PI. This module holds the pure functions
the gate uses and the thin client the CLI uses.
"""
from __future__ import annotations

import re

from .client import RkaClient

TAG = "[PIQ]"
T_QUEUE, T_PENDING, T_RATIFIED, T_OVERRULED = "piq", "provisional-pending-pi", "piq-ratified", "piq-overruled"
PIQ_TAGS = {T_QUEUE, T_PENDING, T_RATIFIED, T_OVERRULED}
_APPROVALS = ("approve", "approved", "ok", "yes", "agree", "同意", "批准", "可以", "按推荐", "按建议")


def is_piq_tag(tag) -> bool:
    t = str(tag).strip().lower()
    return t in PIQ_TAGS or t.startswith("piq-chk:")


def verdict(answer: str | None, recommended: str) -> str:
    """pending | ratified | overruled. Ratified only when the whole answer is the
    recommended option's label or a bare approval word. Anything longer is read as the
    PI's own ruling ("A, but only for the appendix" is not a ratification of A): the
    agent then follows the PI's words and supersedes the provisional decision."""
    if answer is None:
        return "pending"
    a = re.sub(r"[\s.。!！]+$", "", answer.strip()).lower()
    return "ratified" if a == recommended.strip().lower() or a in _APPROVALS else "overruled"


def parse_option(text: str) -> dict:
    """'A::what it is::what it gains and costs'"""
    parts = [p.strip() for p in text.split("::")]
    if len(parts) != 3 or not all(parts):
        raise ValueError(f"option must be 'LABEL::description::gains and costs', got: {text!r}")
    return {"label": parts[0], "description": parts[1], "consequence": parts[2]}


def check_options(options, recommended) -> None:
    if not isinstance(options, list) or not all(isinstance(o, dict) and all(
            isinstance(o.get(k), str) and o[k].strip() for k in ("label", "description", "consequence"))
            for o in options):
        raise ValueError("each option needs a label, a description and what it gains and costs")
    labels = [o["label"] for o in options]
    if len(options) < 2:
        raise ValueError("a queued decision needs at least two options: show the PI the alternative you did not take")
    if len(set(labels)) != len(labels):
        raise ValueError("two options share a label")
    if recommended not in labels:
        raise ValueError(f"--recommend {recommended!r} is not one of the options {labels}")


# -- the bridge's side: ask the gate --------------------------------------------------------
def add(client: RkaClient, **fields) -> dict:
    return client.post("/gate/queue/add", fields)


def status(client: RkaClient) -> dict:
    """{"entries": [...], "rework": [...]}: every queue entry with its verdict, and the
    overruled decisions not yet superseded."""
    return client.get("/gate/queue/status")


def review(client: RkaClient) -> dict:
    """{"answered": [entries answered since the last review], "rework": [...]}"""
    return client.post("/gate/queue/review", {})


# -- digest ---------------------------------------------------------------------------------
def digest(state: dict, open_checkpoints: list[dict], web_url: str | None = None) -> str:
    """One page for the PI: what was decided on their behalf, what is parked on them,
    what they overruled that is not reworked yet. Nothing here blocks the run."""
    pending = [e for e in state["entries"] if e["verdict"] == "pending"]
    rework = state["rework"]
    parked_fulltext, parked_other = [], []
    for c in open_checkpoints:
        d = c.get("description") or ""
        if d.startswith(TAG):
            continue
        (parked_fulltext if d.startswith("[FULLTEXT") else parked_other).append(c)

    L = ["# PI digest", ""]
    L.append(f"Nothing below stops the work. {len(pending)} decision(s) were taken on your behalf and wait for "
             f"your answer; {len(parked_fulltext) + len(parked_other)} item(s) are parked on you.")
    if web_url:
        L.append(f"Answer in RKA: {web_url}")
    L += ["", "## Decided on your behalf (provisional until you answer)", ""]
    if not pending:
        L.append("None.")
    for e in pending:
        L.append(f"### {e['question']}")
        L.append(f"- Checkpoint `{e['checkpoint']}`, provisional decision `{e['decision']}`")
        for o in e.get("options") or []:
            mark = " (taken)" if o.get("label") == e["recommended"] else ""
            L.append(f"- **{o.get('label')}{mark}**: {o.get('description')}. {o.get('consequence')}")
        if e.get("why"):
            L.append(f"- Why {e['recommended']}: {e['why']}")
        if e.get("claims"):
            L.append(f"- Claims resting on it: {', '.join(e['claims'])}")
        L.append(f"- To answer: resolve `{e['checkpoint']}` with the option label, or your own ruling in words.")
        L.append("")
    L += ["## Overruled, rework not finished", ""]
    L += [f"- `{d['id']}` {d.get('question')}" for d in rework] or ["None."]
    L += ["", "## Parked on you", ""]
    if not parked_fulltext and not parked_other:
        L.append("None.")
    if parked_fulltext:
        L.append(f"Full texts to supply or confirm ({len(parked_fulltext)}); the papers are cited for existence "
                 "only until you answer:")
        L += [f"- `{c['id']}` {(c.get('description') or '')[:160]}" for c in parked_fulltext]
    if parked_other:
        L.append("")
        L.append("Other open checkpoints:")
        L += [f"- `{c['id']}` ({c.get('type')}{', blocking' if c.get('blocking') else ''}) "
              f"{(c.get('description') or '')[:140]}" for c in parked_other]
    return "\n".join(L) + "\n"
