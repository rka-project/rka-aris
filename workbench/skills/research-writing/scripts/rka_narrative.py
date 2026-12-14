#!/usr/bin/env python3
"""Render RKA's adjudicated claims into the files ARIS's writing skills read.

Writes NARRATIVE_REPORT.md, CLAIM_MAP.json and CLAIM_GAPS.md into --out.
Projection only: every line comes from an RKA record; nothing is composed.

A claim is on the main line only when RKA says it may be written as a finding:
evidence_status supported or partially_supported, current, not stale, a scope
contract whose readiness is `ready`, and every paper it rests on read in full
(asked of the RKA gate; see rka_aris_bridge.literature). Without a gate the
papers cannot be checked and such claims are held back. Everything else is
listed with the reason it is held back.

  rka_narrative.py --root <aris project>            # uses .aris/rka.json
  rka_narrative.py --project-id prj_... --api-url URL --out DIR
  options: --claim clm_... (repeat) | --rq dec_... | --angle "query"
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # bridge repo root
from rka_aris_bridge import literature  # noqa: E402
from rka_aris_bridge.client import RkaClient, RkaError, items  # noqa: E402

MAIN_LINE = ("supported", "partially_supported")
PACK_LIMIT = 100
PAGE = 200


# -- selection ---------------------------------------------------------------
def all_claim_ids(client: RkaClient) -> list[str]:
    ids, offset = [], 0
    while True:
        page = items(client.get("/api/claims", limit=PAGE, offset=offset))
        ids += [c["id"] for c in page]
        if len(page) < PAGE:
            return ids
        offset += PAGE


def select(client: RkaClient, args) -> dict:
    """Returns the merged pack plus `selection`: what was asked for and whether
    every requested claim came back."""
    if args.rq or args.angle:
        body = {"limit": PACK_LIMIT, "research_question_ids": args.rq, "angle_queries": args.angle,
                "claim_ids": args.claim}
        pack = client.post("/api/graph/claim-verification-pack", {k: v for k, v in body.items() if v})
        pack["selection"] = {"mode": "query", "truncated": bool(pack.get("truncated"))}
        return pack
    wanted = args.claim or all_claim_ids(client)
    claims, not_found = [], {}
    for i in range(0, len(wanted), PACK_LIMIT):
        part = client.post("/api/graph/claim-verification-pack",
                           {"claim_ids": wanted[i:i + PACK_LIMIT], "limit": PACK_LIMIT})
        claims += part.get("claims") or []
        not_found.update(part.get("not_found") or {})
    return {"claims": claims, "selection": {"mode": "explicit" if args.claim else "all", "requested": len(wanted),
                                            "returned": len(claims), "not_found": not_found, "truncated": False}}


# -- classification ------------------------------------------------------------
def unique_warnings(entry: dict) -> list[dict]:
    """One line per warning code, with a count when the pack repeats it."""
    seen: dict[str, dict] = {}
    for w in entry.get("warnings") or []:
        code = w.get("code")
        if code in seen:
            seen[code]["count"] += 1
        else:
            seen[code] = {**w, "count": 1}
    return [{**w, "message": w.get("message", "") + (f" (x{w['count']})" if w["count"] > 1 else "")}
            for w in seen.values()]


def hold_reason(entry: dict) -> str | None:
    """None when the claim may be written as a finding; otherwise why not."""
    c = entry["claim"]
    if entry.get("unread_literature"):
        return "rests on literature not read in full: " + "; ".join(entry["unread_literature"])
    if c.get("stale"):
        return f"stale ({c.get('stale_reason') or c.get('staleness')})"
    if not (c.get("currentness") or {}).get("is_current", True):
        return "not current: " + "; ".join(c["currentness"].get("reasons") or ["superseded or retracted source"])
    if c.get("evidence_status") not in MAIN_LINE:
        return f"evidence_status = {c.get('evidence_status') or 'unassessed'}"
    readiness = (entry.get("scope") or {}).get("readiness")
    if readiness != "ready":
        return f"scope contract not ready ({readiness or 'none'}): conditions under which it holds are not reviewed"
    return None


# -- formatting ----------------------------------------------------------------
def fmt_value(value, unit) -> str:
    if isinstance(value, list):
        value = ", ".join(map(str, value))
    return f"{value}{(' ' + unit) if unit else ''}"


def scope_lines(entry: dict) -> list[str]:
    scope = entry.get("scope") or {}
    contract = scope.get("contract") or {}
    lines = [f"Scope readiness: {scope.get('readiness', 'none')} (revision {contract.get('revision', 0)}, "
             f"{contract.get('review_status', 'draft')})"]
    for cond in contract.get("conditions") or []:
        lines.append(f"Condition: {cond.get('kind')} {cond.get('key')} {cond.get('operator')} "
                     f"{fmt_value(cond.get('value'), cond.get('unit'))}" + (f" ({cond['note']})" if cond.get("note") else ""))
    lines.append(f"Extension policy: {contract.get('extension_policy') or 'unset'}")
    lines += [f"May extend to: {x}" for x in contract.get("allowed_extensions") or []]
    lines += [f"Never claim: {x}" for x in contract.get("prohibited_extensions") or []]
    if contract.get("falsifier"):
        lines.append(f"Falsifier ({contract.get('falsifier_status')}): {contract['falsifier']}")
    lines.append(f"Uncertainty: {contract.get('uncertainty', 'unknown')}"
                 + (f", {contract['uncertainty_note']}" if contract.get("uncertainty_note") else ""))
    lines += [f"Disconfirming claim: {x}" for x in contract.get("disconfirming_claim_ids") or []]
    return lines


def fmt_observation(ev: dict) -> str:
    o = ev.get("observation") or {}
    value = o.get("value_real") if o.get("value_real") is not None else o.get("value_text")
    line = f"- [{ev.get('role', '?')}, {o.get('direction', '?')}] {o.get('name', '')}: {fmt_value(value, o.get('unit'))}"
    extra = [f"N={o['sample_size']}" if o.get("sample_size") is not None else "",
             o.get("uncertainty_note") or "",
             f"run {ev['run']['id']} audit: {(ev['run'].get('audit') or {}).get('status', 'unverified')}" if ev.get("run") else "",
             f"obs {o.get('id')}"]
    line += "  (" + "; ".join(x for x in extra if x) + ")"
    if o.get("summary"):
        line += f"\n  {o['summary']}"
    return line


def stable_labels(previous: list[dict], main: list[dict]) -> dict[str, str]:
    """Keep each claim's C# across renders so manuscript references stay valid.
    New claims take the next free number; numbers are never reused."""
    labels = {e["clm_id"]: e["label"] for e in previous}
    used = [int(lbl[1:]) for lbl in labels.values() if lbl[1:].isdigit()]
    nxt = max(used, default=0) + 1
    for e in main:
        cid = e["claim"]["id"]
        if cid not in labels:
            labels[cid] = f"C{nxt}"
            nxt += 1
    return labels


# -- render ----------------------------------------------------------------------
def attach_reading(client: RkaClient, pack: dict) -> dict:
    """Mark each claim with the papers it rests on that fail the full-text gate."""
    for e in pack.get("claims") or []:
        papers = literature.claim_literature(client, e["claim"]["id"])
        try:
            e["unread_literature"] = [f"{s.lit_id} [{s.state.value}]" for s in literature.held(client, papers)]
        except RkaError as exc:      # no gate in front of this RKA: nothing can be shown to be read
            e["unread_literature"] = [f"{p} [unchecked: {exc.status}]" for p in sorted(papers)]
    return pack


def render(pack: dict, project_id: str, previous_map: list[dict]) -> tuple[str, list[dict], str]:
    entries = pack.get("claims") or []
    main = [e for e in entries if hold_reason(e) is None]
    held = [e for e in entries if hold_reason(e) is not None]
    labels = stable_labels(previous_map, main)
    main.sort(key=lambda e: int(labels[e["claim"]["id"]][1:]))
    sel = pack["selection"]
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    head = (f"<!-- Rendered from RKA project {project_id} at {stamp} by rka_narrative.py. "
            "Projection of records; regenerate instead of editing. Story and framing go in STORY.md. -->\n\n")

    complete = not sel.get("truncated") and not sel.get("not_found") and sel.get("returned", 0) == sel.get("requested", sel.get("returned", 0))
    out = [head + "# Narrative report (from RKA)\n",
           f"Selection: {sel['mode']}, {len(entries)} claim(s) returned"
           + ("" if complete else " **INCOMPLETE: some requested claims were not returned; see CLAIM_GAPS.md**") + "\n",
           "## Claims\n"]
    gaps = ["# Claim gaps (for the PI)\n"]
    if not complete:
        gaps.append(f"## Selection incomplete\n- {json.dumps(sel)}\n")
    if not main:
        out.append("_No claim in RKA may be written as a finding yet (supported or partially supported, current, "
                   "reviewed scope). Nothing may be stated as a result._\n")
    claim_map = []
    for e in main:
        c, label = e["claim"], labels[e["claim"]["id"]]
        partial = c["evidence_status"] == "partially_supported"
        out.append(f"- **{label}** `{c['id']}` ({c['evidence_status']})"
                   f"{' **[state with its qualifier]**' if partial else ''}: {c['content']}")
        out += [f"   - {line}" for line in scope_lines(e)]
        out.append("")
        claim_map.append({"label": label, "clm_id": c["id"], "evidence_status": c["evidence_status"],
                          "scope_readiness": "ready", "scope_revision": ((e.get("scope") or {}).get("contract") or {}).get("revision"),
                          "text": c["content"]})
        warnings = unique_warnings(e)
        if warnings or partial:
            gaps.append(f"## {label} `{c['id']}`: {c['content']}\n")
            if partial:
                gaps.append("- Partially supported: the paper must carry the qualifier where the claim is made.")
            gaps += [f"- {w.get('code')}: {w.get('message')}" for w in warnings]
            gaps.append("")

    out.append("## Evidence\n")
    for e in main:
        out.append(f"### {labels[e['claim']['id']]} `{e['claim']['id']}`\n")
        out += [fmt_observation(ev) for ev in e.get("evidence") or []] or ["- (no reviewed evidence attached)"]
        summary = e.get("evidence_summary") or {}
        if summary:
            out.append(f"\nBy role: {summary.get('by_role')}; by direction: {summary.get('by_direction')}")
        out += [f"- Contradiction: {json.dumps(con, ensure_ascii=False)[:300]}" for con in e.get("contradictions") or []]
        out.append("")

    out.append("## Known caveats\n")
    caveats = sorted({w.get("code") for e in main for w in e.get("warnings") or []} - {None})
    out += [f"- {code}" for code in caveats] or ["- none recorded"]
    out.append("\n## Held back from the main line\n")
    out += [f"- `{e['claim']['id']}` ({hold_reason(e)}): {e['claim']['content']}" for e in held] or ["- none"]
    for e in held:
        gaps.append(f"## Held back `{e['claim']['id']}`: {e['claim']['content']}\n- {hold_reason(e)}")
        gaps += [f"- {w.get('code')}: {w.get('message')}" for w in unique_warnings(e)]
        gaps += [f"- scope: {f.get('code')} ({f.get('severity')})" for f in (e.get("scope") or {}).get("findings") or []]
        gaps.append("")
    if len(gaps) == 1:
        gaps.append("No gaps recorded.")
    # Retired labels stay in the map so a number is never reused for another claim.
    retired = [p for p in previous_map if p["clm_id"] not in {m["clm_id"] for m in claim_map}]
    claim_map += [{**p, "retired": True} for p in retired]
    return "\n".join(out) + "\n", claim_map, "\n".join(gaps) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=Path.cwd())
    ap.add_argument("--project-id")
    ap.add_argument("--api-url")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--claim", action="append")
    ap.add_argument("--rq", action="append")
    ap.add_argument("--angle", action="append")
    args = ap.parse_args()
    cfg_path = args.root / ".aris" / "rka.json"
    cfg = json.loads(cfg_path.read_text()) if cfg_path.exists() else {}
    project_id = args.project_id or cfg.get("project_id")
    api_url = args.api_url or cfg.get("api_url") or "http://127.0.0.1:9712"
    if not project_id:
        sys.exit("rka_narrative: no project id (pass --project-id or run rka-aris init)")
    out = args.out or args.root
    map_path = out / "CLAIM_MAP.json"
    previous = json.loads(map_path.read_text()) if map_path.exists() else []
    client = RkaClient(api_url, project_id)
    try:
        client.check_contract()
        narrative, claim_map, gaps = render(attach_reading(client, select(client, args)), project_id, previous)
    except RkaError as exc:
        sys.exit(f"rka_narrative: {exc}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "NARRATIVE_REPORT.md").write_text(narrative)
    map_path.write_text(json.dumps(claim_map, indent=2, ensure_ascii=False))
    (out / "CLAIM_GAPS.md").write_text(gaps)
    live = [m for m in claim_map if not m.get("retired")]
    print(f"rka_narrative: {len(live)} main-line claim(s) -> {out}/NARRATIVE_REPORT.md, CLAIM_MAP.json, CLAIM_GAPS.md")


if __name__ == "__main__":
    main()
