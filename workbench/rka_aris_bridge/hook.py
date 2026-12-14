"""Claude Code PreToolUse hook: no decision or evidence judgment rests on an unread paper.

Installed in the workbench's managed settings (the agent cannot edit them):
  matcher ^mcp__.*rka.*__rka_execute$  -> gate RKA writes on the literature they depend on
  matcher ^Bash$                       -> refuse direct writes to the RKA REST API,
                                          which would bypass this gate; refuse wait
                                          loops on `pgrep -f`, which never end

Exit 0 allows the call. Exit 2 blocks it; stderr is what the agent reads. Any
internal error also exits 2: a gate that cannot check does not let the call through.
"""
from __future__ import annotations

import json
import os
import re
import sys

from . import literature as lit
from .client import RkaClient

# Writes that turn literature into a conclusion.
GATED_EVIDENCE_STATUS = {"supported", "partially_supported", "contradicted"}
GATED_CLUSTER_CONFIDENCE = {"strong", "moderate", "refuted", "contested"}
GATED_RQ_STATUS = {"answered", "partially_answered"}

RKA_HOST = re.compile(r"(\brka:9712\b|\$\{?RKA_API_URL\}?|host\.docker\.internal:97\d\d|(localhost|127\.0\.0\.1):97\d\d)", re.I)
# Gate checks must finish well inside the hook timeout (120 s in managed-settings.json):
# Claude Code lets the call through when a hook times out.
CHECK_BUDGET_S = 90
GATED_OPS = {"record_decision", "supersede_decision", "update_decision", "present_decision",
             "record_pi_selection", "advance_rq", "review_claims", "review_cluster",
             "resolve_checkpoint"}
FULLTEXT_TAG_PREFIXES = ("fulltext-src:", "fulltext-sha256:", "fulltext-text-sha256:", "fulltext-abstract-sha256:",
                         "fulltext:")


def literature_for(client: RkaClient, args: dict) -> tuple[set[str], str] | None:
    """The literature a write depends on, or None when the write is not gated."""
    op = args.get("operation")
    if op in ("record_decision", "supersede_decision"):
        return (set(args.get("related_literature") or []) | lit.journal_literature(client, args.get("related_journal")),
                "a decision")
    if op == "update_decision" and (args.get("chosen") or args.get("rationale") or args.get("related_literature")
                                     or args.get("related_journal") or args.get("status") == "active"):
        return (lit.decision_literature(client, args["id"]) | set(args.get("related_literature") or [])
                | lit.journal_literature(client, args.get("related_journal")), "a decision update")
    if op in ("present_decision", "record_pi_selection"):
        return lit.decision_literature(client, args["decision_id"]), "presenting a decision"
    if op == "advance_rq" and args.get("status") in GATED_RQ_STATUS:
        return lit.decision_literature(client, args["rq_id"]), f"marking a research question {args['status']}"
    if op == "review_claims" and args.get("evidence_status") in GATED_EVIDENCE_STATUS:
        out = set()
        for c in args.get("claim_ids") or []:
            out |= lit.claim_literature(client, c)
        return out, f"setting evidence_status={args['evidence_status']}"
    if op == "review_cluster" and args.get("confidence") in GATED_CLUSTER_CONFIDENCE:
        claims = client.get(f"/api/research-map/cluster/{args['cluster_id']}/claims")
        out = set()
        for c in (claims if isinstance(claims, list) else claims.get("claims") or claims.get("items") or []):
            out |= lit.claim_literature(client, c["id"])
        return out, f"a cluster synthesis at confidence={args['confidence']}"
    return None


BATCH_OPS = {"bulk_update", "batch_import"}


# Entity types with no judgment in them; every other type in a batch is refused unless mapped above.
UNGATED_BATCH_TYPES = {"literature", "note", "journal", "mission", "experiment"}


class _Unclear(Exception):
    pass


