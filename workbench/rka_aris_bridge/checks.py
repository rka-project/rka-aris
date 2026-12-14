"""Exit conditions a round step must meet, checked by machine.

  rka-aris check plans DIR          every plan file in DIR is registered in RKA by its
                                    sha256, and no run started before its plan version
  rka-aris check experiments DIR    every experiment those plans belong to is finished
  rka-aris check dispositions --findings F.json... --responses R.json
                                    every finding has a written disposition
  rka-aris check audit --findings AUDIT.json --responses R.json
                                    the graded exit of a claim or citation audit

Each function returns the list of problems; an empty list means the condition holds.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from .client import RkaClient, items

RUN_OPEN = {"queued", "running"}
EXPERIMENT_DONE = {"completed", "abandoned"}
ACTIONS = {"fixed", "rejected", "queued"}
SHA = re.compile(r"\b[0-9a-f]{64}\b")


def plan_files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.glob("*.md") if p.is_file())


PAGE = 200      # the list endpoint's maximum


def all_experiments(client: RkaClient) -> list[dict]:
    rows, offset = [], 0
    while True:
        page = items(client.get("/api/experiments", limit=PAGE, offset=offset))
        rows += page
        if len(page) < PAGE:
            return rows
        offset += PAGE


def bound_experiments(client: RkaClient, directory: Path) -> tuple[dict[str, tuple[dict, dict]], list[str]]:
    """Map each plan file name to (experiment detail, the plan version naming the file's hash)."""
    files = plan_files(directory)
    if not files:
        return {}, [f"no plan files (*.md) in {directory}"]
    wanted = {hashlib.sha256(p.read_bytes()).hexdigest(): p.name for p in files}
    found: dict[str, tuple[dict, dict]] = {}
    for exp in all_experiments(client):
        detail = client.get(f"/api/experiments/{exp['id']}")
        for version in detail.get("plan_versions") or [detail.get("current_plan") or {}]:
            for digest in SHA.findall(str(version.get("protocol") or "")):
                if digest in wanted and wanted[digest] not in found:
                    found[wanted[digest]] = (detail, version)
    problems = [f"{name}: its current sha256 {digest[:12]}… is in no RKA experiment plan (the file changed after "
                "registration, or was never registered with append_experiment_plan / create_experiment)"
                for digest, name in wanted.items() if name not in found]
    return found, problems


def plans(client: RkaClient, directory: Path) -> list[str]:
    found, problems = bound_experiments(client, directory)
    for name, (exp, version) in sorted(found.items()):
        for run in exp.get("runs") or []:
            if str(run.get("plan_version")) != str(version.get("version")):
                continue
            if run["created_at"] < version["created_at"]:
                problems.append(f"{name}: run {run['id']} was created {run['created_at']}, before its plan version "
                                f"was registered {version['created_at']}")
    return problems


def experiments(client: RkaClient, directory: Path) -> list[str]:
    found, problems = bound_experiments(client, directory)
    for name, (exp, version) in sorted(found.items()):
        runs = [r for r in exp.get("runs") or [] if str(r.get("plan_version")) == str(version.get("version"))]
        if exp["status"] not in EXPERIMENT_DONE:
            problems.append(f"{name}: experiment {exp['id']} is still '{exp['status']}'; transition it to completed "
                            "or abandoned (with the reason)")
        if not runs and exp["status"] != "abandoned":
            problems.append(f"{name}: experiment {exp['id']} has no run on the locked plan version {version.get('version')}")
        for run in runs:
            if run["status"] in RUN_OPEN:
                problems.append(f"{name}: run {run['id']} is still '{run['status']}'")
            elif run["status"] in {"failed", "cancelled"} and not (run.get("failure_summary") or "").strip():
                problems.append(f"{name}: run {run['id']} {run['status']} without a failure_summary")
    return problems


def _load_list(path: Path, key: str) -> list[dict]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(value, dict):
        value = value.get(key)
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise ValueError(f"{path}: expected a JSON list of objects, or an object with a '{key}' list")
    return value


def dispositions(findings: list[Path], responses: Path) -> list[str]:
    problems, ids = [], []
    for path in findings:
        if not path.is_file():
            problems.append(f"{path}: findings file missing")
            continue
        try:
            rows = _load_list(path, "findings")
        except ValueError as exc:
            problems.append(str(exc)); continue
        for n, row in enumerate(rows, 1):
            fid = row.get("id") or row.get("finding_id")
            if not isinstance(fid, str) or not fid.strip():
                problems.append(f"{path}: finding {n} has no id")
            else:
                ids.append(fid)
    if not findings:
        problems.append("no findings file given")
    answered: dict[str, dict] = {}
    if not responses.is_file():
        if ids:
            problems.append(f"{responses}: responses file missing")
    else:
        try:
            for row in _load_list(responses, "responses"):
                answered[str(row.get("id"))] = row
        except ValueError as exc:
            problems.append(str(exc))
    for fid in ids:
        row = answered.get(fid)
        if row is None:
            problems.append(f"finding {fid}: no disposition in {responses}")
        elif row.get("action") not in ACTIONS:
            problems.append(f"finding {fid}: action must be one of {sorted(ACTIONS)}, got {row.get('action')!r}")
        elif len(str(row.get("reason") or "").split()) < 5:
            problems.append(f"finding {fid}: the reason must say what was changed or why it was rejected")
        elif row["action"] == "queued" and not str(row.get("checkpoint") or "").startswith("chk_"):
            problems.append(f"finding {fid}: a queued disposition names its PI-queue checkpoint (chk_…)")
    return problems


# ---------------------------------------------------------------------------
# graded audit exit
# ---------------------------------------------------------------------------
# ARIS's audits end in PASS / WARN / FAIL, and FAIL is where a real paper stays: any
# later edit makes the audit stale and wording verdicts are the reviewer's discretion.
# A step ends on the grades below instead. ARIS's own verdict is still reported.
GRADES = {
    "claims": {
        "block": {"number_mismatch", "aggregation_mismatch", "missing_evidence"},
        "handle": {"unsupported_claim", "scope_overclaim", "understated_claim"},
        "handle_if_main_line": {"config_mismatch", "ambiguous_mapping"},
        "record": {"exact_match", "rounding_ok"},
    },
    "citations": {
        "block": {"REMOVE"},
        "handle": {"REPLACE", "FIX"},
        "handle_if_main_line": set(),
        "record": {"KEEP"},
    },
}
SUITE_DIFF = "skills/grounded-review-and-polish/scripts/verify_prose_fidelity.py"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stale_findings(found: list[dict], kind: str) -> list[dict]:
    """Diff findings that make an audit of this kind stale.

    'input-unresolved' never does: it says the diff could not follow an \\input from where the
    two files sit, which is about paths, not about what the text says. A citation audit is
    stale only when a citation changed; moved or changed numbers are the claim audit's concern.
    """
    kept = [f for f in found if f.get("check") != "input-unresolved" and f.get("severity") in ("CRITICAL", "MAJOR")]
    if kind == "citations":
        kept = [f for f in kept if str(f.get("check", "")).startswith("citation")]
    return kept


def _wording_only(before: Path, after: Path, kind: str) -> tuple[bool, str]:
    """True when the suite's diff finds no change that matters to an audit of this kind."""
    script = Path(os.environ.get("FU_RESEARCH_SUITE_ROOT", "/opt/fu-research-suite")) / SUITE_DIFF
    if not script.is_file():
        return False, f"cannot compare: {script} not found"
    done = subprocess.run([sys.executable, "-I", str(script), "diff", "--before", str(before), "--after", str(after),
                           "--fail-on", "MAJOR", "--json"], capture_output=True, text=True, timeout=300)
    try:
        found = json.loads(done.stdout)["findings"]
    except (ValueError, KeyError, TypeError):
        return False, "the comparison did not run: " + (done.stdout + done.stderr).strip()[-300:]
    kept = _stale_findings(found, kind)
    return (not kept), "; ".join(f"{f['check']}: {f['message']}" for f in kept[:5])


def audit(root: Path, findings: Path, responses: Path) -> tuple[list[str], dict]:
    """Problems that keep the audit step open, and the graded counts for the report."""
    summary = {"kind": None, "items": 0, "block": 0, "handle": 0, "record": 0, "stale": False}
    try:
        doc = json.loads(findings.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"{findings}: cannot read the audit file ({exc})"], summary
    kind = doc.get("kind") if isinstance(doc, dict) else None
    if kind not in GRADES:
        return [f"{findings}: 'kind' must be one of {sorted(GRADES)}"], summary
    grades, problems = GRADES[kind], []
    summary["kind"] = kind
    rows = doc.get("items")
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        return [f"{findings}: 'items' must list every claim or citation the auditor checked, matches included"], summary
    known = grades["block"] | grades["handle"] | grades["handle_if_main_line"] | grades["record"]
    seen, need = set(), []
    for n, row in enumerate(rows, 1):
        rid, status = row.get("id"), row.get("status")
        if not isinstance(rid, str) or not rid.strip() or rid in seen:
            problems.append(f"item {n}: needs a unique id")
            continue
        seen.add(rid)
        if status not in known:
            problems.append(f"item {rid}: unknown status {status!r}; a {kind} audit uses {sorted(known)}")
        elif status in grades["block"]:
            summary["block"] += 1
            problems.append(f"item {rid}: {status} blocks. Fix it and audit again; the audit on file must show none.")
        elif status in grades["handle"] or (status in grades["handle_if_main_line"] and row.get("main_line") is True):
            summary["handle"] += 1
            need.append(row)
        else:
            if status in grades["handle_if_main_line"] and not isinstance(row.get("main_line"), bool):
                problems.append(f"item {rid}: {status} needs main_line true or false (does a headline claim rest on it?)")
            summary["record"] += 1
    summary["items"] = len(rows)
    declared = doc.get("total")
    if declared != len(rows):
        problems.append(f"'total' is {declared!r} but {len(rows)} items are listed: the audit must list everything it checked")
    # what the auditor read must be what the paper now says, up to wording
    audited = doc.get("audited")
    if not isinstance(audited, list) or not audited:
        problems.append("'audited' must list each file the auditor read: path, sha256, and snapshot (the copy it read)")
        audited = []
    for entry in audited:
        path, digest, snap = (entry or {}).get("path"), (entry or {}).get("sha256"), (entry or {}).get("snapshot")
        if not all(isinstance(v, str) and v for v in (path, digest, snap)):
            problems.append(f"an 'audited' entry lacks path, sha256 or snapshot: {entry!r}")
            continue
        current, snapshot = root / path, root / snap
        if not current.is_file() or not snapshot.is_file():
            problems.append(f"audited file or its snapshot is missing: {path}, {snap}")
        elif sha256_file(snapshot) != digest:
            problems.append(f"{snap}: is not the copy the auditor read (sha256 differs from the audit's record)")
        elif sha256_file(current) != digest:
            same, detail = _wording_only(snapshot, current, kind)
            if not same:
                summary["stale"] = True
                problems.append(f"{path}: changed since the audit in more than wording ({detail}). Audit the current text.")
    if need:
        tmp_ids = [{"id": r["id"]} for r in need]
        answered = {}
        if responses.is_file():
            try:
                answered = {str(r.get("id")): r for r in _load_list(responses, "responses")}
            except ValueError as exc:
                problems.append(str(exc))
        for row in tmp_ids:
            got = answered.get(row["id"])
            if got is None:
                problems.append(f"item {row['id']}: must be handled; no disposition in {responses}")
            elif got.get("action") not in ACTIONS or len(str(got.get("reason") or "").split()) < 5:
                problems.append(f"item {row['id']}: disposition needs action {sorted(ACTIONS)} and a reason that says what changed or why not")
            elif got["action"] == "queued" and not str(got.get("checkpoint") or "").startswith("chk_"):
                problems.append(f"item {row['id']}: a queued disposition names its PI-queue checkpoint (chk_…)")
    return problems, summary


# ---------------------------------------------------------------------------
# venue scan
# ---------------------------------------------------------------------------
def scan_blockers(findings: list[dict]) -> list[str]:
    """Scan findings that keep the writing step open: everything above INFO, except an
    'input-unresolved' whose target is a macro parameter (\\input{#1} inside a macro definition
    names no file; the suite reports it; to be fixed upstream)."""
    kept = []
    for f in findings:
        if f.get("severity") == "INFO":
            continue
        if f.get("check") == "input-unresolved" and re.fullmatch(r"#+\d", str(f.get("after") or "")):
            continue
        where = f"{f.get('file')}:{f.get('line')}" if f.get("line") else str(f.get("file"))
        kept.append(f"{f.get('severity')} {f.get('check')} ({where}): {str(f.get('message'))[:200]}")
    return kept


def scan(root: Path, manuscript: str, venue: str, paper_type: str) -> list[str]:
    script = Path(os.environ.get("FU_RESEARCH_SUITE_ROOT", "/opt/fu-research-suite")) / SUITE_DIFF
    done = subprocess.run([sys.executable, "-I", str(script), "scan", manuscript, "--venue", venue,
                           "--paper-type", paper_type, "--json"], cwd=root, capture_output=True, text=True, timeout=600)
    try:
        return scan_blockers(json.loads(done.stdout)["findings"])
    except (ValueError, KeyError, TypeError):
        return [f"the venue scan did not run: {(done.stdout + done.stderr).strip()[-300:]}"]
