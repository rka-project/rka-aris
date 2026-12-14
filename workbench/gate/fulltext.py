"""Obtaining and reading a full text, done by the gate itself.

`find` looks for an open copy of a paper (the PI's Zotero library, arXiv, OpenAlex,
CORE) by the identifiers RKA holds for it. `extract` turns file bytes into text with
the same tools the bridge used (pdftotext -layout, then pypdf), in a child process
with a time and memory limit, because the file may come from an agent.
"""
from __future__ import annotations

import json
import os
import re
import resource
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

MAX_FILE = 48 << 20
EXTRACT_TIMEOUT = 300
EXTRACT_MEMORY = 1 << 30
USER_AGENT = "rka-gate/1 (research literature fetch)"   # CORE's Cloudflare rejects Python's default (error 1010)
_SECRET_HEADERS = {"zotero-api-key", "authorization"}


# -- extraction ---------------------------------------------------------------------------
def _limits() -> None:
    for limit, value in ((resource.RLIMIT_AS, EXTRACT_MEMORY), (resource.RLIMIT_CPU, EXTRACT_TIMEOUT)):
        try:
            resource.setrlimit(limit, (value, value))
        except (ValueError, OSError):    # not every kernel supports both (macOS: RLIMIT_AS)
            pass


def _extract_here(path: str) -> str:
    """Runs in the child process."""
    out = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True, timeout=EXTRACT_TIMEOUT)
    if out.returncode == 0 and out.stdout.strip():
        return out.stdout
    from pypdf import PdfReader  # fallback
    return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)


def extract(data: bytes) -> str:
    """Text of a PDF (by its magic bytes) or of a UTF-8 text file."""
    if not data.startswith(b"%PDF-"):
        return data.decode("utf-8", errors="replace")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "paper.pdf"
        path.write_bytes(data)
        p = subprocess.run([sys.executable, "-I", __file__, "extract", str(path)], capture_output=True,
                           timeout=EXTRACT_TIMEOUT + 30, preexec_fn=_limits)
        if p.returncode != 0:
            raise ValueError("the PDF could not be read as text")
        return p.stdout.decode("utf-8", errors="replace")


# -- obtaining ---------------------------------------------------------------------------------
class _NoCredentialRedirect(urllib.request.HTTPRedirectHandler):
    """urllib copies request headers onto a redirect. Zotero answers a file request with a
    redirect to S3, which carried the Zotero key along. Drop credentials whenever a
    redirect leaves the original host."""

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


def _download(url: str, headers: dict | None = None) -> bytes | None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with _open(req, timeout=60) as r:
            if "pdf" not in (r.headers.get("Content-Type") or "") and not url.endswith(".pdf") \
                    and "arxiv.org/pdf" not in url:
                return None
            data = r.read(MAX_FILE + 1)
    except OSError:
        return None
    return data if 10_000 < len(data) <= MAX_FILE else None


def _get_json(url: str, headers: dict | None = None):
    with _open(urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})}), timeout=30) as r:
        return json.load(r)


def arxiv_id(lit: dict) -> str | None:
    for s in (lit.get("url") or "", lit.get("doi") or ""):
        m = re.search(r"arxiv\.org/(?:abs|pdf)/([\w.\-/]+?)(?:v\d+)?(?:\.pdf)?$", s, re.I) or \
            re.search(r"10\.48550/arxiv\.([\w.\-]+)", s, re.I)
        if m:
            return m.group(1)
    return None


def norm_doi(doi: str) -> str:
    return re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", (doi or "").strip(), flags=re.I).lower()


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def _zotero(lit: dict) -> tuple[bytes, str] | None:
    """The PI's own Zotero library (web API): a stored PDF attachment of the item whose
    DOI, or failing that exact title, matches. Needs ZOTERO_API_KEY and ZOTERO_LIBRARY_ID."""
    key, lib = os.environ.get("ZOTERO_API_KEY"), os.environ.get("ZOTERO_LIBRARY_ID")
    if not key or not lib:
        return None
    kind = "groups" if os.environ.get("ZOTERO_LIBRARY_TYPE", "user").lower().startswith("group") else "users"
    base = f"https://api.zotero.org/{kind}/{lib}"
    h = {"Zotero-API-Key": key, "Zotero-API-Version": "3"}
    doi, title = norm_doi(lit.get("doi") or ""), _norm_title(lit.get("title") or "")
    try:
        by_doi, by_title, start = [], [], 0
        while True:
            page = _get_json(f"{base}/items/top?format=json&limit=100&start={start}", h)
            for it in page:
                d = it.get("data", {})
                if doi and norm_doi(d.get("DOI", "")) == doi:
                    by_doi.append(it["key"])
                elif title and _norm_title(d.get("title", "")) == title:
                    by_title.append(it["key"])
            if len(page) < 100:
                break
            start += 100
        for item in by_doi + by_title:
            for att in _get_json(f"{base}/items/{item}/children", h):
                a = att.get("data", {})
                if a.get("contentType") == "application/pdf" and a.get("linkMode") in ("imported_file", "imported_url"):
                    data = _download(f"{base}/items/{a['key']}/file", h)
                    if data:
                        return data, f"zotero:{item}"
    except (OSError, ValueError):
        return None
    return None


def _core(lit: dict) -> tuple[bytes, str] | None:
    """core.ac.uk open-access full text, matched by DOI. Needs CORE_API_KEY."""
    key, doi = os.environ.get("CORE_API_KEY"), norm_doi(lit.get("doi") or "")
    if not key or not doi:
        return None
    try:
        res = _get_json(f"https://api.core.ac.uk/v3/search/works?q={urllib.parse.quote(f'doi:{chr(34)}{doi}{chr(34)}')}"
                        "&limit=3", {"Authorization": f"Bearer {key}"})
        for w in res.get("results") or []:
            if norm_doi(w.get("doi") or "") == doi and w.get("downloadUrl"):
                data = _download(w["downloadUrl"])
                if data:
                    return data, f"core:{w.get('id')}"
    except (OSError, ValueError):
        return None
    return None


def find(lit: dict) -> tuple[bytes, str] | None:
    """(file bytes, origin) from the PI's Zotero library, arXiv, OpenAlex open access or CORE."""
    got = _zotero(lit)
    if got:
        return got
    arx = arxiv_id(lit)
    if arx:
        data = _download(f"https://arxiv.org/pdf/{arx}")
        if data:
            return data, f"arxiv:{arx}"
    doi = (lit.get("doi") or "").strip()
    if doi:
        try:
            work = _get_json(f"https://api.openalex.org/works/doi:{urllib.parse.quote(doi)}")
            for loc in [work.get("best_oa_location") or {}] + (work.get("locations") or []):
                url = (loc or {}).get("pdf_url")
                data = _download(url) if url else None
                if data:
                    return data, f"openalex:{url}"
        except (OSError, ValueError):
            pass
    return _core(lit)


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "extract":
    sys.stdout.write(_extract_here(sys.argv[2]))
