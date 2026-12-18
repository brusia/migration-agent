from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

# Importing Hermes creates HERMES_HOME (default ~/.hermes); keep the developer's home untouched.
os.environ.setdefault("HERMES_HOME", tempfile.mkdtemp(prefix="gate-plugin-hermes-home-"))

import pytest

from gate_plugin.ledger import GateLedger
from gate_plugin.settings import Settings
from gate_plugin.state import StateWriter


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "project-repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "t")
    (root / "README.md").write_text("model\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "init")
    return root


@pytest.fixture
def ledger_dir(tmp_path: Path) -> Path:
    return tmp_path / "plugin-data" / "gate-ledger"


@pytest.fixture
def state(repo: Path, ledger_dir: Path) -> StateWriter:
    return StateWriter(repo, GateLedger(ledger_dir, repo))


@pytest.fixture
def settings(repo: Path, ledger_dir: Path) -> Settings:
    return Settings.from_mapping({
        "repo_root": str(repo),
        "ledger_dir": str(ledger_dir),
        "network": {"allowed_hosts": ["pypi.internal", "localhost"]},
        "context_guard": {"internal_host_suffixes": [".corp"]},
    })
