"""Full-text reading gate for literature that bears on decisions and claims.

RKA records no evidence that a paper was read beyond its abstract: `status`
and `grounding_verified` are asserted by the caller. This module recomputes the
evidence every time instead of trusting a flag.

A paper is READ when all of these hold:
  1. its full text is registered in RKA (`register_source`, SHA-256 recorded),
     and tagged on the literature entry as `fulltext-src:<src_id>`;
  2. the extracted text of exactly those bytes is in the local cache;
  3. the reading quotes recorded with `process_paper` (claims derived from a
     journal entry that is `informed_by` the paper) are all found verbatim in
     that text, and at least MIN_BODY_QUOTES of them lie in the body: outside
     the abstract and after it in the document.

Otherwise the paper is held. A paper whose full text cannot be obtained is
raised to the researcher as a checkpoint `[FULLTEXT lit_...]`. Only
the researcher's resolution starting with "WAIVE" lets it pass unread.

A file the agent supplies itself (`fetch --file`, origin `provided:<name>`) is
held as UNCONFIRMED until the researcher resolves the checkpoint
`[FULLTEXT-CONFIRM lit_...]` with a resolution starting "confirm" (one starting
"reject" makes the paper NO_FULLTEXT). Files found by Zotero, arXiv, OpenAlex
or CORE need no confirmation.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from .client import RkaClient, RkaError, items

MIN_BODY_QUOTES = 2
MIN_QUOTE_CHARS = 40
MIN_FULLTEXT_CHARS = 4000
CACHE = Path(os.environ.get("RKA_FULLTEXT_CACHE", "~/.cache/rka-fulltext")).expanduser()
CHECKPOINT_TAG = "[FULLTEXT {lit}]"
CONFIRM_TAG = "[FULLTEXT-CONFIRM {lit}]"


class State(str, Enum):
    READ = "read"                       # full text registered and quoted from its body
    WAIVED = "waived"                   # researcher accepted use without full text
    NO_FULLTEXT = "no_fulltext"         # nothing registered
    TEXT_MISSING = "text_missing"       # registered, but this machine has no cached text
    NOT_READ = "not_read"               # full text present, too few body quotes
    QUOTE_NOT_FOUND = "quote_not_found" # a recorded quote is not in the full text
    REQUESTED = "requested"             # raised to the researcher, not yet answered
    UNCONFIRMED = "unconfirmed"         # a file the agent supplied; the researcher has not confirmed it is the paper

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


def extract_text(path: Path) -> str:
    if path.suffix.lower() != ".pdf":
        return path.read_text(encoding="utf-8", errors="replace")
    if shutil.which("pdftotext"):
        out = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, timeout=300)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout
    from pypdf import PdfReader  # fallback
    return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)


def cached_text(sha256: str) -> str | None:
    p = CACHE / f"{sha256}.txt"
    return p.read_text(encoding="utf-8") if p.exists() else None


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def abstract_region_end(body: str, abstract: str) -> int:
    """Offset in the normalized full text where the abstract ends; quotes before it
    do not count. Two readings, and the later one wins: where the abstract RKA holds
    ends in the text, and the span from the paper's own "abstract" heading to the
    first "introduction" after it. The stored abstract is editable; taking the later
    end means editing it can only make the gate stricter."""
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


# -- RKA reads ------------------------------------------------------------------
def _tag(lit: dict, prefix: str) -> str | None:
    return next((t[len(prefix):] for t in lit.get("tags") or [] if t.startswith(prefix)), None)


def reading_quotes(client: RkaClient, lit_id: str) -> list[str]:
    """Verbatim passages recorded with process_paper for this paper."""
    graph = client.get(f"/api/graph/ego/{lit_id}", depth=2)
    readings = {e["source"] for e in graph.get("edges", [])
                if e["target"] == lit_id and e["link_type"] == "informed_by" and e["source"].startswith("jrn_")}
    claims = {e["source"] for e in graph.get("edges", [])
              if e["link_type"] == "derived_from" and e["target"] in readings}
    return [client.get(f"/api/claims/{c}")["content"] for c in sorted(claims)]


def fulltext_checkpoints(client: RkaClient, lit_id: str, tag: str | None = None) -> list[dict]:
    tag = tag or CHECKPOINT_TAG.format(lit=lit_id)
    found = {}
    for status in ("open", "resolved"):   # an unknown status filter silently returns []
        for c in items(client.get("/api/checkpoints", status=status, limit=200)):
            if (c.get("description") or "").startswith(tag):
                found[c["id"]] = c
    return list(found.values())


def confirmation_checkpoints(client: RkaClient, lit_id: str, sha: str) -> list[dict]:
    """The checkpoints asking the researcher to confirm the file with this SHA-256 is the paper."""
    return [c for c in fulltext_checkpoints(client, lit_id, CONFIRM_TAG.format(lit=lit_id))
            if (c.get("description") or "").startswith(f"{CONFIRM_TAG.format(lit=lit_id)} sha256={sha} ")]


def _pi_answer(c: dict, word: str) -> bool:
    return c.get("status") == "resolved" and c.get("resolved_by") == "pi" \
        and (c.get("resolution") or "").strip().lower().startswith(word)


def standing(client: RkaClient, lit_id: str) -> Standing:
    lit = client.get(f"/api/literature/{lit_id}")
    title = lit.get("title") or lit_id
    checkpoints = fulltext_checkpoints(client, lit_id)
    for c in checkpoints:
        if c.get("status") == "resolved" and c.get("resolved_by") == "pi" \
                and (c.get("resolution") or "").strip().lower().startswith("waive"):
            return Standing(lit_id, title, State.WAIVED, f"researcher waived full text ({c['id']}): {c['resolution']}")

    for prefix in ("fulltext-src:", "fulltext-sha256:", "fulltext-text-sha256:", "fulltext-abstract-sha256:"):
        if sum(1 for t in lit.get("tags") or [] if t.startswith(prefix)) > 1:
            return Standing(lit_id, title, State.NO_FULLTEXT, f"more than one {prefix} tag; rerun `rka-aris lit fetch`")
    src_id, sha = _tag(lit, "fulltext-src:"), _tag(lit, "fulltext-sha256:")
    if src_id:   # RKA lowercases tags; ids are case-sensitive in lookups (ULID body is upper case)
        src_id = "src_" + src_id.removeprefix("src_").upper()
    if not src_id or not sha:
        open_cp = [c["id"] for c in checkpoints if c.get("status") != "resolved"]
        if open_cp:
            return Standing(lit_id, title, State.REQUESTED, f"waiting for the researcher ({', '.join(open_cp)})")
        return Standing(lit_id, title, State.NO_FULLTEXT, "no full text registered")
    source = client.get(f"/api/sources/{src_id}")
    source = source.get("source", source)
    if (source.get("content_hash") or "").removeprefix("sha256:") != sha:
        return Standing(lit_id, title, State.NO_FULLTEXT, f"registered source {src_id} does not match the recorded hash")
    text = cached_text(sha)
    if text is None:
        return Standing(lit_id, title, State.TEXT_MISSING, f"full text {src_id} not in {CACHE}; rerun `rka-aris lit fetch`")
    # The cached text lives where the agent can write; it counts only if it is the text
    # extracted at registration, whose hash is in a tag the gate protects.
    bound = _tag(lit, "fulltext-text-sha256:")
    if not bound or text_sha256(text) != bound:
        return Standing(lit_id, title, State.TEXT_MISSING,
                        f"cached text for {src_id} is not the text extracted at registration; rerun `rka-aris lit fetch`")
    # The abstract decides where the body starts; it must be the one held at registration.
    if _tag(lit, "fulltext-abstract-sha256:") != text_sha256(lit.get("abstract") or ""):
        return Standing(lit_id, title, State.TEXT_MISSING,
                        "the abstract changed after the full text was registered; rerun `rka-aris lit fetch`")
    origin = ((source.get("provenance") or {}).get("origin") or "")
    confirmed = ""
    if origin.startswith("provided:"):
        name = origin.removeprefix("provided:")
        asked = confirmation_checkpoints(client, lit_id, sha)
        rejected = next((c for c in asked if _pi_answer(c, "reject")), None)
        if rejected:
            return Standing(lit_id, title, State.NO_FULLTEXT,
                            f"the researcher rejected {name} as the paper ({rejected['id']}): {rejected['resolution']}")
        ok = next((c for c in asked if _pi_answer(c, "confirm")), None)
        if not ok:
            where = f"waiting for the researcher ({', '.join(c['id'] for c in asked)})" if asked else \
                f"no confirmation requested; rerun `rka-aris lit fetch {lit_id} --file <file> --mission mis_...`"
            return Standing(lit_id, title, State.UNCONFIRMED,
                            f"file {name} (sha256 {sha[:12]}) supplied by the agent; the researcher must confirm it is "
                            f"the paper: {where}. Cite the paper for existence only until then")
        confirmed = f"; supplied file {name} confirmed by the researcher ({ok['id']})"

    body, abstract = normalize(text), normalize(lit.get("abstract") or "")
    abstract_end = abstract_region_end(body, abstract)
    quotes = reading_quotes(client, lit_id)
    missing, in_body = [], 0
    for q in quotes:
        nq = normalize(q)
        pos = body.find(nq)
        if pos < 0:
            missing.append(q)
        elif len(nq) >= MIN_QUOTE_CHARS and nq not in abstract and pos >= abstract_end:
            in_body += 1
    if missing:
        return Standing(lit_id, title, State.QUOTE_NOT_FOUND,
                        f"{len(missing)} recorded quote(s) are not in the full text", in_body, missing)
    if in_body < MIN_BODY_QUOTES:
        return Standing(lit_id, title, State.NOT_READ,
                        f"{in_body} quote(s) from the body; need {MIN_BODY_QUOTES} of at least {MIN_QUOTE_CHARS} "
                        "characters, outside the abstract, recorded with process_paper", in_body)
    return Standing(lit_id, title, State.READ, f"{in_body} body quotes verified against {src_id}{confirmed}", in_body)


# -- what a write depends on ---------------------------------------------------------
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
    return journal_literature(client, [c["source_entry_id"]]) if c.get("source_entry_id", "").startswith("jrn_") else set()


def held(client: RkaClient, lit_ids) -> list[Standing]:
    return [s for s in (standing(client, lit) for lit in sorted(lit_ids)) if not s.state.passes]


# -- obtaining the full text -------------------------------------------------------------
_SECRET_HEADERS = {"zotero-api-key", "authorization"}


class _NoCredentialRedirect(urllib.request.HTTPRedirectHandler):
    """urllib copies request headers onto a redirect. Zotero answers a file request with a
    redirect to S3, which carried the Zotero key along.
    Drop credentials whenever a redirect leaves the original host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            for h in list(new.headers):
                if h.lower() in _SECRET_HEADERS:
                    del new.headers[h]
        return new


