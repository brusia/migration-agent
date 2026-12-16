from datetime import date

import pytest

from gate_plugin.ledger import GateLedger
from gate_plugin.state import (
    GATES,
    STATUS_NOT_PASSED,
    StateError,
    StateWriter,
    initial_state,
    parse_gate_statuses,
)

ROW_A = "| A | Phase 1 result accepted | `phase-01` |"


def test_initial_state_from_template():
    text = initial_state("demo", date(2026, 9, 1))
    assert text.startswith("# `demo` — agent state")
    assert "- **Project:** `demo`" in text and "2026-09-01" in text
    assert "This is a template" not in text
    statuses = parse_gate_statuses(text)
    assert list(statuses) == list(GATES)
    assert all(row.status == STATUS_NOT_PASSED for row in statuses.values())


def test_writer_lifecycle(repo, state):
    path = state.ensure("det")
    assert path == repo / "agent-state" / "det.md"
    assert state.next_gate("det") == "A"
    state.mark_pending("det", "A")
    assert state.statuses("det")["A"].status == "⏳"
    state.mark_confirmed("det", "A", date(2026, 9, 2))
    assert state.statuses("det")["A"].status == "✅ 2026-09-02"
    assert f"{ROW_A} ✅ 2026-09-02 |" in path.read_text()
    assert state.next_gate("det") == "B"
    assert state.statuses("det")["B"].status == STATUS_NOT_PASSED


def test_one_ledger_per_project(state):
    state.mark_confirmed("a", "A")
    assert state.next_gate("b") == "A"


def test_ledger_is_the_truth_not_the_file(state):
    path = state.ensure("det")
    forged = path.read_text().replace(f"{ROW_A} ☐ |", f"{ROW_A} ✅ 2026-01-01 |")
    path.write_text(forged + "\n### Phase 1 — env\n\n- **Did:** venv\n")
    assert state.next_gate("det") == "A"
    assert state.sync_all() == ["det"]
    restored = path.read_text()
    assert f"{ROW_A} ☐ |" in restored and f"{ROW_A} ✅" not in restored
    assert "- **Did:** venv" in restored  # the agent's journal is kept
    assert state.sync_all() == []


def test_deleted_tracker_and_file_are_restored(state):
    path = state.ensure("det")
    state.mark_confirmed("det", "A", date(2026, 9, 2))
    path.write_text("# det\n\n## Phase journal\n\nnotes\n")
    state.sync("det")
    text = path.read_text()
    assert f"{ROW_A} ✅ 2026-09-02 |" in text and "notes" in text
    path.unlink()
    state.sync("det")
    assert f"{ROW_A} ✅ 2026-09-02 |" in path.read_text()


def test_ledger_is_per_repository(tmp_path, repo):
    root = tmp_path / "ledger"
    StateWriter(repo, GateLedger(root, repo)).mark_confirmed("det", "A")
    other = tmp_path / "other"
    other.mkdir()
    assert StateWriter(other, GateLedger(root, other)).next_gate("det") == "A"


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "-x", "a b", "x" * 80])
def test_model_name_validated(state, bad):
    with pytest.raises(StateError):
        state.path(bad)