def _str_list(value, what: str) -> list:
    if value is not None and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
        raise _Unclear(f"{what} is not a list of ids")
    return value or []


def batch_literature(client: RkaClient | None, args: dict) -> list[tuple[set[str], str]]:
    """The literature behind every decision and claim entry of a bulk_update or batch_import,
    worked out as for the same write made singly (literature_for). Raises _Unclear when an
    entry touches a decision or claim and what it references cannot be told."""
    op = args.get("operation")
    entries = args.get("updates" if op == "bulk_update" else "entries")
    if entries is None:
        return []
    if not isinstance(entries, list):
        raise _Unclear(f"the {'updates' if op == 'bulk_update' else 'entries'} are not a list")
    out = []
    ids = [str(e.get("id")).strip() for e in entries if isinstance(e, dict) and e.get("id") is not None]
    if len(ids) != len(set(ids)):
        raise _Unclear("two entries name the same id, so the state after the batch is not what RKA holds now")
    for e in entries:
        if not isinstance(e, dict):
            raise _Unclear("an entry is not an object")
        kind = str(e.get("entity_type") or "").strip().lower()
        if kind in UNGATED_BATCH_TYPES:
            continue
        if kind not in ("decision", "claim", "cluster", "research_question", "rq"):
            raise _Unclear(f"entity type {kind!r} is not one the gate knows")
        if client is None:
            raise _Unclear("the call has no project_id")
        data = e.get("data")
        if data is not None and not isinstance(data, dict):
            raise _Unclear(f"the data of a {kind} entry is not an object")
        f = {**e, **(data or {})}
        for key in ("related_literature", "related_journal"):
            _str_list(f.get(key), f"{kind} {key}")
        status = f.get("status")
        evidence = str(f.get("evidence_status") or "").strip().lower()
        ident = e.get("id")
        if op == "bulk_update" and (not isinstance(ident, str) or not ident.strip()):
            raise _Unclear(f"a {kind} update has no id")
        ident = (ident or "").strip()
        if kind in ("cluster", "research_question", "rq"):
            if op != "bulk_update":
                raise _Unclear(f"a {kind} is created in a batch")
            call = ({"operation": "review_cluster", "cluster_id": ident, "confidence": str(f.get("confidence") or "").strip().lower()}
                    if kind == "cluster" else
                    {"operation": "advance_rq", "rq_id": ident, "status": str(status or "").strip().lower()})
        elif kind == "decision" and op == "bulk_update":
            call = {**f, "operation": "update_decision", "id": ident, "status": str(status or "").strip().lower()}
        elif kind == "decision":
            call = {**f, "operation": "record_decision"}
        else:                              # a claim: it rests on its journal entry and the links the write sets
            source = f.get("source_entry_id")
            if source is not None and not isinstance(source, str):
                raise _Unclear("a claim's source_entry_id is not an id")
            new = lit.journal_literature(client, [source] if (source or "").startswith("jrn_") else []) \
                | set(f.get("related_literature") or []) | lit.journal_literature(client, f.get("related_journal"))
            links = source is not None or bool(f.get("related_literature") or f.get("related_journal"))
            if op == "bulk_update" and links and not evidence:       # new links on a claim already judged
                evidence = str(client.get(f"/api/claims/{ident}").get("evidence_status") or "").strip().lower()
            if evidence in GATED_EVIDENCE_STATUS:
                old = lit.claim_literature(client, ident) if op == "bulk_update" else set()
                out.append((old | new, f"a claim with evidence_status={evidence}"))
            continue
        dep = literature_for(client, call)
        if dep is not None:
            out.append((dep[0], dep[1] + f" in a {op}"))
    return out


def _norm_tag(t) -> str:
    return str(t).strip().lower()   # as RKA stores tags


def _fulltext_tags(tags) -> set[str]:
    return {_norm_tag(t) for t in tags or [] if _norm_tag(t).startswith(FULLTEXT_TAG_PREFIXES)}


