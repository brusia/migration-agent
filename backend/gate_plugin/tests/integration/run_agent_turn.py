"""Run one real Hermes AIAgent turn in a clean process (HERMES_HOME is set by the caller).

Env: EAI_TEST_BASE_URL, EAI_TEST_PROMPT, EAI_TEST_APPROVAL (once|deny|none), EAI_TEST_TOOLSETS,
EAI_TEST_API_KEY (real endpoint only).
Prints one JSON line: {"final_response": ..., "approvals": [...]}.
"""

from __future__ import annotations

import json
import os
import sys


def main() -> int:
    from run_agent import AIAgent
    from tools.terminal_tool import set_approval_callback

    answer = os.environ.get("EAI_TEST_APPROVAL", "none")
    approvals: list[str] = []

    def approval_callback(command: str, description: str, **_: object) -> str:
        approvals.append(description)
        return answer if answer != "none" else "deny"

    if answer != "none":
        os.environ["HERMES_INTERACTIVE"] = "1"
        set_approval_callback(approval_callback)
    agent = AIAgent(
        base_url=os.environ["EAI_TEST_BASE_URL"], api_key=os.environ.get("EAI_TEST_API_KEY", "sk-test"),
        provider="custom", model="eai-agent", quiet_mode=True, skip_context_files=True, skip_memory=True,
        enabled_toolsets=os.environ.get("EAI_TEST_TOOLSETS", "terminal,file,phase_gate").split(","),
    )
    result = agent.run_conversation(os.environ["EAI_TEST_PROMPT"])
    print(json.dumps({"final_response": result.get("final_response"), "approvals": approvals}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
