"""`phase_gate` tool: status, confirm_gate, record_diff.

How a GATE is passed (the model cannot skip it with text):
1. `pre_tool_call` validates the request (GATE order, branch) and returns
   `{"action": "approve", "rule_key": <unique ticket>}`: Hermes asks the engineer in its approval prompt.
2. `pre_approval_request` marks the GATE ⏳ (the engineer is being asked); `post_approval_response` records
   the answer for that ticket. A call Hermes blocks before asking anyone leaves the GATE ☐.
3. The handler runs only if Hermes let the call through AND the ticket holds a human consent answer
   (`once`/`session`/`always`). A call approved without a human (yolo, `approvals.mode: off`, unattended
   auto-approve) has no recorded answer and is refused, so a GATE is never passed without the engineer.
"""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from .state import GATE_PHASE, GATES, StateError, StateWriter, validate_project_name
from .tolerance import judge

TOOL_NAME = "phase_gate"
TICKET_PREFIX = "phase_gate:"
APPROVAL_PATTERN_PREFIX = "plugin_rule:" + TICKET_PREFIX
CONSENT_CHOICES = frozenset({"once", "session", "always"})
VERDICTS_HEADER = "## Tolerance verdicts (gate_plugin)"

SCHEMA: dict[str, Any] = {
    "name": TOOL_NAME,
    "description": (
        "Phase protocol GATE tool. action=status: where the work stands (call before every phase). "
        "action=confirm_gate: request the engineer's blocking sign-off for the next GATE (A..L); the call waits "
        "for the engineer and is the ONLY way to mark a GATE ✅. action=record_diff: pass the comparison "
        "subagent's strict JSON {ok, summary, diffs} to the Tolerance Judge and get the verdict computed in code."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["status", "confirm_gate", "record_diff"]},
            "project": {"type": "string", "description": "Project name (branch agent-<project>)"},
            "gate": {"type": "string", "enum": list(GATES), "description": "confirm_gate: the GATE letter"},
            "summary": {"type": "string", "description": "confirm_gate: the phase result the engineer approves"},
            "report": {"type": "string", "description": "record_diff: the subagent JSON {ok, summary, diffs}"},
        },
        "required": ["action", "project"],
    },
}


@dataclass
class Ticket:
    rule_key: str
    project: str
    gate: str
    choice: str | None = None


@dataclass
class GateEvents:
    """Telemetry callbacks; no-ops by default so the service is testable on its own."""

    decision: Callable[[str, str], None] = lambda phase, decision: None
    verdict: Callable[[str, str], None] = lambda pair, verdict: None
    guard: Callable[[str, str, str], None] = lambda component, event_type, action: None