def _literature_writes(args: dict) -> list[tuple[str | None, dict]]:
    """(literature id or None for a new entry, fields) for every literature write in a call."""
    op = args.get("operation")
    if op == "update_literature":
        return [(args.get("id"), args)]
    if op == "record_literature":
        return [(None, args)]
    out = []
    if op == "bulk_update":
        for u in args.get("updates") or []:
            if (u.get("entity_type") or "") == "literature":
                out.append((u.get("id"), {**u, **(u.get("data") or {})}))
    if op == "batch_import":
        for e in args.get("entries") or []:
            if (e.get("entity_type") or "") == "literature":
                out.append((None, e.get("data") or {}))
    return out


def check_fulltext_binding(client: RkaClient | None, args: dict) -> str | None:
    """fulltext-* tags and, once a full text is registered, the abstract are set only by
    `rka-aris lit fetch`: they decide which text quotes are checked against and where
    the abstract ends."""
    for lit_id, fields in _literature_writes(args):
        wanted = _fulltext_tags(fields.get("tags")) if fields.get("tags") is not None else None
        if lit_id is None:
            if wanted:
                return ("Blocked: fulltext-* tags are set only by `rka-aris lit fetch`; "
                        "create the literature entry without them.")
            continue
        if client is None:
            return "Blocked: a literature write without project_id cannot be checked."
        current = client.get(f"/api/literature/{lit_id}")
        have = _fulltext_tags(current.get("tags"))
        if wanted is not None and wanted != have:
            return ("Blocked: the fulltext-* tags bind a paper to its registered full text and are set only by "
                    "`rka-aris lit fetch`. Keep them unchanged when you edit a literature entry's tags.")
        for key in ("url", "doi", "title"):  # what the automatic routes (Zotero by title) look a paper up by
            if fields.get(key) is not None and fields.get(key) != current.get(key):
                return (f"Blocked: the {key} of a literature entry is how `rka-aris lit fetch` finds its full text, "
                        "which then counts without the researcher's confirmation. Do not change it; queue the "
                        "correction for the PI (rka-aris queue add ...) or record a new entry.")
        if have and fields.get("abstract") is not None and fields.get("abstract") != current.get("abstract"):
            return ("Blocked: this paper's full text is registered, and its abstract decides which quotes count "
                    "as body text. Leave the abstract unchanged.")
    return None


ACTOR_FIELDS = ("source", "decided_by", "resolved_by", "actor", "created_by", "declared_by", "recorded_by",
                "registered_by", "auditor_actor")


PI_ONLY_OPS = {"record_pi_selection", "correct_note_attribution"}
PIQ_TAGS = {"piq", "provisional-pending-pi", "piq-ratified", "piq-overruled"}
RESERVED_CHECKPOINT_PREFIXES = ("[piq]", "[fulltext ", "[fulltext-confirm ")


def _piq(tags) -> set[str]:
    return {t for t in (_norm_tag(x) for x in tags or []) if t in PIQ_TAGS or t.startswith("piq-chk:")}


