"""State Writer: renders `agent-state/<project>.md` (from data/STATE_TEMPLATE.md) in the project repo.

GATE statuses (☐ / ⏳ / ✅) come from the plugin's `GateLedger`, kept outside the
repository; the file only shows them. After every tool call the tracker is re-rendered from the ledger, so an
edit of the file by the agent changes nothing about the GATEs. The phase journal stays the agent's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .ledger import GATES, STATUS_NOT_PASSED, GateLedger

TEMPLATE_FILE = Path(__file__).with_name("data") / "STATE_TEMPLATE.md"
# GATE -> phase number (phases 0 and 3 end with a CHECKPOINT, not a GATE).
GATE_PHASE = {"A": 1, "B": 2, "C": 4, "D": 5, "E": 6, "F": 7, "G": 8, "H": 9, "I": 10, "J": 11, "K": 12, "L": 13}

STATUS_PENDING = "⏳"
STATUS_CONFIRMED = "✅"
STATUS_GLYPHS = (STATUS_NOT_PASSED, STATUS_PENDING, STATUS_CONFIRMED)

PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_GATE_ROW_RE = re.compile(r"^(\|\s*(?P<gate>[A-L])\s*\|[^|]*\|[^|]*\|)\s*(?P<status>[^|]*?)\s*\|\s*$")
_TEMPLATE_NOTE_RE = re.compile(r"\n> \*\*This is a template.*?(?=\n## )", re.DOTALL)
_TRACKER_RE = re.compile(r"^## GATE tracker\n.*?(?=^## |\Z)", re.DOTALL | re.MULTILINE)


class StateError(ValueError):
    pass


__all__ = ["GATES", "GATE_PHASE", "STATUS_CONFIRMED", "STATUS_NOT_PASSED", "STATUS_PENDING", "GateRow",
           "StateError", "StateWriter", "initial_state", "parse_gate_statuses", "validate_project_name"]


def validate_project_name(project: str) -> str:
    if not isinstance(project, str) or not PROJECT_NAME_RE.match(project):
        raise StateError("project must match [A-Za-z0-9][A-Za-z0-9_.-]* (used in the branch agent-<project>)")
    return project


def template_text() -> str:
    return TEMPLATE_FILE.read_text(encoding="utf-8")


def initial_state(project: str, today: date) -> str:
    text = template_text()
    text = _TEMPLATE_NOTE_RE.sub("", text, count=1)
    text = text.replace("`<project>`", f"`{project}`", 2)
    text = text.replace("`<YYYY-MM-DD>`", today.isoformat(), 1)
    return text


def _template_tracker() -> str:
    match = _TRACKER_RE.search(initial_state("x", date.today()))
    if match is None:
        raise StateError("STATE_TEMPLATE.md has no '## GATE tracker' section")
    return match.group(0)


@dataclass(frozen=True)
class GateRow:
    gate: str
    status: str

    @property
    def confirmed(self) -> bool:
        return self.status.startswith(STATUS_CONFIRMED)


def parse_gate_statuses(text: str) -> dict[str, GateRow]:
    """Statuses from the first GATE tracker table (the template's filled example is never kept)."""
    rows: dict[str, GateRow] = {}
    for line in text.splitlines():
        match = _GATE_ROW_RE.match(line)
        if match and match.group("gate") not in rows:
            rows[match.group("gate")] = GateRow(match.group("gate"), match.group("status").strip())
    return rows


def render_tracker(text: str, statuses: dict[str, str]) -> str:
    """The template's tracker section with the ledger statuses, in place of whatever the file holds."""
    lines = []
    for line in _template_tracker().splitlines(keepends=True):
        match = _GATE_ROW_RE.match(line.rstrip("\n"))
        lines.append(f"{match.group(1)} {statuses[match.group('gate')]} |\n" if match else line)
    tracker = "".join(lines)
    if _TRACKER_RE.search(text):
        return _TRACKER_RE.sub(lambda _: tracker, text, count=1)
    head, sep, tail = text.partition("\n## Phase journal")
    return f"{head.rstrip()}\n\n{tracker}{sep.lstrip()}{tail}" if sep else f"{text.rstrip()}\n\n{tracker}"


class StateWriter:
    def __init__(self, repo_root: Path, ledger: GateLedger) -> None:
        self.repo_root = repo_root
        self.ledger = ledger

    def path(self, project: str) -> Path:
        return self.repo_root / "agent-state" / f"{validate_project_name(project)}.md"

    def ensure(self, project: str, today: date | None = None) -> Path:
        path = self.path(project)
        self.ledger.ensure(project)
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(initial_state(project, today or date.today()), encoding="utf-8")
        self.sync(project)
        return path

    def rendered(self, project: str, text: str) -> str:
        return render_tracker(text, self.ledger.statuses(project))

    def sync(self, project: str) -> bool:
        """Re-render the plugin-owned parts from the ledger; True if the file had drifted from it."""
        path = self.path(project)
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(self.rendered(project, initial_state(project, date.today())), encoding="utf-8")
            return True
        text = path.read_text(encoding="utf-8")
        expected = self.rendered(project, text)
        if expected == text:
            return False
        path.write_text(expected, encoding="utf-8")
        return True

    def sync_all(self) -> list[str]:
        """Projects whose state file drifted from the ledger (and was restored)."""
        return [project for project in self.ledger.projects() if PROJECT_NAME_RE.match(project) and self.sync(project)]

    def read(self, project: str) -> str:
        return self.ensure(project).read_text(encoding="utf-8")

    def statuses(self, project: str) -> dict[str, GateRow]:
        validate_project_name(project)
        return {g: GateRow(g, s) for g, s in self.ledger.statuses(project).items()}

    def next_gate(self, project: str) -> str | None:
        statuses = self.statuses(project)
        return next((g for g in GATES if not statuses[g].confirmed), None)

    def mark(self, project: str, gate: str, status: str) -> Path:
        validate_project_name(project)
        if gate not in GATES:
            raise StateError(f"unknown GATE {gate!r}")
        self.ledger.set_status(project, gate, status)
        return self.ensure(project)

    def mark_pending(self, project: str, gate: str) -> Path:
        return self.mark(project, gate, STATUS_PENDING)

    def mark_confirmed(self, project: str, gate: str, today: date | None = None) -> Path:
        return self.mark(project, gate, f"{STATUS_CONFIRMED} {(today or date.today()).isoformat()}")

    def mark_not_passed(self, project: str, gate: str) -> Path:
        return self.mark(project, gate, STATUS_NOT_PASSED)

    def in_progress(self, project: str) -> bool:
        return bool(PROJECT_NAME_RE.match(project)) and self.ledger.known(project)