_OPENER = urllib.request.build_opener(_NoCredentialRedirect)


def _open(req, timeout: int):
    return _OPENER.open(req, timeout=timeout)


def _download(url: str, dest: Path, headers: dict | None = None) -> bool:
    req = urllib.request.Request(url, headers={"User-Agent": "rka-aris-bridge/0.1 (research literature fetch)",
                                               **(headers or {})})
    try:
        with _open(req, timeout=60) as r:
            if "pdf" not in (r.headers.get("Content-Type") or "") and not url.endswith(".pdf") and "arxiv.org/pdf" not in url:
                return False
            dest.write_bytes(r.read())
        return dest.stat().st_size > 10_000
    except OSError:
        return False


def _arxiv_id(lit: dict) -> str | None:
    for s in (lit.get("url") or "", lit.get("doi") or ""):
        m = re.search(r"arxiv\.org/(?:abs|pdf)/([\w.\-/]+?)(?:v\d+)?(?:\.pdf)?$", s, re.I) or \
            re.search(r"10\.48550/arxiv\.([\w.\-]+)", s, re.I)
        if m:
            return m.group(1)
    return None


def _norm_doi(doi: str) -> str:
    return re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", (doi or "").strip(), flags=re.I).lower()


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


USER_AGENT = "rka-aris-bridge/0.1 (research literature fetch)"   # CORE's Cloudflare rejects Python's default (error 1010)


