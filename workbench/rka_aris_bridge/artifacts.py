"""Parse ARIS artifacts into plain records. Pure: reads files, never calls RKA.

Sources, as fixed by ARIS's artifact contracts (AGENT_GUIDE.md):
  research-wiki/{papers,ideas,experiments,claims}/*.md   YAML-frontmatter pages
  research-wiki/graph/edges.jsonl                        typed edges
  EXPERIMENT_AUDIT.json, PAPER_CLAIM_AUDIT.json,
  CITATION_AUDIT.json, KILL_ARGUMENT.json                audit verdicts
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

NODE_DIRS = {"papers": "paper", "ideas": "idea", "experiments": "exp", "claims": "claim"}
AUDIT_FILES = ("EXPERIMENT_AUDIT.json", "PAPER_CLAIM_AUDIT.json", "CITATION_AUDIT.json", "KILL_ARGUMENT.json")
# Sections ARIS regenerates or leaves as placeholders; excluded from the content hash.
_VOLATILE_SECTIONS = {"Connections"}


def _digest(obj: object) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True)
class Node:
    kind: str                     # paper | idea | exp | claim
    key: str                      # ARIS node_id, e.g. "exp:exp-001"
    path: Path
    fm: dict
    sections: dict[str, str]
    title: str

    @property
    def hash(self) -> str:
        fm = {k: v for k, v in self.fm.items() if k != "added"}
        return _digest([fm, {k: v for k, v in self.sections.items() if k not in _VOLATILE_SECTIONS}])

    def section(self, name: str) -> str:
        text = self.sections.get(name, "").strip()
        return "" if text.startswith("_TODO") else text


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    type: str
    evidence: str

    @property
    def key(self) -> str:
        return f"edge:{self.src}|{self.type}|{self.dst}"

    @property
    def hash(self) -> str:
        return _digest([self.src, self.dst, self.type, self.evidence])


@dataclass(frozen=True)
class Audit:
    file: str
    path: Path
    skill: str
    verdict: str                  # PASS | WARN | FAIL | BLOCKED | ERROR | NOT_APPLICABLE
    summary: str
    reviewer: str
    raw: dict = field(repr=False)
    hash: str = ""

    @property
    def key(self) -> str:
        return f"audit:{self.file}"


def _scalar(raw: str):
    raw = raw.strip()
    if raw in ("", "null", "~"):
        return None if raw else ""
    if raw[0] in "[\"{":
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw.strip('"')
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    return raw


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """The subset of YAML research_wiki.py emits: scalars, JSON-style lists,
    and one level of indented mapping (external_ids)."""
    if not text.startswith("---\n"):
        return {}, text
    end = text.index("\n---", 4)
    fm: dict = {}
    parent = None
    for line in text[4:end].splitlines():
        if not line.strip():
            continue
        if line.startswith((" ", "\t")) and parent is not None:
            k, _, v = line.strip().partition(":")
            fm[parent][k.strip()] = _scalar(v)
            continue
        k, _, v = line.partition(":")
        if v.strip() == "":
            parent = k.strip()
            fm[parent] = {}
        else:
            parent = None
            fm[k.strip()] = _scalar(v)
    return fm, text[end + 4:]


def parse_sections(body: str) -> tuple[str, dict[str, str]]:
    title, sections, current = "", {}, None
    for line in body.splitlines():
        if line.startswith("# ") and not title:
            title = line[2:].strip()
        elif line.startswith("## "):
            current = line[3:].strip()
            sections[current] = ""
        elif current:
            sections[current] += line + "\n"
    return title, {k: v.strip() for k, v in sections.items()}


def load_nodes(wiki: Path) -> list[Node]:
    nodes = []
    for dirname, kind in NODE_DIRS.items():
        for path in sorted((wiki / dirname).glob("*.md")):
            fm, body = parse_frontmatter(path.read_text(encoding="utf-8"))
            title, sections = parse_sections(body)
            key = fm.get("node_id") or f"{kind}:{path.stem}"
            nodes.append(Node(kind, key, path, fm, sections, fm.get("title") or fm.get("name") or title))
    return nodes


def load_edges(wiki: Path) -> list[Edge]:
    path = wiki / "graph" / "edges.jsonl"
    if not path.exists():
        return []
    edges = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            e = json.loads(line)
            edge = Edge(e["from"], e["to"], e["type"], e.get("evidence", ""))
            edges[edge.key] = edge  # last write wins, as in ARIS's materialized graph
    return list(edges.values())


def load_audits(project: Path) -> list[Audit]:
    found = []
    for name in AUDIT_FILES:
        for path in [project / name, *sorted(project.glob(f"*/{name}"))]:
            if not path.exists():
                continue
            raw_bytes = path.read_bytes()
            j = json.loads(raw_bytes)
            verdict = str(j.get("verdict") or j.get("overall_verdict") or "ERROR").upper()
            reviewer = j.get("reviewer_model") or j.get("auditor") or "unknown"
            found.append(Audit(
                file=str(path.relative_to(project)), path=path,
                skill=j.get("audit_skill") or name.removesuffix(".json").lower().replace("_", "-"),
                verdict=verdict, summary=j.get("summary") or "", reviewer=str(reviewer),
                raw=j, hash=hashlib.sha256(raw_bytes).hexdigest()))
    return found
