"""Full-text reading rule for literature that bears on decisions and claims.

RKA records no evidence that a paper was read beyond its abstract: `status`
and `grounding_verified` are asserted by the caller. The RKA gate
(workbench/gate) recomputes the evidence on every gated write instead of
trusting a flag, with the functions in this module; the bridge CLI only asks
the gate (`/gate/lit/...`). One implementation of the judgment, run by the gate.

A paper is READ when all of these hold:
  1. its full text is registered with the gate (`/gate/lit/register`), which
     computed the file's hash and extracted the text itself and keeps both in
     its own store, where agents cannot write;
  2. if the file was supplied by an agent, or the entry's title, DOI or URL was
     changed by an agent, or the entry's title is not in the text, the PI has
     confirmed (checkpoint `[FULLTEXT-CONFIRM lit_...]`, resolved "confirm")
     that the file is the paper;
  3. the reading quotes recorded with `process_paper` (claims derived from a
     journal entry that is `informed_by` the paper) are all found verbatim in
     that text, and at least MIN_BODY_QUOTES distinct ones of MIN_QUOTE_CHARS
     or more lie in the body: outside the abstract and after it.

Otherwise the paper is held. A paper whose full text cannot be obtained is
raised to the PI as a checkpoint `[FULLTEXT lit_...]`; only the PI's
resolution starting with "WAIVE" lets it pass unread.
"""
from __future__ import annotations

import base64
import os
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path

from .client import RkaClient

MIN_BODY_QUOTES = 2
MIN_QUOTE_CHARS = 40
MIN_FULLTEXT_CHARS = 4000
CACHE = Path(os.environ.get("RKA_FULLTEXT_CACHE", "~/.cache/rka-fulltext")).expanduser()   # agent-side reading copy
REQUEST_TAG = "[FULLTEXT {lit}]"
CONFIRM_TAG = "[FULLTEXT-CONFIRM {lit}]"

# Writes that turn literature into a conclusion.
GATED_EVIDENCE_STATUS = {"supported", "partially_supported", "contradicted"}
GATED_CLUSTER_CONFIDENCE = {"strong", "moderate", "refuted", "contested"}
GATED_RQ_STATUS = {"answered", "partially_answered"}


class State(str, Enum):
    READ = "read"                       # full text registered and quoted from its body
    WAIVED = "waived"                   # the PI accepted use without full text
    NO_FULLTEXT = "no_fulltext"         # nothing registered, or the PI rejected the file
    TEXT_MISSING = "text_missing"       # bound before the gate kept texts; register the file again
    NOT_READ = "not_read"               # full text present, too few body quotes
    QUOTE_NOT_FOUND = "quote_not_found" # a recorded quote is not in the full text
    REQUESTED = "requested"             # raised to the PI, not yet answered
    UNCONFIRMED = "unconfirmed"         # the PI has not confirmed that the file is the paper

    @property
    def passes(self) -> bool:
        return self in (State.READ, State.WAIVED)


@dataclass
class Standing:
    lit_id: str
    title: str
    state: State
    detail: str = ""
    body_quotes: int = 0
    missing_quotes: list[str] = field(default_factory=list)

    def line(self) -> str:
        return f"{self.lit_id} [{self.state.value}] {self.title[:80]}: {self.detail}"

    def to_dict(self) -> dict:
        return {**asdict(self), "state": self.state.value, "line": self.line()}

    @classmethod
    def from_dict(cls, d: dict) -> "Standing":
        return cls(d["lit_id"], d.get("title") or d["lit_id"], State(d["state"]), d.get("detail", ""),
                   d.get("body_quotes", 0), d.get("missing_quotes") or [])


