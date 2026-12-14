"""Local map from ARIS keys to RKA ids.

One record per ARIS key. A record holds the content hash it was synced at, a
generation number that grows on every content change, and the RKA id of every
completed step. Before a create call the step is written down as `pending`
together with the exact request (path and payload); if the process dies before
the id is saved, the next run recovers that request instead of guessing.

Only one sync may hold the ledger at a time: `Ledger.open` takes an exclusive
lock on `<ledger>.lock` for the life of the sync. Saves go to a temp file in
the same directory and are renamed into place.
"""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


class Ledger:
    def __init__(self, path: Path, project_id: str):
        self.path = path
        self.data = {"project_id": project_id, "records": {}}
        if path.exists():
            loaded = json.loads(path.read_text())
            if loaded.get("project_id") != project_id:
                raise RuntimeError(
                    f"{path} belongs to project {loaded.get('project_id')}, not {project_id}")
            self.data = loaded

    @classmethod
    @contextmanager
    def open(cls, path: Path, project_id: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path.with_suffix(".lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield cls(path, project_id)

    def record(self, key: str) -> dict | None:
        return self.data["records"].get(key)

    def start(self, key: str, kind: str, content_hash: str) -> dict:
        """Return the record for key at content_hash. A new hash starts a new
        generation; the previous generation's ids move to `previous`, and a
        request it left pending moves to `unresolved` for the caller to settle
        before it creates anything new."""
        old = self.record(key)
        if old and old["hash"] == content_hash:
            return old
        rec = {"kind": kind, "hash": content_hash, "gen": (old or {}).get("gen", 0) + 1,
               "done": False, "rka": {}}
        if old:
            rec["previous"] = {**old.get("previous", {}), **old["rka"]}
            if old.get("pending"):
                rec["unresolved"] = old["pending"]
        self.data["records"][key] = rec
        self.save()
        return rec

    def save(self) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name, suffix=".tmp")
        with os.fdopen(fd, "w") as fh:
            json.dump(self.data, fh, indent=2, sort_keys=True)
        os.replace(tmp, self.path)