def check_queue_ops(client: RkaClient | None, args: dict) -> str | None:
    """Everything else that could forge or bury a queue entry:
    creating look-alike checkpoints or piq-tagged decisions, and superseding, relinking or
    retiring a queued decision before the PI has answered."""
    op = args.get("operation")
    if op == "submit_checkpoint":
        text = _norm_tag(args.get("description") or args.get("content") or "")
        if text.startswith(RESERVED_CHECKPOINT_PREFIXES):
            return ("Blocked: [PIQ], [FULLTEXT] and [FULLTEXT-CONFIRM] checkpoints are created only by "
                    "`rka-aris queue add`, `rka-aris lit request` and `rka-aris lit fetch --file`.")
        return None
    created = [args] if op in ("record_decision", "supersede_decision") else [
        e.get("data") or {} for e in (args.get("entries") or [])
        if op == "batch_import" and (e.get("entity_type") or "") == "decision"]
    if any(_piq(c.get("tags")) for c in created):
        return "Blocked: piq tags are set only by `rka-aris queue add`."
    target = {"supersede_decision": args.get("old_decision_id"), "link_supersession": args.get("old_decision_id"),
              "flag_stale": args.get("entity_id"), "resolve_stale": args.get("entity_id"),
              "record_outcome": args.get("decision_id")}.get(op)
    if op == "record_decision" and args.get("supersedes_decision_id"):
        target = args["supersedes_decision_id"]
    target = str(target or "").strip()
    if not target:
        return None
    if op in ("flag_stale", "resolve_stale") and not target.lower().startswith("dec_"):
        return None                       # these also take claims, notes and clusters
    if client is None:
        return f"Blocked: {op} without project_id cannot be checked."
    # Core decides what the id refers to; a lookup that fails raises and the hook fails closed.
    if "piq" not in {_norm_tag(t) for t in client.get(f"/api/decisions/{target}").get("tags") or []}:
        return None
    from . import queue
    entry = queue.checkpoint_for(client, target)
    if entry is None or not entry.answered:
        return (f"Blocked: {target} is a provisional decision queued for the PI, who has not answered yet. "
                "It stands as it is until then; carry on with other work.")
    if op != "supersede_decision" and not (op == "record_decision"):
        return f"Blocked: after the PI's answer a queued decision changes only by supersede_decision; {op} is refused."
    return None


def _is_actor_field(key: str) -> bool:
    k = str(key).strip().lower()
    return k in ACTOR_FIELDS or k.endswith("_by") or k.endswith("_actor")


def check_queue_binding(client: RkaClient | None, args: dict) -> str | None:
    """A queued decision's piq tags and status change only through `rka-aris queue review`
    and supersede_decision: they say whether the PI has answered."""
    op = args.get("operation")
    writes = [(args.get("id"), args)] if op == "update_decision" else [
        (u.get("id"), {**u, **(u.get("data") or {})}) for u in (args.get("updates") or [])
        if op == "bulk_update" and (u.get("entity_type") or "") == "decision"]
    for dec_id, fields in writes:
        if client is None:
            return "Blocked: a decision update without project_id cannot be checked."
        cur = client.get(f"/api/decisions/{dec_id}")
        cur_tags = {_norm_tag(t) for t in cur.get("tags") or []}
        new_tags = {_norm_tag(t) for t in fields["tags"]} if fields.get("tags") is not None else cur_tags
        if _piq(cur_tags) != _piq(new_tags):
            return ("Blocked: the piq tags record whether the PI has answered a queued decision; they change only "
                    "through `rka-aris queue add` and `rka-aris queue review`.")
        if "piq" in cur_tags and fields.get("status") is not None and fields["status"] != cur.get("status"):
            return ("Blocked: a decision queued for the PI changes status only through `rka-aris queue review`, "
                    "or by supersede_decision once the PI has ruled.")
    return None


def _writes_as_pi(node) -> str | None:
    """The first actor field anywhere in the call that claims to be the PI."""
    if isinstance(node, dict):
        for k, v in node.items():
            if _is_actor_field(k) and isinstance(v, str) and v.strip().lower() == "pi":
                return k
            hit = _writes_as_pi(v)
            if hit:
                return hit
    elif isinstance(node, list):
        for v in node:
            hit = _writes_as_pi(v)
            if hit:
                return hit
    return None