def _get_json(url: str, headers: dict):
    with _open(urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers}), timeout=30) as r:
        return json.load(r)


def _zotero_matches(base: str, h: dict, doi: str, title: str) -> list[str]:
    """Keys of top-level items whose DOI, or failing that exact title, matches.
    Zotero's quick search does not cover the DOI field, so read every top-level
    item's DOI and title (100 per request) and match locally."""
    by_doi, by_title, start = [], [], 0
    while True:
        page = _get_json(f"{base}/items/top?format=json&limit=100&start={start}", h)
        for it in page:
            d = it.get("data", {})
            if doi and _norm_doi(d.get("DOI", "")) == doi:
                by_doi.append(it["key"])
            elif title and _norm_title(d.get("title", "")) == title:
                by_title.append(it["key"])
        if len(page) < 100:
            return by_doi + by_title
        start += 100


def _from_zotero(lit: dict, dest: Path) -> str | None:
    """The PI's own Zotero library (web API): a stored PDF attachment of the item
    whose DOI, or failing that exact title, matches. Needs ZOTERO_API_KEY,
    ZOTERO_LIBRARY_ID and ZOTERO_LIBRARY_TYPE (user or group)."""
    key, lib = os.environ.get("ZOTERO_API_KEY"), os.environ.get("ZOTERO_LIBRARY_ID")
    if not key or not lib:
        return None
    kind = "groups" if os.environ.get("ZOTERO_LIBRARY_TYPE", "user").lower().startswith("group") else "users"
    base = f"https://api.zotero.org/{kind}/{lib}"
    h = {"Zotero-API-Key": key, "Zotero-API-Version": "3"}
    doi, title = _norm_doi(lit.get("doi") or ""), _norm_title(lit.get("title") or "")
    try:
        for item in _zotero_matches(base, h, doi, title):
            for att in _get_json(f"{base}/items/{item}/children", h):
                a = att.get("data", {})
                if a.get("contentType") == "application/pdf" and a.get("linkMode") in ("imported_file", "imported_url"):
                    if _download(f"{base}/items/{a['key']}/file", dest, h):
                        return f"zotero:{item}"
    except (OSError, ValueError):
        return None
    return None


