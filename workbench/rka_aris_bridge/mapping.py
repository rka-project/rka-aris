"""Pure translation from ARIS records to RKA REST payloads. No I/O.

Policy, kept in one place:
- ARIS output is executor-side evidence. It never becomes an RKA decision or a
  canonical claim on its own: claims arrive as *staged* interpretation
  candidates for Brain/PI review ("a loop can drive, it cannot acquit").
- Every payload uses actor "import" (or source "executor" where the enum lacks it).
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

from .artifacts import Audit, Edge, Node

TOOL = "rka-aris-bridge"
ACTOR = "import"

# A tested idea is current knowledge whatever its outcome: a negative result is a
# finding, not a retraction. The outcome rides in the tag and the text.
IDEA_CONFIDENCE = {"negative": "tested", "mixed": "tested", "positive": "tested"}
CLAIM_CONFIDENCE = {"verified": "verified", "sound-modulo-imports": "tested",
                    "refuted": "retracted", "retracted": "retracted"}
CLAIM_NOT_STAGED = {"refuted", "retracted"}
EXP_DIRECTION = {"yes": "positive", "partial": "inconclusive", "no": "negative"}
AUDIT_VERDICT = {"PASS": "verified", "WARN": "verified_with_caveats", "FAIL": "failed"}
AUDIT_CHECK_DIMENSION = {"gt_provenance": "metric_correctness", "score_normalization": "metric_correctness",
                         "dead_code": "metric_correctness", "result_existence": "reproducibility",
                         "scope": "scope_alignment"}
EVIDENCE_EDGES = {"supports", "invalidates"}


def request_id(key: str, generation: int) -> str:
    """One id per (ARIS item, content generation). A→B→A is three generations,
    so returning to old content never replays an old request with a new intent."""
    return f"aris-{hashlib.sha256(key.encode()).hexdigest()[:16]}-g{generation}"


def tags(node_key: str, *extra: str) -> list[str]:
    kind = node_key.split(":", 1)[0]
    return ["aris", f"aris-{kind}", f"aris-node:{node_key}", *extra]


def _origin(node: Node) -> str:
    return f"Source: ARIS {node.key} ({node.path.parent.name}/{node.path.name})"


LITERATURE_BIBLIOGRAPHIC = ("title", "authors", "year", "venue", "doi", "url", "abstract")


def literature_update(node: Node) -> dict:
    """Only bibliographic fields: reading status, tags and notes belong to RKA
    once the entry exists, and LiteratureUpdate rejects create-only fields."""
    body = literature(node)
    return {k: body[k] for k in LITERATURE_BIBLIOGRAPHIC if body.get(k) is not None}


def literature(node: Node) -> dict:
    ext = node.fm.get("external_ids") or {}
    arxiv = ext.get("arxiv")
    findings = [x for x in [node.section("Key Results"), node.section("Limitations / Failure Modes")] if x]
    return {
        "title": node.title,
        "authors": node.fm.get("authors") or None,
        "year": node.fm.get("year") or None,
        "venue": node.fm.get("venue") or None,
        "doi": ext.get("doi") or None,
        "url": f"https://arxiv.org/abs/{arxiv}" if arxiv else None,
        "abstract": node.section("Abstract (original)").lstrip("> ") or None,
        "notes": "\n\n".join(x for x in [node.section("One-line thesis"),
                                          node.section("Relevance to This Project"), _origin(node)] if x),
        "tags": tags(node.key, *[t for t in node.fm.get("tags") or []]),
        "methodology_notes": node.section("Method") or None,
        "key_findings": findings or None,
        "added_by": ACTOR,
        "status": "to_read",
    }


def idea_note(node: Node, lit_ids: list[str], supersedes: str | None) -> dict:
    outcome = node.fm.get("outcome") or "unknown"
    extra = [f"{name}: {node.section(name)}" for name in
             ("Failure / Risk Notes", "Lessons Learned", "Actual Outcome", "Reusable Components")
             if node.section(name)]
    parts = [f"[ARIS idea] {node.title}",
             f"Thesis: {node.section('Thesis')}" if node.section("Thesis") else "",
             f"Risks: {node.section('Key risks')}" if node.section("Key risks") else "",
             *extra,
             f"Stage: {node.fm.get('stage')} · Outcome: {outcome}",
             _origin(node)]
    return {
        "content": "\n\n".join(p for p in parts if p),
        "type": "note",
        "source": "executor",
        "capture_mode": "agent_restatement",
        "confidence": IDEA_CONFIDENCE.get(outcome, "hypothesis"),
        "related_literature": lit_ids or None,
        "supersedes": supersedes,
        "tags": tags(node.key, f"aris-outcome:{outcome}"),
    }


def claim_note(node: Node, supersedes: str | None) -> tuple[dict, str]:
    status = node.fm.get("status") or "drafted"
    statement = node.section("Statement") or node.title
    parts = [f"[ARIS claim] {node.title}",
             f"Statement: {statement}",
             f"Honest scope: {node.section('Honest scope')}" if node.section("Honest scope") else "",
             f"Evidence chain: {node.section('Evidence chain')}" if node.section("Evidence chain") else "",
             f"ARIS status: {status}",
             f"Provenance: {node.fm.get('provenance')}" if node.fm.get("provenance") else "",
             _origin(node)]
    note = {
        "content": "\n\n".join(p for p in parts if p),
        "type": "note",
        "source": "executor",
        "capture_mode": "agent_restatement",
        "confidence": CLAIM_CONFIDENCE.get(status, "hypothesis"),
        "supersedes": supersedes,
        "tags": tags(node.key, f"aris-status:{status}"),
    }
    return note, statement


def claim_candidate(node: Node, note_id: str, note_content: str, statement: str) -> dict | None:
    status = node.fm.get("status") or "drafted"
    if status in CLAIM_NOT_STAGED:
        return None
    start = note_content.index(statement)
    return {
        "source_type": "journal", "source_id": note_id,
        "locator_kind": "text_offset", "locator_start": start, "locator_end": start + len(statement),
        "statement": statement,
        "epistemic_kind": "inference" if status == "verified" else "hypothesis",
        "proposed_claim_type": "result" if status == "verified" else "hypothesis",
        "scope_conditions": [node.section("Honest scope")] if node.section("Honest scope") else None,
        "uncertainty_note": f"ARIS claim status: {status}",
        "created_by": ACTOR, "extraction_tool": TOOL,
    }


def experiment(node: Node, idea: Node | None) -> dict:
    thesis = idea.section("Thesis") if idea else ""
    protocol = "; ".join(x for x in [
        f"Imported from ARIS {node.key}",
        f"provenance {node.fm.get('provenance')}" if node.fm.get("provenance") else "",
        f"hardware {node.fm.get('hardware')}" if node.fm.get("hardware") else "",
        f"duration {node.fm.get('duration')}" if node.fm.get("duration") else ""] if x)
    return {
        "title": f"{node.title} [{node.key}]",
        "objective": f"Test ARIS idea {idea.key}: {idea.title}" if idea else node.title,
        "hypothesis": thesis or None,
        "protocol": protocol,
        "created_by": ACTOR,
        "reason": f"{TOOL} sync of {node.key}",
    }


def execution_identity(node: Node) -> str:
    """What makes two ARIS experiment pages the same execution: the data and
    the run facts. A change in verdict or wording alone is a new judgment of the
    same execution, not a new run."""
    fm = node.fm
    return hashlib.sha256(json.dumps([node.section("Metrics"), fm.get("date"), fm.get("provenance"),
                                      fm.get("hardware"), fm.get("duration")]).encode()).hexdigest()[:16]


def run(node: Node, experiment_id: str, plan_version: int) -> dict:
    return {
        "experiment_id": experiment_id, "plan_version": plan_version,
        "label": f"aris {node.key} exec {execution_identity(node)}",
        "runner": ACTOR, "created_by": ACTOR,
        "reason": f"{TOOL} sync of {node.key}",
    }


def _observed_at(date: object) -> str:
    if isinstance(date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        return f"{date}T00:00:00Z"
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def observation(node: Node, run_id: str, generation: int) -> dict:
    verdict = node.fm.get("verdict") or "no"
    return {
        "run_id": run_id,
        "name": f"ARIS verdict for {node.key} (g{generation})",
        "kind": "qualitative",
        "direction": EXP_DIRECTION.get(verdict, "inconclusive"),
        "summary": f"result-to-claim verdict '{verdict}'. {node.section('Reasoning')}".strip(),
        "value_text": node.section("Metrics") or verdict,
        "uncertainty_note": f"ARIS confidence: {node.fm.get('confidence')}",
        "observed_at": _observed_at(node.fm.get("date")),
        "recorded_by": ACTOR,
    }


# An evidence edge is staged on an observation only when its direction agrees
# with that observation's verdict. ARIS keeps one edge per (from, to, type), so
# after a re-judge an old edge may disagree with the new result.
EDGE_AGREES = {"supports": {"yes", "partial"}, "invalidates": {"no"}}


def edge_agrees(edge: Edge, verdict: str | None) -> bool:
    return (verdict or "") in EDGE_AGREES.get(edge.type, set())


def evidence_candidate(edge: Edge, observation_id: str, claim: Node) -> dict:
    return {
        "source_type": "experiment_observation", "source_id": observation_id,
        "locator_kind": "record", "locator_value": "full_record",
        "statement": f"{edge.src} {edge.type} {claim.key} ('{claim.title}'). Evidence: {edge.evidence}",
        "epistemic_kind": "observation",
        "uncertainty_note": f"ARIS edge type '{edge.type}'; attach with classify_evidence "
                            f"({'support' if edge.type == 'supports' else 'counterevidence'}) once the claim is promoted.",
        "created_by": ACTOR, "extraction_tool": TOOL,
    }


def audit_note(audit: Audit) -> dict:
    lines = [f"[ARIS audit] {audit.skill}: {audit.verdict}", audit.summary,
             f"Reviewer: {audit.reviewer}",
             f"Independence: {audit.raw.get('review_independence', 'unrecorded')}",
             f"Source: {audit.file} (sha256 {audit.hash[:12]})"]
    return {
        "content": "\n\n".join(x for x in lines if x),
        "type": "log", "source": "executor", "capture_mode": "agent_restatement",
        "confidence": "tested" if audit.verdict in AUDIT_VERDICT else "hypothesis",
        "tags": ["aris", "aris-audit", f"aris-audit:{audit.skill}", f"aris-verdict:{audit.verdict}"],
    }


PAPER_AUDITS = {"PAPER_CLAIM_AUDIT.json", "CITATION_AUDIT.json", "KILL_ARGUMENT.json"}


PAPER_AUDIT_DIMENSION = {"paper-claim-audit": "metric_correctness", "kill-argument": "scope_alignment"}
VERDICT_RANK = {"verified": 0, "verified_with_caveats": 1, "failed": 3}


def paper_audit_aggregate(audits: list[Audit], mission_id: str) -> dict:
    """One mission audit for the manuscript. RKA shows the latest audit per
    target, so separate per-skill audits would let a later PASS hide an earlier
    FAIL. The aggregate takes the worst verdict and lists each audit as a check."""
    verdicts = [AUDIT_VERDICT[a.verdict] for a in audits]
    worst = max(verdicts, key=VERDICT_RANK.__getitem__)
    return {
        "target_type": "mission", "target_id": mission_id,
        "auditor_actor": "llm",
        "auditor_tool": ", ".join(sorted({a.reviewer for a in audits})),
        "verdict": worst,
        "checks": [{"dimension": PAPER_AUDIT_DIMENSION.get(a.skill, "other"),
                    "status": a.verdict.lower(),
                    "note": f"{a.skill} ({a.file}, sha256 {a.hash[:12]}): {a.summary}"[:4000]} for a in audits],
        "summary": "Manuscript audits: " + "; ".join(f"{a.skill} {a.verdict}" for a in audits),
    }


def audit_target(audit: Audit) -> str | None:
    """`experiment_run` for EXPERIMENT_AUDIT, `mission` for paper-level audits,
    None for anything else. BLOCKED/ERROR/NOT_APPLICABLE never reach a target:
    no verdict was reached, so none is recorded."""
    if audit.verdict not in AUDIT_VERDICT:
        return None
    name = audit.file.rsplit("/", 1)[-1]
    return "experiment_run" if name == "EXPERIMENT_AUDIT.json" else "mission" if name in PAPER_AUDITS else None


def execution_audit(audit: Audit, target_type: str, target_id: str) -> dict:
    verdict = AUDIT_VERDICT[audit.verdict]
    checks = []
    for name, check in (audit.raw.get("checks") or {}).items():
        if not isinstance(check, dict):
            continue
        status = str(check.get("status", "")).lower()
        checks.append({
            "dimension": AUDIT_CHECK_DIMENSION.get(name, "other"),
            "status": status if status in {"pass", "warn", "fail"} else "not_checked",
            "note": f"{name}: {check.get('details', '')}"[:4000],
        })
    return {
        "target_type": target_type, "target_id": target_id,
        "auditor_actor": "llm", "auditor_tool": audit.reviewer,
        "verdict": verdict, "checks": checks,
        "summary": audit.summary or f"ARIS {audit.skill} {audit.verdict} ({audit.file})",
    }