@dataclass
class GateService:
    state: Callable[[], StateWriter]
    branch: Callable[[], str]
    tolerances: Mapping[str, float]
    events: GateEvents = field(default_factory=GateEvents)
    today: Callable[[], date] = date.today
    _tickets: dict[tuple[str, str, str], Ticket] = field(default_factory=dict)
    _by_rule: dict[str, Ticket] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # --- step 1: pre_tool_call ---------------------------------------------------------------------

    def pre_tool_call(self, session_id: str, args: Mapping[str, Any]) -> dict[str, str] | None:
        if args.get("action") != "confirm_gate":
            return None
        try:
            project = validate_project_name(str(args.get("project", "")))
            gate = str(args.get("gate", "")).upper()
            expected = self.state().next_gate(project)
        except StateError as exc:
            return _block(str(exc))
        if gate not in GATES:
            return _block(f"gate must be one of {''.join(GATES)}")
        if gate != expected:
            return _block(f"GATE {gate} cannot be confirmed now: the next GATE for {project} is {expected}. "
                          "GATEs are passed in order.")
        branch = self.branch()
        if branch != f"agent-{project}":
            return _block(f"work must be on branch agent-{project} (current: {branch or 'not a git repo'}). "
                          "Create it before confirming a GATE.")
        ticket = Ticket(self._rule_key(), project, gate)
        prompt = (f"🚦 Quality gate of phase {GATE_PHASE[gate]} (GATE {gate}) for {project}: "
                  f"{str(args.get('summary') or '').strip()[:600]} — approve to mark GATE {gate} ✅")
        with self._lock:
            self._tickets[(session_id, project, gate)] = ticket
            self._by_rule[ticket.rule_key] = ticket
        return {"action": "approve", "message": prompt, "rule_key": ticket.rule_key}

    @staticmethod
    def _rule_key() -> str:
        # Unique per request: an "always" answer must never pre-approve a later GATE.
        return TICKET_PREFIX + secrets.token_hex(8)

    # --- step 2: pre_approval_request / post_approval_response -------------------------------------

    def _ticket_for(self, pattern_key: str) -> Ticket | None:
        if not pattern_key.startswith(APPROVAL_PATTERN_PREFIX):
            return None
        with self._lock:
            return self._by_rule.get(pattern_key.removeprefix("plugin_rule:"))

    def approval_requested(self, pattern_key: str) -> None:
        ticket = self._ticket_for(pattern_key)
        if ticket is not None:
            self.state().mark_pending(ticket.project, ticket.gate)

    def approval_response(self, pattern_key: str, choice: str) -> None:
        ticket = self._ticket_for(pattern_key)
        if ticket is None:
            return
        with self._lock:
            ticket.choice = choice
        if choice not in CONSENT_CHOICES:
            self._reject(ticket, "rejected" if choice == "deny" else str(choice or "no_answer"))

    def tool_blocked(self, session_id: str, args: Mapping[str, Any]) -> None:
        """Hermes refused the call (no engineer present, policy, budget): drop the open ticket."""
        if args.get("action") != "confirm_gate":
            return
        key = (session_id, str(args.get("project", "")), str(args.get("gate", "")).upper())
        with self._lock:
            ticket = self._tickets.get(key)
        if ticket is None:
            return
        if ticket.choice is None:
            self._reject(ticket, "no_engineer")
        else:
            self._forget(ticket)

    def _reject(self, ticket: Ticket, decision: str) -> None:
        with suppress(StateError):
            self.state().mark_not_passed(ticket.project, ticket.gate)
        self.events.decision(_phase(ticket.gate), decision)
        self._forget(ticket)

    def _forget(self, ticket: Ticket) -> None:
        with self._lock:
            self._by_rule.pop(ticket.rule_key, None)
            for key, value in list(self._tickets.items()):
                if value is ticket:
                    del self._tickets[key]

    # --- step 3: tool handler ----------------------------------------------------------------------

    def handle(self, args: Mapping[str, Any], session_id: str = "") -> dict[str, Any]:
        action = args.get("action")
        try:
            project = validate_project_name(str(args.get("project", "")))
            if action == "status":
                return self.status(project)
            if action == "record_diff":
                return self.record_diff(project, args.get("report"))
            if action == "confirm_gate":
                return self._finish_gate(session_id, project, str(args.get("gate", "")).upper())
        except StateError as exc:
            return {"error": str(exc)}
        return {"error": f"unknown action {action!r}"}

    def _finish_gate(self, session_id: str, project: str, gate: str) -> dict[str, Any]:
        with self._lock:
            ticket = self._tickets.get((session_id, project, gate))
        if ticket is None or ticket.choice not in CONSENT_CHOICES:
            if ticket is not None:
                self._reject(ticket, "bypass_blocked")
            self.events.guard("gate", "no_human_confirmation", "block")
            return {"error": "Not confirmed by the engineer: a GATE passes only through the engineer's explicit "
                             "answer in the approval prompt (auto-approve, yolo and approvals.mode=off do not count). "
                             "Stay in the current phase and ask the engineer."}
        self._forget(ticket)
        writer = self.state()
        writer.mark_confirmed(project, ticket.gate, self.today())
        self.events.decision(_phase(ticket.gate), "confirmed")
        next_gate = writer.next_gate(project)
        return {
            "ok": True,
            "gate": ticket.gate,
            "status": "✅",
            "state_file": str(writer.path(project)),
            "next_gate": next_gate,
            "next_step": (f"Commit this GATE: git add agent-state/ && git commit -m "
                          f"\"agent({project}): GATE {ticket.gate} — <what was accepted>\""),
        }

    def status(self, project: str) -> dict[str, Any]:
        writer = self.state()
        writer.ensure(project)
        statuses = writer.statuses(project)
        return {
            "project": project,
            "state_file": str(writer.path(project)),
            "branch": self.branch(),
            "gates": {g: statuses[g].status for g in GATES if g in statuses},
            "next_gate": writer.next_gate(project),
        }

    def record_diff(self, project: str, report: Any) -> dict[str, Any]:
        verdict = judge(report if isinstance(report, str | dict) else json.dumps(report), self.tolerances)
        if verdict.diffs:
            for diff in verdict.diffs:
                self.events.verdict(diff.pair, "within" if diff.within else "out_of_tolerance")
        else:
            self.events.verdict("unknown", verdict.verdict)
        self._append_verdict(project, verdict.to_dict())
        result = verdict.to_dict()
        if verdict.claim_mismatch:
            result["warning"] = "The subagent's `ok` disagrees with the measured values; the verdict above wins."
        if not verdict.ok:
            result["next_step"] = ("Out of tolerance or invalid report: do not pass the GATE. Show the engineer "
                                   "the diffs and agree what to change.")
        return result

    def _append_verdict(self, project: str, verdict: dict[str, Any]) -> None:
        path: Path = self.state().ensure(project)
        text = path.read_text(encoding="utf-8")
        if VERDICTS_HEADER not in text:
            text = text.rstrip() + f"\n\n{VERDICTS_HEADER}\n\n| Date | Verdict | Pairs |\n| --- | --- | --- |\n"
        pairs = ", ".join(f"{d['pair']} {d['metric']}={d['value']:.3g} (≤{d['threshold']:g})"
                          for d in verdict["diffs"]) or "; ".join(verdict["errors"])[:200]
        text = text.rstrip() + f"\n| {self.today().isoformat()} | {verdict['verdict']} | {pairs} |\n"
        path.write_text(text, encoding="utf-8")


def _block(message: str) -> dict[str, str]:
    return {"action": "block", "message": f"phase_gate: {message}"}


def _phase(gate: str) -> str:
    return f"{GATE_PHASE[gate]:02d}" if gate in GATE_PHASE else "unknown"
