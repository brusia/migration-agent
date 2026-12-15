"""Is the terminal an isolated sandbox? Decides whether code runners need the engineer's confirmation.

A command that runs arbitrary code (python, pytest, uv run, awk, ...) cannot be checked by parsing it. It is
contained only by the terminal backend: a docker container that mounts nothing but the model repository and
whose network is either off or the operator's egress-filtered network (`sandbox.docker_network`). Hermes
passes the terminal settings to tools as `TERMINAL_*` values; we read the same values.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable

from .settings import Settings

_NETWORK_FLAGS = ("--network", "--net")


def _hermes_terminal_env(name: str, default: str = "") -> str:
    try:
        from terminal_backends.terminal_scope import terminal_env
    except ImportError:  # outside Hermes (unit tests, evals tooling)
        return os.environ.get(name, default)
    return str(terminal_env(name, default))


def _extra_args_network(raw: str) -> str | None:
    try:
        args = [a for a in json.loads(raw or "[]") if isinstance(a, str)]
    except ValueError:
        return "<invalid docker_extra_args>"
    for i, arg in enumerate(args):
        for flag in _NETWORK_FLAGS:
            if arg == flag:
                return args[i + 1] if i + 1 < len(args) else ""
            if arg.startswith(f"{flag}="):
                return arg.split("=", 1)[1]
    return None


def auto_approval_active() -> str | None:
    """Why Hermes would approve an `approve` escalation without asking anyone (yolo, approvals.mode=off)."""
    try:
        from approval import context as approval_context
        from approval import gate as approval_gate
    except ImportError:  # outside Hermes: nothing auto-approves
        return None
    if approval_gate._yolo_active():
        return "yolo mode"
    if approval_context._get_approval_mode() == "off":
        return "approvals.mode: off"
    return None


def _truthy(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def sandbox_problem(settings: Settings, env: Callable[[str, str], str] = _hermes_terminal_env) -> str | None:
    """None when the terminal is an isolated sandbox, otherwise why it is not."""
    backend = env("TERMINAL_ENV", "local") or "local"
    if backend not in settings.sandbox_backends:
        return f"terminal backend {backend!r} is not a sandbox (sandbox.backends: {list(settings.sandbox_backends)})"
    if backend != "docker":
        return None
    try:
        volumes = json.loads(env("TERMINAL_DOCKER_VOLUMES", "[]") or "[]")
    except ValueError:
        volumes = ["<invalid>"]
    if volumes:
        return "terminal.docker_volumes mounts host paths into the sandbox"
    if not _truthy(env("TERMINAL_DOCKER_NETWORK", "true")):
        return None
    network = _extra_args_network(env("TERMINAL_DOCKER_EXTRA_ARGS", "[]"))
    if settings.sandbox_docker_network and network == settings.sandbox_docker_network:
        return None
    return ("the docker sandbox has unrestricted network; set terminal.docker_network: false or run it on "
            f"the egress-filtered network sandbox.docker_network ({settings.sandbox_docker_network or 'unset'})")