def check_rka_execute(payload: dict) -> str | None:
    args = (payload.get("tool_input") or {}).get("args") or {}
    op = args.get("operation")
    field = _writes_as_pi(args)
    if field:
        return (f"Blocked: {field}=\"pi\". In the workbench nothing is written as the PI; the PI's words enter RKA "
                "only through the PI. Record it as executor. If it needs the PI's judgment, queue it and carry on: "
                "rka-aris queue add --question ... --option 'A::..::..' --option 'B::..::..' --recommend A --why ...")
    if op in PI_ONLY_OPS:
        return f"Blocked: {op} records the PI's own act; only the PI does it, in the RKA web UI."
    project = args.get("project_id")
    client = RkaClient(os.environ.get("RKA_API_URL", "http://127.0.0.1:9712"), project) if project else None
    # Every binding check runs on every call; one mixed call (a bulk_update touching both a
    # literature entry and a queued decision) must not skip a check by matching an earlier one.
    for check in (check_fulltext_binding, check_queue_binding, check_queue_ops):
        blocked = check(client, args)
        if blocked:
            return blocked
    if op in BATCH_OPS:
        try:
            deps = batch_literature(client, args)
        except _Unclear as why:
            return (f"Blocked: this {op} touches a decision or claim and the literature gate cannot tell what it "
                    f"references ({why}). Make the write as a single operation (record_decision, update_decision "
                    "or review_claims).")
        for lit_ids, what in deps:
            blocked = lit.held(client, lit_ids)
            if blocked:
                return _held_message(blocked, what)
        return None
    if op not in GATED_OPS:
        return None
    if client is None:
        return f"Blocked: {op} without project_id cannot be checked against the literature gate."
    if args.get("operation") == "resolve_checkpoint":
        cp = client.get(f"/api/checkpoints/{args['id']}")
        if (cp.get("description") or "").startswith("[PIQ]"):
            return (f"{args['id']} is a decision queued for the PI. Only the PI answers it, in the RKA web UI. "
                    "Do not wait for it either: carry on with your provisional choice.")
        if (cp.get("description") or "").startswith("[FULLTEXT-CONFIRM "):
            return (f"{args['id']} asks the researcher to confirm that a file you supplied is the paper. Only the "
                    "researcher resolves it, in the RKA web UI. Until then cite the paper for existence only; "
                    "do not resolve it yourself.")
        if (cp.get("description") or "").startswith("[FULLTEXT "):
            return (f"{args['id']} is a full-text request to the researcher. Only the researcher resolves it, "
                    "in the RKA web UI. Wait for them; do not resolve it yourself.")
        return None
    dep = literature_for(client, args)
    if dep is None:
        return None
    lit_ids, what = dep
    blocked = lit.held(client, lit_ids)
    return _held_message(blocked, what) if blocked else None


def _held_message(blocked, what: str) -> str:
    lines = "\n".join("  - " + s.line() for s in blocked)
    return (f"Blocked: {what} depends on literature that has not been read in full.\n{lines}\n\n"
            "Do not conclude from an abstract. For each paper:\n"
            "  1. rka-aris lit fetch <lit_id>            (arXiv / open access; a --file <pdf> --mission mis_... only counts once the PI confirms it)\n"
            "  2. read the full text, then record at least two verbatim passages from its body with "
            "process_paper (rka_execute operation=process_paper)\n"
            "  3. rka-aris lit status <lit_id>           (must say read)\n"
            "If the full text cannot be obtained: rka-aris lit request <lit_id> --why \"<what it decides>\" "
            "raises it to the PI without stopping the run. Then carry on with the work that does not depend on this paper: "
            "cite it for existence only, or leave the dependent decision unmade and say so in the report.")


# A loop waiting for `pgrep -f <pattern>` to reach zero also matches its own
# command line, which contains the pattern, so it never ends. An agent that waited
# this way stayed blocked for over an hour after its Codex jobs had finished.
WAIT_LOOP = re.compile(r"\b(until|while)\b")
PGREP_F = re.compile(r"\bpgrep\s+(-[a-zA-Z]*f\b|--full\b|-[a-zA-Z]+\s+-f\b)")


# `codex exec` in command position (not as text inside a grep or an echo).
CODEX_EXEC = re.compile(r"(?:^|[;&|(]|\bnohup\s|\btimeout\s+\S+\s)\s*(?:\w+=\S+\s+)*codex\s+exec\b")