# -- text --------------------------------------------------------------------
_LIGATURES = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    for k, v in _LIGATURES.items():
        text = text.replace(k, v)
    text = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", text)        # words hyphenated across lines
    text = re.sub(r"[‘’‚‛]", "'", text)
    text = re.sub(r"[“”„]", '"', text)
    text = re.sub(r"[‐-―−]", "-", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", normalize(t or "")).strip()


def title_in_text(title: str, text: str) -> bool:
    """The entry's title appears near the start of the text (letters and digits only)."""
    t = norm_title(title)
    head = norm_title(text[: max(20000, len(text) // 10)])
    return len(t) >= 8 and t in head


def abstract_region_end(body: str, abstract: str) -> int:
    """Offset in the normalized full text where the abstract ends; quotes before it
    do not count. Two readings, and the later one wins: where the given abstract
    ends in the text, and the span from the paper's own "abstract" heading to the
    first "introduction" after it."""
    stored = 0
    if abstract:
        pos = body.find(abstract[-80:])
        if pos >= 0:
            stored = pos + len(abstract[-80:])
    heading = 0
    start = body.find("abstract")
    if 0 <= start < len(body) // 5:
        intro = body.find("introduction", start)
        if intro > start:
            heading = intro
    return max(stored, heading)


def judge(text: str, abstracts: list[str], quotes: list[str]) -> tuple[int, list[str]]:
    """(distinct body quotes, quotes not in the text). Every abstract given counts: the one
    held when the text was registered and the one RKA holds now, so editing it can only
    make the judgment stricter."""
    body = normalize(text)
    abs_norm = [a for a in (normalize(x or "") for x in abstracts) if a]
    end = max([abstract_region_end(body, a) for a in abs_norm] + [abstract_region_end(body, "")])
    missing, counted = [], set()
    for q in quotes:
        nq = normalize(q)
        pos = body.find(nq) if nq else -1
        if pos < 0:
            missing.append(q)
        elif len(nq) >= MIN_QUOTE_CHARS and not any(nq in a for a in abs_norm) and pos >= end:
            counted.add(nq)
    return len(counted), missing


# -- RKA reads ------------------------------------------------------------------
def reading_quotes(client: RkaClient, lit_id: str) -> list[str]:
    """Verbatim passages recorded with process_paper for this paper."""
    graph = client.get(f"/api/graph/ego/{lit_id}", depth=2)
    readings = {e["source"] for e in graph.get("edges", [])
                if e["target"] == lit_id and e["link_type"] == "informed_by" and e["source"].startswith("jrn_")}
    claims = {e["source"] for e in graph.get("edges", [])
              if e["link_type"] == "derived_from" and e["target"] in readings}
    return [client.get(f"/api/claims/{c}")["content"] for c in sorted(claims)]


def journal_literature(client: RkaClient, journal_ids) -> set[str]:
    out = set()
    for j in journal_ids or []:
        out |= set(client.get(f"/api/notes/{j}").get("related_literature") or [])
    return out


def decision_literature(client: RkaClient, decision_id: str) -> set[str]:
    d = client.get(f"/api/decisions/{decision_id}")
    return set(d.get("related_literature") or []) | journal_literature(client, d.get("related_journal"))


def claim_literature(client: RkaClient, claim_id: str) -> set[str]:
    c = client.get(f"/api/claims/{claim_id}")
    src = c.get("source_entry_id") or ""
    return journal_literature(client, [src]) if src.startswith("jrn_") else set()


def cluster_literature(client: RkaClient, cluster_id: str) -> set[str]:
    claims = client.get(f"/api/research-map/cluster/{cluster_id}/claims")
    out = set()
    for c in (claims if isinstance(claims, list) else claims.get("claims") or claims.get("items") or []):
        out |= claim_literature(client, c["id"])
    return out


# -- the judgment ------------------------------------------------------------------
def standing(client: RkaClient, lit_id: str, binding: dict | None, requests: list[dict]) -> Standing:
    """Whether a paper is read. `binding` and `requests` come from the gate's store:
    binding  {sha256, source_id, origin, filename, text, abstract, needs_confirmation
              (reason or None), confirm_checkpoint, verdict (confirm|reject|None), resolution}
    requests [{checkpoint_id, status (open|resolved), waived, resolution}]"""
    lit = client.get(f"/api/literature/{lit_id}")
    title = lit.get("title") or lit_id
    for r in requests:
        if r.get("waived"):
            return Standing(lit_id, title, State.WAIVED, f"the PI waived full text ({r['checkpoint_id']}): "
                                                         f"{r.get('resolution')}")
    if binding is None:
        open_cp = [r["checkpoint_id"] for r in requests if r.get("status") == "open"]
        if open_cp:
            return Standing(lit_id, title, State.REQUESTED, f"waiting for the PI ({', '.join(open_cp)})")
        return Standing(lit_id, title, State.NO_FULLTEXT, "no full text registered")
    sha, name, chk = binding["sha256"], binding.get("filename") or binding.get("origin"), binding.get("confirm_checkpoint")
    if binding.get("verdict") == "reject":
        return Standing(lit_id, title, State.NO_FULLTEXT,
                        f"the PI rejected {name} as the paper ({chk}): {binding.get('resolution')}")
    confirmed = ""
    if binding.get("needs_confirmation"):
        if binding.get("verdict") != "confirm":
            where = f"waiting for the PI ({chk})" if chk else \
                f"no confirmation requested; run `rka-aris lit fetch {lit_id} --mission mis_...`"
            return Standing(lit_id, title, State.UNCONFIRMED,
                            f"{binding['needs_confirmation']}: file {name} (sha256 {sha[:12]}); the PI must confirm it "
                            f"is the paper: {where}. Cite the paper for existence only until then")
        confirmed = f"; file {name} confirmed by the PI ({chk})"
    if not binding.get("text"):
        return Standing(lit_id, title, State.TEXT_MISSING,
                        f"full text {binding.get('source_id')} was bound before the gate kept texts; run "
                        f"`rka-aris lit fetch {lit_id}` again (the same file keeps the PI's confirmation)")
    in_body, missing = judge(binding["text"], [binding.get("abstract") or "", lit.get("abstract") or ""],
                             reading_quotes(client, lit_id))
    if missing:
        return Standing(lit_id, title, State.QUOTE_NOT_FOUND,
                        f"{len(missing)} recorded quote(s) are not in the full text", in_body, missing)
    if in_body < MIN_BODY_QUOTES:
        return Standing(lit_id, title, State.NOT_READ,
                        f"{in_body} quote(s) from the body; need {MIN_BODY_QUOTES} distinct ones of at least "
                        f"{MIN_QUOTE_CHARS} characters, outside the abstract, recorded with process_paper", in_body)
    return Standing(lit_id, title, State.READ,
                    f"{in_body} body quotes verified against {binding.get('source_id')}{confirmed}", in_body)


# -- the bridge's side: ask the gate ------------------------------------------------------
def status(client: RkaClient, lit_id: str) -> Standing:
    return Standing.from_dict(client.get(f"/gate/lit/status/{lit_id}"))


def held(client: RkaClient, lit_ids) -> list[Standing]:
    return [s for s in (status(client, lit) for lit in sorted(lit_ids)) if not s.state.passes]


def register(client: RkaClient, lit_id: str, file: Path | None = None, mission_id: str | None = None) -> dict:
    """Ask the gate to register the full text: a file you have (its bytes are sent; the gate
    hashes and extracts it), or none, and the gate looks for one itself."""
    body: dict = {"lit_id": lit_id, "mission_id": mission_id}
    if file is not None:
        body.update(filename=file.name, file_base64=base64.b64encode(file.read_bytes()).decode())
    return client.post("/gate/lit/register", body)


def request(client: RkaClient, lit_id: str, mission_id: str, why: str) -> dict:
    return client.post("/gate/lit/request", {"lit_id": lit_id, "mission_id": mission_id, "why": why})


def audit(client: RkaClient) -> dict:
    return client.get("/gate/audit/lit")


def save_text(client: RkaClient, lit_id: str) -> Path:
    """The text the gate extracted, written where the agent reads it. Quotes are checked
    against the gate's copy, never this one."""
    got = client.get(f"/gate/lit/text/{lit_id}")
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"{lit_id}.txt"
    path.write_text(got["text"], encoding="utf-8")
    return path