def _from_core(lit: dict, dest: Path) -> str | None:
    """core.ac.uk open-access full text, matched by DOI. Needs CORE_API_KEY."""
    key, doi = os.environ.get("CORE_API_KEY"), _norm_doi(lit.get("doi") or "")
    if not key or not doi:
        return None
    query = urllib.request.quote('doi:"%s"' % doi)
    try:
        res = _get_json(f"https://api.core.ac.uk/v3/search/works?q={query}&limit=3", {"Authorization": f"Bearer {key}"})
        for w in res.get("results") or []:
            if _norm_doi(w.get("doi") or "") == doi and w.get("downloadUrl") and _download(w["downloadUrl"], dest):
                return f"core:{w.get('id')}"
    except (OSError, ValueError):
        return None
    return None


def find_fulltext(lit: dict, workdir: Path) -> tuple[Path, str] | None:
    """Try the PI's Zotero library, arXiv, OpenAlex open access, then CORE.
    Returns (file, origin)."""
    origin = _from_zotero(lit, workdir / "paper.pdf")
    if origin:
        return workdir / "paper.pdf", origin
    arx = _arxiv_id(lit)
    if arx and _download(f"https://arxiv.org/pdf/{arx}", workdir / "paper.pdf"):
        return workdir / "paper.pdf", f"arxiv:{arx}"
    doi = (lit.get("doi") or "").strip()
    if doi:
        try:
            with urllib.request.urlopen(f"https://api.openalex.org/works/doi:{urllib.request.quote(doi)}", timeout=30) as r:
                work = json.load(r)
            for loc in [work.get("best_oa_location") or {}] + (work.get("locations") or []):
                url = (loc or {}).get("pdf_url")
                if url and _download(url, workdir / "paper.pdf"):
                    return workdir / "paper.pdf", f"openalex:{url}"
        except OSError:
            pass
    origin = _from_core(lit, workdir / "paper.pdf")
    if origin:
        return workdir / "paper.pdf", origin
    return None


def register_fulltext(client: RkaClient, lit_id: str, path: Path, origin: str) -> Standing:
    lit = client.get(f"/api/literature/{lit_id}")
    text = extract_text(path)
    if len(text.strip()) < max(MIN_FULLTEXT_CHARS, 3 * len(lit.get("abstract") or "")):
        raise ValueError(f"{path} yields {len(text.strip())} characters of text: not a full paper "
                         "(an abstract page, a paywall, or a scanned PDF without text)")
    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    src = client.post("/api/sources", {
        "source_kind": "file", "filename": path.name, "content_base64": base64.b64encode(data).decode(),
        "mime": "application/pdf" if path.suffix.lower() == ".pdf" else "text/plain",
        "title": f"Full text: {lit.get('title')}", "registered_by": "executor",
        "provenance": {"literature_id": lit_id, "kind": "fulltext", "origin": origin}})
    src = src.get("source", src)
    CACHE.mkdir(parents=True, exist_ok=True)
    (CACHE / f"{sha}.txt").write_text(text, encoding="utf-8")
    keep = [t for t in lit.get("tags") or []
            if not t.startswith(("fulltext-src:", "fulltext-sha256:", "fulltext-text-sha256:",
                                 "fulltext-abstract-sha256:", "fulltext:"))]
    client.put(f"/api/literature/{lit_id}", {"tags": keep + [f"fulltext-src:{src['id']}", f"fulltext-sha256:{sha}",
                                                            f"fulltext-text-sha256:{text_sha256(text)}",
                                                            f"fulltext-abstract-sha256:{text_sha256(lit.get('abstract') or '')}",
                                                            "fulltext:registered"]})
    return standing(client, lit_id)