# A Bash command that names the RKA API is let through in two shapes only, both made of
# bare words with no quoting inside options, no expansion and no shell syntax:
#   one rka-aris call that is not the job wrapper (which runs another command), or
#   one `curl -q` GET of one URL and nothing after it (a URL with a query is single-quoted);
#   -q first makes curl ignore any config file (~/.curlrc, CURL_HOME) that could add a method or data.
# Everything else that names the API is refused. An earlier version tried to recognise
# writes and to see through the job wrapper; five bypasses in a row came from guessing how
# a shell would parse the line (2026-12-13). This rule is a guardrail, not a boundary: a
# script file can still call the API. The boundary belongs in RKA itself.
PLAIN_RKA_ARIS = re.compile(r"^\s*(rka-aris|python3?\s+-m\s+rka_aris_bridge)(\s+[A-Za-z0-9_.=:/@,+-]+)*\s*$")
JOB_WORD = re.compile(r"(^|\s)job(\s|$)")
HOST = r"(?:\$\{?RKA_API_URL\}?|https?://[A-Za-z0-9.:-]+)"
PLAIN_READ = re.compile(r"^\s*curl\s+-q(\s+-[sSfLi]+)*\s+(?:" + HOST + r"[A-Za-z0-9_.:/%+-]*"                  # bare: no ? & or glob
                        r"|'https?://[A-Za-z0-9.:-]+[A-Za-z0-9_.:/?=&%+-]*')\s*$")               # a query: single-quoted


def _plain_rka_command(cmd: str) -> bool:
    return bool(PLAIN_READ.match(cmd)) or (bool(PLAIN_RKA_ARIS.match(cmd)) and not JOB_WORD.search(cmd))


def check_bash(payload: dict) -> str | None:
    cmd = (payload.get("tool_input") or {}).get("command") or ""
    if WAIT_LOOP.search(cmd) and PGREP_F.search(cmd):
        return ("Blocked: a loop that waits for `pgrep -f` to reach zero matches its own command line "
                "and never ends. Start the job with `rka-aris job run` and wait with `rka-aris job wait NAME`.")
    # every rule reads the whole command as typed; the wrapper only changes who is sanctioned
    if CODEX_EXEC.search(cmd):
        return ("Blocked: start Codex as a registered job so that it has a deadline and leaves a receipt: "
                "`rka-aris job run --id NAME --timeout SECONDS -- codex exec ...` (run it in the background), "
                "then `rka-aris job wait NAME`. The receipt records the exit code and whether it timed out.")
    if RKA_HOST.search(cmd) and not _plain_rka_command(cmd):
        return ("Blocked: Bash may reach the RKA API only as one plain `rka-aris ...` call or one plain "
                "`curl -q -s URL` read (-q first, so that no curl config file applies). Read with the RKA MCP tool (rka_query) and write with rka_execute or `rka-aris`.")
    return None


def _within_budget(check, payload: dict) -> str | None:
    """Run a gate check; block if it cannot finish inside CHECK_BUDGET_S."""
    import threading
    out: dict = {}

    def run() -> None:
        try:
            out["reason"] = check(payload)
        except Exception as exc:  # fail closed
            out["reason"] = f"Blocked: the literature gate could not check this call ({type(exc).__name__}: {exc})."
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(CHECK_BUDGET_S)
    if t.is_alive():
        return (f"Blocked: the literature gate could not finish its checks within {CHECK_BUDGET_S} s. "
                "Split the write into smaller ones (fewer claims, journal entries or papers per call).")
    return out.get("reason")


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        tool = payload.get("tool_name") or ""
        if tool == "Bash":
            reason = check_bash(payload)
        elif re.fullmatch(r"mcp__.*rka.*__rka_execute", tool):
            reason = _within_budget(check_rka_execute, payload)
        else:
            reason = None
    except Exception as exc:  # fail closed
        reason = f"Blocked: the literature gate could not check this call ({type(exc).__name__}: {exc})."
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
