"""Token Budget (`post_api_request` + `pre_tool_call`): per-session and per-phase token limits.

Hermes has an iteration limit but no token limit. When the budget is spent, tool calls are blocked so the
turn ends; `phase_gate status` stays available so the agent can report where it stopped.
"""

from __future__ import annotations

import threading
from collections import defaultdict
from dataclasses import dataclass

EXEMPT_TOOLS = frozenset({"phase_gate"})


@dataclass(frozen=True)
class BudgetState:
    session_tokens: int
    phase_tokens: int
    exhausted: str  # "", "session", "phase"


class TokenBudget:
    def __init__(self, session_limit: int, phase_limit: int) -> None:
        self.session_limit = session_limit
        self.phase_limit = phase_limit
        self._lock = threading.Lock()
        self._session: dict[str, int] = defaultdict(int)
        self._phase: dict[tuple[str, str], int] = defaultdict(int)
        self._current_phase: dict[str, str] = {}

    def set_phase(self, session_id: str, phase: str) -> None:
        with self._lock:
            self._current_phase[session_id] = phase

    def phase_of(self, session_id: str) -> str:
        return self._current_phase.get(session_id, "unknown")

    def add(self, session_id: str, tokens: int) -> None:
        if tokens <= 0:
            return
        with self._lock:
            self._session[session_id] += tokens
            self._phase[(session_id, self._current_phase.get(session_id, "unknown"))] += tokens

    def state(self, session_id: str) -> BudgetState:
        with self._lock:
            session = self._session[session_id]
            phase = self._phase[(session_id, self._current_phase.get(session_id, "unknown"))]
        exhausted = ""
        if self.session_limit and session >= self.session_limit:
            exhausted = "session"
        elif self.phase_limit and phase >= self.phase_limit:
            exhausted = "phase"
        return BudgetState(session, phase, exhausted)

    def block_message(self, session_id: str, tool_name: str) -> str | None:
        if tool_name in EXEMPT_TOOLS:
            return None
        state = self.state(session_id)
        if not state.exhausted:
            return None
        limit = self.session_limit if state.exhausted == "session" else self.phase_limit
        used = state.session_tokens if state.exhausted == "session" else state.phase_tokens
        return (
            f"BLOCKED by gate_plugin Token Budget: {state.exhausted} limit {limit} tokens reached ({used} used). "
            "Stop calling tools, summarize progress for the engineer and ask how to continue."
        )
