import pytest
from prometheus_client import generate_latest

from gate_plugin.budget import TokenBudget
from gate_plugin.plugin import GatePlugin
from gate_plugin.settings import Settings
from gate_plugin.telemetry import Telemetry, cost_units, llm_status

METRIC_NAMES = [
    "copilot_llm_request_duration_seconds", "copilot_llm_requests_total", "copilot_llm_tokens_total",
    "copilot_llm_cost_units_total", "copilot_context_utilization_ratio", "copilot_agent_loop_iterations",
    "copilot_gate_decisions_total", "copilot_tolerance_verdicts_total", "copilot_guard_events_total",
    "copilot_tool_calls_total",
]


def test_budget_blocks_after_limit():
    budget = TokenBudget(session_limit=100, phase_limit=0)
    budget.add("s", 60)
    assert budget.block_message("s", "terminal") is None
    budget.add("s", 50)
    assert "session limit" in budget.block_message("s", "terminal")
    assert budget.block_message("s", "phase_gate") is None


def test_phase_budget_resets_per_phase():
    budget = TokenBudget(session_limit=0, phase_limit=50)
    budget.set_phase("s", "01")
    budget.add("s", 60)
    assert budget.block_message("s", "terminal")
    budget.set_phase("s", "02")
    assert budget.block_message("s", "terminal") is None


def test_cost_formula():
    assert cost_units(1000, 500, 0.02, 0.08) == pytest.approx(0.02 + 0.04)


@pytest.mark.parametrize(("code", "reason", "status"), [(429, None, "429"), (503, None, "5xx"),
                                                         (None, "ReadTimeout", "timeout"), (None, None, "error")])
def test_llm_status(code, reason, status):
    assert llm_status(code, reason) == status


@pytest.fixture
def plugin(settings):
    return GatePlugin(settings, telemetry=Telemetry(settings))


def scrape(plugin):
    return generate_latest(plugin.telemetry.metrics.registry).decode()


def test_all_adr004_metrics_exported(plugin):
    plugin.on_pre_llm_call(turn_id="t1", session_id="s", model="eai-agent")
    plugin.on_post_api_request(turn_id="t1", session_id="s", model="eai-agent", api_duration=1.5,
                               usage={"prompt_tokens": 1000, "output_tokens": 50}, context_length=4000)
    plugin.on_api_request_error(turn_id="t1", session_id="s", model="eai-agent", status_code=503)
    plugin.on_tool_start(tool_name="terminal", tool_call_id="c1", turn_id="t1")
    plugin.on_post_tool_call(tool_name="terminal", tool_call_id="c1", status="ok", duration_ms=10)
    plugin.on_pre_tool_call(tool_name="terminal", args={"command": "rm -rf /"}, session_id="s", turn_id="t1")
    plugin.on_transform_terminal_output(output="glpat-AbCdEfGhIjKlMnOpQrStUv12", turn_id="t1")
    plugin.telemetry.gate_decision("01", "confirmed")
    plugin.telemetry.tolerance_verdict("reference-candidate", "within")
    plugin.on_turn_end(turn_id="t1", session_id="s")
    text = scrape(plugin)
    for name in METRIC_NAMES:
        assert name in text, name
    assert 'copilot_llm_tokens_total{direction="input"' in text
    assert 'copilot_llm_requests_total{model="eai-agent",phase="unknown",role="unknown",status="5xx"' in text
    assert 'component="policy",role="unknown",team="unknown",type="destructive"' in text
    assert "copilot_context_utilization_ratio_count" in text


def test_metrics_have_no_content_or_session_labels(plugin):
    plugin.on_post_api_request(turn_id="t9", session_id="secret-session-123", model="eai-agent",
                               usage={"prompt_tokens": 10, "output_tokens": 1})
    plugin.on_transform_terminal_output(output="CLEARML_API_SECRET_KEY=Zx8sK2mN4pQ7rT9vW1yB")
    text = scrape(plugin)
    assert "secret-session-123" not in text and "Zx8sK2mN4pQ7rT9vW1yB" not in text and "t9" not in text


def test_trace_tree(settings):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    plugin = GatePlugin(settings, telemetry=Telemetry(settings, tracer=provider.get_tracer("t")))
    plugin.on_pre_llm_call(turn_id="t1", session_id="s", model="eai-agent")
    plugin.on_post_api_request(turn_id="t1", session_id="s", model="eai-agent", api_duration=0.2,
                               usage={"prompt_tokens": 5, "output_tokens": 1})
    plugin.on_tool_start(tool_name="terminal", tool_call_id="c1", turn_id="t1")
    plugin.on_transform_tool_result(tool_name="terminal", result="glpat-AbCdEfGhIjKlMnOpQrStUv12",
                                    turn_id="t1", tool_call_id="c1")
    plugin.on_post_tool_call(tool_name="terminal", tool_call_id="c1", status="ok")
    plugin.on_turn_end(turn_id="t1", session_id="s")
    spans = {s.name: s for s in exporter.get_finished_spans()}
    assert {"agent.turn", "llm.request", "tool.call", "guard.context_guard"} <= set(spans)
    turn = spans["agent.turn"]
    assert spans["llm.request"].parent.span_id == turn.context.span_id
    assert spans["tool.call"].parent.span_id == turn.context.span_id
    assert spans["guard.context_guard"].parent.span_id == spans["tool.call"].context.span_id
    for span in spans.values():
        assert "glpat" not in str(dict(span.attributes or {}))


def test_pre_tool_call_fails_closed(plugin, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("bug")

    monkeypatch.setattr(plugin.policy, "check", boom)
    result = plugin.on_pre_tool_call(tool_name="terminal", args={"command": "ls"})
    assert result["action"] == "block"


def test_api_check_retries_then_escalates(plugin, repo):
    (repo / "src").mkdir()
    (repo / "src" / "job.py").write_text("from corelib.magic import autofix\n")
    nudges = [plugin.on_pre_verify(attempt=i, changed_paths=["src/job.py"]) for i in range(4)]
    assert nudges[0]["action"] == "continue" and "not in the library contracts" in nudges[0]["message"]
    assert "retry limit" in nudges[2]["message"]
    assert nudges[3] is None
    (repo / "src" / "job.py").write_text("from corelib.pipeline import Pipeline\n")
    assert plugin.on_pre_verify(attempt=0, changed_paths=["src/job.py"]) is None


def test_settings_from_yaml_mapping():
    s = Settings.from_mapping({"tolerances": {"reference-candidate": 1e-5}, "budget": {"session_tokens": 10},
                               "commands": {"allow": ["git"]}})
    assert s.tolerances["reference-candidate"] == 1e-5 and s.tolerances["candidate-target"] == 1e-2
    assert s.session_token_limit == 10 and s.allowed_commands == ("git",)
