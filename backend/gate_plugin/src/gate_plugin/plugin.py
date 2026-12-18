"""Wiring of gate_plugin components to Hermes hooks.

Fail-closed rule: a `pre_tool_call` callback that raises is turned into a block by Hermes; ours also catches
its own errors and blocks explicitly, so a bug never lets a tool call through unchecked.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .api_check import ApiChecker, escalation_message, load_contracts, nudge_message
from .budget import TokenBudget
from .context_guard import ContextGuard
from .gate_tool import SCHEMA, TOOL_NAME, GateEvents, GateService
from .ledger import GateLedger
from .policy import CommandPolicy, Decision, current_branch
from .sandbox import auto_approval_active, sandbox_problem
from .settings import Settings
from .state import StateWriter
from .telemetry import Telemetry

logger = logging.getLogger(__name__)
PLUGIN_ID = "gate_plugin"
TOOLSET = "phase_gate"
SKILL_PREFIX = "phase-"
# Hermes requires a literal prefix per pattern (substring pre-screen).
HERMES_REDACTION_PATTERNS = [rf"gl{kind}-[A-Za-z0-9_\-]{{20,}}" for kind in
                             ("pat", "dt", "rt", "cbt", "ptt", "ft", "imt", "agent", "oas")]


class GatePlugin:
    def __init__(self, settings: Settings, *, session_cwd: Callable[[], str] | None = None,
                 telemetry: Telemetry | None = None, ledger_root: Path | None = None,
                 sandbox_check: Callable[[], str | None] | None = None,
                 auto_approval: Callable[[], str | None] = auto_approval_active) -> None:
        self.settings = settings
        self._session_cwd = session_cwd or (lambda: "")
        self.telemetry = telemetry or Telemetry(settings)
        root = settings.ledger_dir or ledger_root
        if root is None:
            raise ValueError("gate_plugin needs a GATE ledger directory outside the model repository")
        self._ledger_root = root
        self._auto_approval = auto_approval
        self.policy = CommandPolicy(settings, self.repo_root, state=self.state,
                                    sandbox_problem=sandbox_check or (lambda: sandbox_problem(settings)))
        self.guard = ContextGuard(settings)
        self.api = ApiChecker(load_contracts(settings.api_contracts_file))
        self.budget = TokenBudget(settings.session_token_limit, settings.phase_token_limit)
        self.gate = GateService(
            state=self.state,
            branch=lambda: current_branch(self.repo_root()),
            tolerances=settings.tolerances,
            events=GateEvents(
                decision=self._on_gate_decision,
                verdict=self.telemetry.tolerance_verdict,
                guard=self.telemetry.guard_event,
            ),
        )

    def repo_root(self) -> Path:
        if self.settings.repo_root:
            return self.settings.repo_root.resolve()
        return Path(self._session_cwd() or os.getcwd()).resolve()

    def state(self) -> StateWriter:
        repo = self.repo_root()
        try:
            self._ledger_root.resolve().relative_to(repo)
        except ValueError:
            return StateWriter(repo, GateLedger(self._ledger_root, repo))
        raise ValueError(f"GATE ledger {self._ledger_root} must be outside the model repository {repo}")

    def _on_gate_decision(self, phase: str, decision: str) -> None:
        self.telemetry.gate_decision(phase, decision)
        with self.telemetry.span("gate.confirm", **{"gate.phase": phase, "gate.decision": decision}):
            pass

    # --- hooks -------------------------------------------------------------------------------------

    # Hermes passes hook payloads as keyword arguments; callbacks are keyword-only.
    def on_pre_tool_call(self, *, tool_name: str = "", args: Any = None, session_id: str = "", task_id: str = "",
                         turn_id: str = "", tool_call_id: str = "", **_: Any) -> dict[str, str] | None:
        args = args if isinstance(args, Mapping) else {}
        session = session_id or task_id
        try:
            if message := self.budget.block_message(session, tool_name):
                self.telemetry.guard_event("budget", "limit_exceeded", "block", turn_id=turn_id)
                return {"action": "block", "message": message}
            decision = self.policy.check(tool_name, args)
            if not decision.allowed:
                self.telemetry.guard_event("policy", decision.rule, "block", turn_id=turn_id)
                return {"action": "block", "message": decision.message()}
            if decision.approval_key:
                return self._ask_engineer(decision, turn_id)
            if tool_name == TOOL_NAME:
                return self.gate.pre_tool_call(session, args)
        except Exception as exc:  # fail closed: an unchecked call is worse than a refused one
            logger.exception("gate_plugin pre_tool_call failed")
            self.telemetry.guard_event("policy", "hook_error", "block", turn_id=turn_id)
            return {"action": "block", "message": f"BLOCKED by gate_plugin: policy check failed ({type(exc).__name__})"}
        return None

    def _ask_engineer(self, decision: Decision, turn_id: str) -> dict[str, str]:
        if why := self._auto_approval():
            # Hermes would approve without asking anyone: the engineer's decision cannot be obtained.
            self.telemetry.guard_event("policy", decision.rule, "block", turn_id=turn_id)
            return {"action": "block", "message": f"{decision.message()}. Engineer approval is required, but "
                                                  f"{why} approves without asking; run the agent in the sandbox."}
        self.telemetry.guard_event("policy", decision.rule, "ask", turn_id=turn_id)
        return {"action": "approve", "rule_key": decision.approval_key,
                "message": f"gate_plugin: {decision.reason}. Approve this command?"}

    def on_transform_terminal_output(self, *, output: str = "", turn_id: str = "", **_: Any) -> str | None:
        if not isinstance(output, str):
            return None
        result = self.guard.process_terminal(output)
        self._record_guard(result.secrets, result.injections, turn_id, "")
        return result.text if result.secrets else None

    def on_transform_tool_result(self, *, tool_name: str = "", result: Any = None, turn_id: str = "",
                                 tool_call_id: str = "", **_: Any) -> str | None:
        if not isinstance(result, str) or tool_name == TOOL_NAME:
            return None
        guarded = self.guard.process_tool_result(tool_name, result)
        self._record_guard(guarded.secrets, guarded.injections, turn_id, tool_call_id)
        return guarded.text if guarded.changed else None

    def _record_guard(self, secrets: list[str], injections: int, turn_id: str, tool_call_id: str) -> None:
        for name in sorted(set(secrets)):
            self.telemetry.guard_event("context_guard", f"secret_{name}", "redact", turn_id=turn_id,
                                       tool_call_id=tool_call_id, count=secrets.count(name))
        if injections:
            self.telemetry.guard_event("context_guard", "prompt_injection", "wrap", turn_id=turn_id,
                                       tool_call_id=tool_call_id, count=injections)

    def on_pre_verify(self, *, attempt: int = 0, changed_paths: Any = None, **_: Any) -> dict[str, str] | None:
        violations = self.api.check_files(list(changed_paths or []), self.repo_root())
        if not violations:
            return None
        self.telemetry.guard_event("api_check", "unknown_api", "retry" if attempt < self.settings.api_check_max_attempts
                                   else "escalate", count=len(violations))
        if attempt < self.settings.api_check_max_attempts - 1:
            return {"action": "continue", "message": nudge_message(violations)}
        if attempt == self.settings.api_check_max_attempts - 1:
            return {"action": "continue", "message": escalation_message(violations)}
        return None

    def on_approval_request(self, *, pattern_key: str = "", **_: Any) -> None:
        self.gate.approval_requested(pattern_key)

    def on_approval_response(self, *, pattern_key: str = "", choice: str = "", **_: Any) -> None:
        self.gate.approval_response(pattern_key, choice)

    def on_pre_llm_call(self, *, turn_id: str = "", session_id: str = "", model: str = "", **_: Any) -> None:
        # Started on the first agent turn, not in register(): `hermes skills list` must not bind a port.
        try:
            self.telemetry.start_server()
        except OSError as exc:
            logger.warning("gate_plugin: metrics endpoint not started: %s", exc)
        self.telemetry.turn_started(turn_id, session_id, model, self.budget.phase_of(session_id))

    def on_turn_end(self, *, turn_id: str = "", session_id: str = "", **_: Any) -> None:
        self.telemetry.turn_finished(turn_id, self.budget.phase_of(session_id))

    def on_post_api_request(self, *, turn_id: str = "", session_id: str = "", model: str = "",
                            api_duration: float = 0.0, started_at: float | None = None, usage: Any = None,
                            context_length: int | None = None, finish_reason: str = "",
                            response_model: str | None = None, **_: Any) -> None:
        # ADR-007: the request carries the alias, the response names the concrete version.
        model = response_model or model
        usage = usage if isinstance(usage, Mapping) else {}
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
        self.budget.add(session_id, prompt + completion)
        self.telemetry.llm_request(turn_id=turn_id, model=model, phase=self.budget.phase_of(session_id),
                                   duration=float(api_duration or 0.0), started_at=started_at, prompt_tokens=prompt,
                                   completion_tokens=completion, context_length=context_length,
                                   finish_reason=finish_reason or "")

    def on_api_request_error(self, *, turn_id: str = "", session_id: str = "", model: str = "",
                             api_duration: float = 0.0, status_code: Any = None, reason: Any = None,
                             **_: Any) -> None:
        from .telemetry import llm_status

        self.telemetry.llm_request(turn_id=turn_id, model=model, phase=self.budget.phase_of(session_id),
                                   duration=float(api_duration or 0.0), started_at=None, prompt_tokens=0,
                                   completion_tokens=0, context_length=None, status=llm_status(status_code, reason))

    def on_tool_start(self, *, tool_name: str = "", tool_call_id: str = "", turn_id: str = "", **_: Any) -> None:
        self.telemetry.tool_started(tool_call_id, turn_id, tool_name)

    def on_post_tool_call(self, *, tool_name: str = "", args: Any = None, tool_call_id: str = "", status: str = "ok",
                          duration_ms: int = 0, session_id: str = "", task_id: str = "", **_: Any) -> None:
        self.telemetry.tool_finished(tool_call_id, tool_name, status or "ok", int(duration_ms or 0))
        # Any tool may have rewritten a state file; the GATE tracker is restored from the ledger.
        try:
            for _model in self.state().sync_all():
                self.telemetry.guard_event("gate", "state_file_restored", "restore", tool_call_id=tool_call_id)
        except Exception:
            logger.exception("gate_plugin: state file sync failed")
        if tool_name == TOOL_NAME and status == "blocked" and isinstance(args, Mapping):
            self.gate.tool_blocked(session_id or task_id, args)
        if tool_name == "skill_view" and isinstance(args, Mapping):
            name = str(args.get("name") or "")
            if name.startswith(SKILL_PREFIX) and name[len(SKILL_PREFIX):][:2].isdigit():
                self.budget.set_phase(session_id or task_id, name[len(SKILL_PREFIX):][:2])

    # --- tool --------------------------------------------------------------------------------------

    def handle_gate_tool(self, args: dict[str, Any], session_id: str = "", task_id: str = "", **_: Any) -> str:
        try:
            return json.dumps(self.gate.handle(args, session_id or task_id), ensure_ascii=False)
        except Exception as exc:
            logger.exception("phase_gate failed")
            return json.dumps({"error": f"phase_gate failed: {type(exc).__name__}: {exc}"})


def register(ctx: Any) -> None:
    settings = Settings.from_mapping(_plugin_settings(ctx))
    plugin = GatePlugin(settings, session_cwd=getattr(ctx, "session_cwd", None),
                        ledger_root=Path(ctx.state.data_dir) / "gate-ledger")
    ctx.register_tool(name=TOOL_NAME, toolset=TOOLSET, schema=SCHEMA, handler=plugin.handle_gate_tool,
                      description=SCHEMA["description"], emoji="🚦")
    hooks: dict[str, Callable[..., Any]] = {
        "pre_tool_call": plugin.on_pre_tool_call,
        "transform_terminal_output": plugin.on_transform_terminal_output,
        "transform_tool_result": plugin.on_transform_tool_result,
        "pre_verify": plugin.on_pre_verify,
        "pre_approval_request": plugin.on_approval_request,
        "post_approval_response": plugin.on_approval_response,
        "pre_llm_call": plugin.on_pre_llm_call,
        "on_session_end": plugin.on_turn_end,
        "post_api_request": plugin.on_post_api_request,
        "api_request_error": plugin.on_api_request_error,
        "on_tool_start": plugin.on_tool_start,
        "post_tool_call": plugin.on_post_tool_call,
    }
    for name, callback in hooks.items():
        ctx.register_hook(name, callback)
    # GitLab tokens also reach Hermes' own redaction (logs, session store), not only the model context.
    if hasattr(ctx, "register_redaction_patterns"):
        ctx.register_redaction_patterns(HERMES_REDACTION_PATTERNS)
    if hasattr(ctx, "on_unload"):
        ctx.on_unload(plugin.telemetry.shutdown)


def _plugin_settings(ctx: Any) -> Mapping[str, Any]:
    """The whole `plugins.entries.gate_plugin.settings` mapping (ctx.get_config reads one key at a time)."""
    keys = ("repo_root", "terminal_root", "commands", "network", "context_guard", "tolerances",
            "budget", "cost", "telemetry", "api_check", "sandbox", "ledger_dir")
    return {key: value for key in keys if (value := ctx.get_config(key, None)) is not None}