def ask_confirmation(client: RkaClient, lit_id: str, mission_id: str, name: str) -> str:
    """Once per registered file: a non-blocking checkpoint asking the researcher whether the
    file an agent supplied is the paper. Returns its id."""
    lit = client.get(f"/api/literature/{lit_id}")
    sha, src = _tag(lit, "fulltext-sha256:"), "src_" + _tag(lit, "fulltext-src:").removeprefix("src_").upper()
    asked = confirmation_checkpoints(client, lit_id, sha)
    if asked:
        return asked[0]["id"]
    ids = ", ".join(x for x in [lit.get("doi") and f"DOI {lit['doi']}", lit.get("url")] if x) or "no identifier"
    return client.post("/api/checkpoints", {
        "mission_id": mission_id, "type": "clarification", "blocking": False,   # parks the paper, not the run
        # the hash sits right after the tag and is matched there; the agent-controlled text comes after it
        "description": f"{CONFIRM_TAG.format(lit=lit_id)} sha256={sha} Is this file the paper? {lit.get('title')} ({ids}): "
                       f"file {name}",
        "context": f"An agent supplied this file as the full text of the paper. Open it (RKA source {src}) and check "
                   "that it is this paper and not another one or an abstract page. Until you confirm, no decision "
                   "or claim may rest on the paper.",
        "options": [{"label": "Confirm", "description": "Resolve with a resolution starting 'confirm'."},
                    {"label": "Reject", "description": "Resolve with a resolution starting 'reject: <why>'."}],
        "recommendation": "Open the file, then confirm or reject.",
    })["id"]


def fetch(client: RkaClient, lit_id: str, file: Path | None = None,
          mission_id: str | None = None) -> tuple[Standing, str]:
    lit = client.get(f"/api/literature/{lit_id}")
    if file:
        if not mission_id:
            raise ValueError("a file you supply must be confirmed by the researcher as the paper: "
                             "pass --mission mis_... (the checkpoint belongs to a mission)")
        register_fulltext(client, lit_id, file, f"provided:{file.name}")
        cp = ask_confirmation(client, lit_id, mission_id, file.name)
        return standing(client, lit_id), f"registered {file}; the researcher is asked to confirm it ({cp})"
    with tempfile.TemporaryDirectory() as tmp:
        found = find_fulltext(lit, Path(tmp))
        if not found:
            return standing(client, lit_id), "no full text found (Zotero, arXiv, OpenAlex, CORE)"
        path, origin = found
        return register_fulltext(client, lit_id, path, origin), f"registered from {origin}"


def request(client: RkaClient, lit_id: str, mission_id: str, why: str) -> str:
    lit = client.get(f"/api/literature/{lit_id}")
    open_cp = [c for c in fulltext_checkpoints(client, lit_id) if c.get("status") != "resolved"]
    if open_cp:
        return open_cp[0]["id"]
    ids = ", ".join(x for x in [lit.get("doi") and f"DOI {lit['doi']}", lit.get("url")] if x) or "no identifier"
    return client.post("/api/checkpoints", {
        "mission_id": mission_id, "type": "clarification", "blocking": False,   # parks the paper, not the run
        "description": f"{CHECKPOINT_TAG.format(lit=lit_id)} Full text needed: {lit.get('title')} ({ids})",
        "context": f"Why it matters: {why}\nNo copy in the PI's Zotero library, arXiv, OpenAlex or CORE. "
                   "Until answered the paper is cited for existence only; no conclusion is drawn from the abstract.",
        "options": [{"label": "Provide the PDF", "description": "Put it in the project's fulltext/ folder; the agent runs "
                     f"`rka-aris lit fetch {lit_id} --file <pdf>`."},
                    {"label": "WAIVE", "description": "Resolve with a resolution starting 'WAIVE: <reason>' to allow use "
                     "without the full text. Only the researcher should do this."}],
        "recommendation": "Provide the PDF.",
    })["id"]
