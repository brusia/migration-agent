import json
from datetime import date

import pytest

from gate_plugin.gate_tool import GateEvents, GateService
from gate_plugin.settings import DEFAULT_TOLERANCES


@pytest.fixture
def events():
    calls = {"decision": [], "verdict": [], "guard": []}
    return calls, GateEvents(
        decision=lambda *a: calls["decision"].append(a),
        verdict=lambda *a: calls["verdict"].append(a),
        guard=lambda *a: calls["guard"].append(a),
    )


@pytest.fixture
def service(repo, events, state):
    return GateService(state=lambda: state, branch=lambda: "agent-det", tolerances=DEFAULT_TOLERANCES,
                       events=events[1], today=lambda: date(2026, 9, 3))


def confirm(service, gate, choice, session="s1"):
    """The three steps Hermes performs for one phase_gate call."""
    args = {"action": "confirm_gate", "project": "det", "gate": gate, "summary": "env is up"}
    directive = service.pre_tool_call(session, args)
    if directive["action"] == "block":
        return directive, None
    if choice is not None:
        service.approval_requested("plugin_rule:" + directive["rule_key"])
        service.approval_response("plugin_rule:" + directive["rule_key"], choice)
    return directive, service.handle(args, session)


def test_gate_confirmed_only_with_human_answer(service, repo, events, state):
    directive, result = confirm(service, "A", "once")
    assert directive["action"] == "approve" and directive["rule_key"].startswith("phase_gate:")
    assert result["ok"] and result["gate"] == "A"
    assert state.statuses("det")["A"].status == "✅ 2026-09-03"
    assert events[0]["decision"] == [("01", "confirmed")]


def test_auto_approve_without_human_is_refused(service, repo, events, state):
    # Hermes let the call through (yolo / approvals.mode=off) but no human answer was recorded.
    _, result = confirm(service, "A", None)
    assert "error" in result
    assert state.statuses("det")["A"].status == "☐"
    assert events[0]["decision"] == [("01", "bypass_blocked")]
    assert events[0]["guard"] == [("gate", "no_human_confirmation", "block")]


@pytest.mark.parametrize("choice", ["deny", "timeout", "cancelled"])
def test_rejection_leaves_gate_open(service, repo, events, choice, state):
    _, result = confirm(service, "A", choice)
    assert "error" in result
    assert state.statuses("det")["A"].status == "☐"
    assert events[0]["decision"][0][0] == "01"


def test_pending_while_engineer_is_asked(service, repo, state):
    args = {"action": "confirm_gate", "project": "det", "gate": "A"}
    directive = service.pre_tool_call("s1", args)
    assert state.statuses("det")["A"].status == "☐"
    service.approval_requested("plugin_rule:" + directive["rule_key"])
    assert state.statuses("det")["A"].status == "⏳"


def test_blocked_before_asking_records_no_engineer(service, repo, events, state):
    args = {"action": "confirm_gate", "project": "det", "gate": "A"}
    service.pre_tool_call("s1", args)
    service.tool_blocked("s1", args)
    assert state.statuses("det")["A"].status == "☐"
    assert events[0]["decision"] == [("01", "no_engineer")]


def test_gates_in_order(service):
    directive, _ = confirm(service, "B", "once")
    assert directive["action"] == "block" and "next GATE for det is A" in directive["message"]


def test_requires_migration_branch(repo, state):
    service = GateService(state=lambda: state, branch=lambda: "main", tolerances=DEFAULT_TOLERANCES)
    directive, _ = confirm(service, "A", "once")
    assert directive["action"] == "block" and "agent-det" in directive["message"]


def test_always_answer_does_not_preapprove_next_gate(service):
    first, _ = confirm(service, "A", "always")
    second = service.pre_tool_call("s1", {"action": "confirm_gate", "project": "det", "gate": "B"})
    assert second["rule_key"] != first["rule_key"]


def test_record_diff_uses_tolerance_judge(service, repo, events, state):
    report = {"ok": True, "summary": "", "diffs": [{"pair": "candidate-target", "metric": "max_abs", "value": 0.3}]}
    result = service.handle({"action": "record_diff", "project": "det", "report": json.dumps(report)})
    assert result["verdict"] == "out_of_tolerance" and result["claim_mismatch"]
    assert events[0]["verdict"] == [("candidate-target", "out_of_tolerance")]
    assert "out_of_tolerance" in state.path("det").read_text()
    invalid = service.handle({"action": "record_diff", "project": "det", "report": "{oops"})
    assert invalid["verdict"] == "invalid"


def test_status(service):
    status = service.handle({"action": "status", "project": "det"})
    assert status["next_gate"] == "A" and status["branch"] == "agent-det" and status["gates"]["L"] == "☐"


def test_state_file_shows_the_ledger(service, state):
    confirm(service, "A", "once")
    text = state.path("det").read_text()
    assert "| A | Phase 1 result accepted | `phase-01` | ✅ 2026-09-03 |" in text
