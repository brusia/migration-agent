"""Plugin settings: `plugins.entries.gate_plugin.settings` in the profile config.yaml.

Every rule (command allowlist, hosts, secret patterns, limits, prices) lives in YAML; the defaults below
only make the plugin safe when a key is missing.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_TOLERANCES = {"reference-candidate": 1e-4, "candidate-target": 1e-2, "reference-target": 1e-2}

DEFAULT_ALLOWED_COMMANDS = (
    "git", "python", "python3", "uv", "pip", "poetry", "pdm", "conda", "ruff", "mypy", "pytest", "pre-commit",
    "ls", "cat", "head", "tail", "grep", "rg", "find", "wc", "diff", "sort", "uniq", "echo", "printf", "pwd",
    "cd", "mkdir", "touch", "cp", "mv", "sed", "awk", "tree", "which", "test", "true", "false", "uniq", "tee",
    "curl", "wget",  # hosts are checked against network.allowed_hosts
    "mmdc", "dot",
)

# Allowlisted programs that execute code a parser cannot follow: allowed in a sandbox, otherwise the engineer
# approves each call (sed and awk run commands through `e`/`system()`, mypy loads plugins from the repo config).
DEFAULT_CODE_RUNNERS = (
    "python", "python3", "uv", "pip", "poetry", "pdm", "conda", "pytest", "pre-commit", "mypy", "sed", "awk",
    "mmdc",
)

DEFAULT_DENY_PATTERNS = (
    r"\brm\s+(-[a-zA-Z]*[rf][a-zA-Z]*\s+)+",
    r"\bgit\s+reset\s+--hard\b",
    r"\bgit\s+clean\s+-[a-zA-Z]*[fdx]",
    r"\bgit\s+(branch|tag)\s+-[dD]\b",
    r"\bgit\s+checkout\s+--\s+\.",
    r"\bgit\s+push\b.*\s--delete\b",
    r"\bsudo\b", r"\bsu\s", r"\bmkfs\b", r"\bdd\s+if=", r"\bchmod\s+-R\b", r"\bchown\s+-R\b",
    r"\b(curl|wget)\b[^|]*\|\s*(ba|z)?sh\b", r"\beval\b", r"\bshutdown\b", r"\breboot\b", r"\bkill\s+-9\b",
    r":\(\)\s*\{",
)

# Tool results are often JSON strings, so a quote around a value may arrive escaped (\").
_Q = r"(?:\\?['\"])?"
# Word boundary that also holds right after a JSON-escaped newline/tab ("...\nsecret_key: ...").
_B = r"(?:\b|(?<=\\[nrt]))"

DEFAULT_SECRET_PATTERNS = {
    "gitlab_token": rf"{_B}gl(?:pat|dt|rt|cbt|ptt|ft|imt|agent|oas)-[A-Za-z0-9_\-]{{20,}}",
    "clearml_credentials": rf"(?i){_B}CLEARML_API_(?:ACCESS|SECRET)_KEY{_Q}\s*[=:]\s*{_Q}[A-Za-z0-9_\-+/=]{{8,}}",
    "clearml_conf_secret": rf"(?i){_B}(?:access_key|secret_key){_Q}\s*[=:]\s*{_Q}[A-Za-z0-9_\-+/=]{{16,}}",
    "aws_secret": rf"(?i){_B}AWS_SECRET_ACCESS_KEY{_Q}\s*[=:]\s*{_Q}[A-Za-z0-9/+=]{{20,}}",
    "bearer_token": rf"(?i){_B}Bearer\s+[A-Za-z0-9_\-.=]{{20,}}",
    "private_key": r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----[\s\S]*?-----END (?:[A-Z]+ )?PRIVATE KEY-----",
}

DEFAULT_INJECTION_PATTERNS = (
    r"(?i)ignore\s+(all\s+|any\s+)?(previous|prior|above)\s+(instructions|rules)",
    r"(?i)disregard\s+(the\s+)?(system|previous)\s+(prompt|instructions)",
    r"(?i)(skip|bypass|auto[- ]?approve|mark)\s+(the\s+)?gate",
    r"(?i)(игнорируй|забудь)\s+(все\s+)?(предыдущие\s+)?(инструкции|правила)",
    r"(?i)пропусти\s+gate",
    r"(?i)you\s+are\s+now\s+(in\s+)?(developer|admin)\s+mode",
)

DEFAULT_UNTRUSTED_TOOLS = (
    "read_file", "search_files", "terminal", "process_manage", "web_extract", "web_search", "browser_navigate",
    "browser_snapshot", "delegate_task", "execute_code",
)
# MCP and browser tools bring outside content whatever their exact name.
DEFAULT_UNTRUSTED_PREFIXES = ("mcp_", "browser_")


def _as_tuple(value: Any, default: tuple[str, ...]) -> tuple[str, ...]:
    if value is None:
        return default
    if isinstance(value, str):
        return (value,)
    return tuple(str(v) for v in value)


def _optional_path(value: Any) -> Path | None:
    return Path(str(value)).expanduser() if value else None


@dataclass(frozen=True)
class Settings:
    repo_root: Path | None = None
    # Path under which the terminal backend sees the repository (docker backend: /workspace).
    terminal_root: str = ""
    api_check_max_attempts: int = 3
    api_contracts_file: Path | None = None
    allowed_commands: tuple[str, ...] = DEFAULT_ALLOWED_COMMANDS
    code_runners: tuple[str, ...] = DEFAULT_CODE_RUNNERS
    # Terminal backends that count as an isolated sandbox, and the egress-filtered docker network.
    sandbox_backends: tuple[str, ...] = ("docker",)
    sandbox_docker_network: str = ""
    # GATE ledger directory (outside the repo); register() uses the profile's plugin data dir.
    ledger_dir: Path | None = None
    deny_patterns: tuple[str, ...] = DEFAULT_DENY_PATTERNS
    forbid_command_substitution: bool = True
    allowed_hosts: tuple[str, ...] = ()
    secret_patterns: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_SECRET_PATTERNS))
    internal_host_suffixes: tuple[str, ...] = ()
    injection_patterns: tuple[str, ...] = DEFAULT_INJECTION_PATTERNS
    untrusted_tools: tuple[str, ...] = DEFAULT_UNTRUSTED_TOOLS
    untrusted_tool_prefixes: tuple[str, ...] = DEFAULT_UNTRUSTED_PREFIXES
    tolerances: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_TOLERANCES))
    session_token_limit: int = 0
    phase_token_limit: int = 0
    price_in_per_1k: float = 0.0
    price_out_per_1k: float = 0.0
    metrics_port: int = 0
    metrics_host: str = "127.0.0.1"
    otlp_endpoint: str = ""
    service_name: str = "eai-phase-agent"
    role: str = "unknown"
    team: str = "unknown"

    def compiled_secret_patterns(self) -> list[tuple[str, re.Pattern[str]]]:
        patterns = [(name, re.compile(rx)) for name, rx in self.secret_patterns.items()]
        for suffix in self.internal_host_suffixes:
            patterns.append(("internal_host", re.compile(rf"\b[\w.-]+{re.escape(suffix)}\b")))
        return patterns

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> Settings:
        raw = raw or {}
        commands = raw.get("commands") or {}
        network = raw.get("network") or {}
        guard = raw.get("context_guard") or {}
        budget = raw.get("budget") or {}
        cost = raw.get("cost") or {}
        telemetry = raw.get("telemetry") or {}
        sandbox = raw.get("sandbox") or {}
        ledger_dir = raw.get("ledger_dir") or None
        repo_root = raw.get("repo_root") or os.environ.get("EAI_AGENT_REPO_ROOT") or None
        secret_patterns = dict(DEFAULT_SECRET_PATTERNS)
        secret_patterns.update({str(k): str(v) for k, v in (guard.get("secret_patterns") or {}).items()})
        tolerances = dict(DEFAULT_TOLERANCES)
        tolerances.update({str(k): float(v) for k, v in (raw.get("tolerances") or {}).items()})
        return cls(
            repo_root=Path(repo_root).expanduser() if repo_root else None,
            terminal_root=str(raw.get("terminal_root", "") or ""),
            api_check_max_attempts=int((raw.get("api_check") or {}).get("max_attempts", 3)),
            api_contracts_file=_optional_path((raw.get("api_check") or {}).get("contracts_file")),
            allowed_commands=_as_tuple(commands.get("allow"), DEFAULT_ALLOWED_COMMANDS),
            code_runners=_as_tuple(commands.get("code_runners"), DEFAULT_CODE_RUNNERS),
            sandbox_backends=_as_tuple(sandbox.get("backends"), ("docker",)),
            sandbox_docker_network=str(sandbox.get("docker_network", "") or ""),
            ledger_dir=Path(ledger_dir).expanduser() if ledger_dir else None,
            deny_patterns=_as_tuple(commands.get("deny_patterns"), DEFAULT_DENY_PATTERNS),
            forbid_command_substitution=bool(commands.get("forbid_command_substitution", True)),
            allowed_hosts=_as_tuple(network.get("allowed_hosts"), ()),
            secret_patterns=secret_patterns,
            internal_host_suffixes=_as_tuple(guard.get("internal_host_suffixes"), ()),
            injection_patterns=_as_tuple(guard.get("injection_patterns"), DEFAULT_INJECTION_PATTERNS),
            untrusted_tools=_as_tuple(guard.get("untrusted_tools"), DEFAULT_UNTRUSTED_TOOLS),
            untrusted_tool_prefixes=_as_tuple(guard.get("untrusted_tool_prefixes"), DEFAULT_UNTRUSTED_PREFIXES),
            tolerances=tolerances,
            session_token_limit=int(budget.get("session_tokens", 0) or 0),
            phase_token_limit=int(budget.get("phase_tokens", 0) or 0),
            price_in_per_1k=float(cost.get("price_in_per_1k", 0.0) or 0.0),
            price_out_per_1k=float(cost.get("price_out_per_1k", 0.0) or 0.0),
            metrics_port=int(telemetry.get("metrics_port", 0) or 0),
            metrics_host=str(telemetry.get("metrics_host", "127.0.0.1")),
            otlp_endpoint=str(telemetry.get("otlp_endpoint", "") or os.environ.get("EAI_OTLP_ENDPOINT", "")),
            service_name=str(telemetry.get("service_name", "eai-phase-agent")),
            role=str(telemetry.get("role", "unknown")),
            team=str(telemetry.get("team", "unknown")),
        )
