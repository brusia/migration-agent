"""Install the profile into a throwaway HERMES_HOME and check it the way an engineer would see it.

Checks: `hermes profile install` succeeds, 14 phase skills are listed, gate_plugin loads with its tool and hooks,
NeMo Relay shared metrics are off, `hermes doctor` reports no plugin/skill/config errors (environment errors like
a missing Docker or .env on the CI runner are reported, not failed).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILE = "eai-phase-agent"
HERMES = Path(sys.executable).with_name("hermes")
EXPECTED_HOOKS = {"pre_tool_call", "transform_terminal_output", "transform_tool_result", "pre_verify",
                  "pre_approval_request", "post_approval_response", "post_api_request", "post_tool_call"}
ENVIRONMENT_ONLY = re.compile(
    r"\.env file missing|Docker or Podman|not on your PATH|outside the venv|Node\.js|Chromium|auth|API|SQLite",
    re.IGNORECASE,
)

PROBE = """
from hermes_cli.plugins import get_plugin_manager
from hermes_cli.config import load_config
from tools.registry import registry
manager = get_plugin_manager(); manager.discover_and_load()
loaded = manager._plugins.get("gate_plugin")
print("LOADED", bool(loaded and loaded.enabled), getattr(loaded, "error", None))
print("TOOL", registry.get_entry("phase_gate") is not None)
print("HOOKS", ",".join(sorted(manager._hooks)))
print("SHARED", load_config().get("telemetry", {}).get("shared_metrics", {}).get("enabled"))
"""


def run(cmd: list[str], env: dict[str, str]) -> str:
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600, check=False)
    return proc.stdout + proc.stderr


def main() -> int:
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="eai-profile-") as tmp:
        env = {**os.environ, "HOME": tmp, "HERMES_HOME": f"{tmp}/.hermes", "NO_COLOR": "1",
               "EAI_LLM_BASE_URL": "http://127.0.0.1:9/v1", "EAI_LLM_API_KEY": "ci"}
        Path(env["HERMES_HOME"]).mkdir()
        out = run([str(HERMES), "profile", "install", str(ROOT / "distribution"), "-y"], env)
        if f"Installed '{PROFILE}'" not in out:
            failures.append(f"profile install failed:\n{out[-2000:]}")
        skills = run([str(HERMES), "-p", PROFILE, "skills", "list"], env)
        phases = sorted(set(re.findall(r"\bphase-\d\d\b", skills)))
        if len(phases) != 14:
            failures.append(f"expected 14 phase skills, got {len(phases)}: {phases}")
        profile_env = {**env, "HERMES_HOME": f"{tmp}/.hermes/profiles/{PROFILE}"}
        probe = dict(line.split(" ", 1) for line in run([sys.executable, "-c", PROBE], profile_env).splitlines()
                     if line.split(" ", 1)[0] in {"LOADED", "TOOL", "HOOKS", "SHARED"})
        if not probe.get("LOADED", "").startswith("True"):
            failures.append(f"gate_plugin not loaded: {probe.get('LOADED')}")
        if probe.get("TOOL") != "True":
            failures.append("phase_gate tool not registered")
        if missing := EXPECTED_HOOKS - set(probe.get("HOOKS", "").split(",")):
            failures.append(f"hooks not registered: {sorted(missing)}")
        if probe.get("SHARED") not in {"False", "None"}:
            failures.append(f"telemetry.shared_metrics.enabled = {probe.get('SHARED')}")
        doctor = run([str(HERMES), "-p", PROFILE, "doctor"], env)
        errors = [ln.strip() for ln in doctor.splitlines() if "✗" in ln]
        env_errors = [e for e in errors if ENVIRONMENT_ONLY.search(e)]
        failures += [f"hermes doctor: {e}" for e in errors if e not in env_errors]
    print(f"phase skills: {len(phases)}; gate_plugin: {probe.get('LOADED')}; shared_metrics: {probe.get('SHARED')}")
    for e in env_errors:
        print(f"doctor (environment, not a profile error): {e}")
    for f in failures:
        print(f"FAIL: {f}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
