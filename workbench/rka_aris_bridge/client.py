"""Thin client for the RKA REST v1 contract. Standard library only."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

REQUIRED_CONTRACT = "rka-core/v1"


class RkaError(RuntimeError):
    def __init__(self, status: int, method: str, path: str, body: str):
        super().__init__(f"{method} {path} -> HTTP {status}: {body[:500]}")
        self.status = status
        self.body = body

    def json(self) -> dict:
        try:
            return json.loads(self.body)
        except ValueError:
            return {}


class RkaClient:
    def __init__(self, base_url: str, project_id: str, timeout: float = 30.0, headers: dict | None = None):
        self.base = base_url.rstrip("/")
        self.project_id = project_id
        self.timeout = timeout
        self.headers = headers or {}

    def _call(self, method: str, path: str, body: Any = None, params: dict | None = None) -> Any:
        url = f"{self.base}{path}"
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("X-RKA-Project", self.project_id)
        for k, v in self.headers.items():
            req.add_header(k, v)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raise RkaError(exc.code, method, path, exc.read().decode(errors="replace")) from None
        except urllib.error.URLError as exc:
            raise RkaError(0, method, path, f"cannot reach RKA at {self.base}: {exc.reason}") from None
        return json.loads(raw) if raw else None

    def get(self, path: str, **params: Any) -> Any:
        return self._call("GET", path, params=params)

    def post(self, path: str, body: dict) -> Any:
        """Create. Unset (None) fields are omitted so the server applies its defaults."""
        return self._call("POST", path, {k: v for k, v in body.items() if v is not None})

    def put(self, path: str, body: dict) -> Any:
        return self._call("PUT", path, body)

    def check_contract(self) -> str:
        caps = self._call("GET", "/api/capabilities")
        supported = caps.get("core", {}).get("supported_contracts", [])
        if REQUIRED_CONTRACT not in supported:
            raise RuntimeError(f"RKA at {self.base} does not support {REQUIRED_CONTRACT}: {supported}")
        self.get(f"/api/projects/{self.project_id}/entity-counts")  # 404 if the project is unknown
        return caps["core"]["version"]


def items(listing: Any) -> list[dict]:
    """List endpoints return either a bare list or a page object."""
    if isinstance(listing, list):
        return listing
    for key in ("items", "results", "data"):
        if isinstance(listing, dict) and isinstance(listing.get(key), list):
            return listing[key]
    return []
