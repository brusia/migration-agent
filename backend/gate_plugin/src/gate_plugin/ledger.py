"""GATE ledger: the source of truth for GATE statuses, kept by the plugin outside the project repository.

`agent-state/<project>.md` lives in the repository, where any approved command can rewrite it, so it only
renders the ledger; the agent's terminal and file tools never get a path into the ledger directory.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

GATES = tuple("ABCDEFGHIJKL")
STATUS_NOT_PASSED = "☐"


class GateLedger:
    def __init__(self, root: Path, repo_root: Path) -> None:
        repo_root = repo_root.resolve()
        self.dir = root.resolve() / hashlib.sha256(str(repo_root).encode()).hexdigest()[:16]
        self.repo_root = repo_root
        self._lock = threading.Lock()

    def _path(self, project: str) -> Path:
        return self.dir / f"{project}.json"

    def _read(self, project: str) -> dict[str, Any]:
        try:
            data = json.loads(self._path(project).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, project: str, data: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=f".{project}.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, self._path(project))

    def known(self, project: str) -> bool:
        return self._path(project).is_file()

    def projects(self) -> list[str]:
        return sorted(p.stem for p in self.dir.glob("*.json")) if self.dir.is_dir() else []

    def ensure(self, project: str) -> None:
        with self._lock:
            if not self.known(project):
                self._write(project, {"repo": str(self.repo_root), "project": project,
                                    "gates": dict.fromkeys(GATES, STATUS_NOT_PASSED)})

    def statuses(self, project: str) -> dict[str, str]:
        gates = self._read(project).get("gates") or {}
        return {g: str(gates.get(g, STATUS_NOT_PASSED)) for g in GATES}

    def set_status(self, project: str, gate: str, status: str) -> None:
        self._update(project, lambda data: data.setdefault("gates", {}).__setitem__(gate, status))

    def _update(self, project: str, change: Any) -> None:
        self.ensure(project)
        with self._lock:
            data = self._read(project)
            change(data)
            self._write(project, data)
