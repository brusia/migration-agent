"""Telemetry Exporter: Prometheus metrics and OTLP traces from Hermes observer hooks.

Privacy: no prompt, response, code or file content is exported. Metric labels are low-cardinality only
(phase, model, skill, tool, status + role, team); the session id appears only as a trace attribute.
Missing optional libraries degrade to no-op: an observer must never break the agent.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from .settings import Settings

logger = logging.getLogger(__name__)

LLM_BUCKETS = (0.25, 0.5, 1, 2, 4, 8, 16, 32, 64, 128)
ITERATION_BUCKETS = (1, 2, 3, 5, 8, 13, 21, 34, 55, 100)
RATIO_BUCKETS = (0.1, 0.25, 0.5, 0.75, 0.9, 0.95, 1.0)
_MAX_OPEN_SPANS = 512


def llm_status(status_code: Any, reason: Any) -> str:
    if isinstance(status_code, int):
        if status_code == 429:
            return "429"
        if status_code >= 500:
            return "5xx"
        if status_code >= 400:
            return "4xx"
    if reason and "timeout" in str(reason).lower():
        return "timeout"
    return "error"


def cost_units(prompt_tokens: int, completion_tokens: int, price_in_per_1k: float, price_out_per_1k: float) -> float:
    return prompt_tokens * price_in_per_1k / 1000 + completion_tokens * price_out_per_1k / 1000


class _NoopMetric:
    def labels(self, *_: Any, **__: Any) -> _NoopMetric:
        return self

    def inc(self, *_: Any) -> None: ...

    def observe(self, *_: Any) -> None: ...


@dataclass
class _Metrics:
    llm_duration: Any
    llm_requests: Any
    llm_tokens: Any
    llm_cost: Any
    context_utilization: Any
    loop_iterations: Any
    gate_decisions: Any
    tolerance_verdicts: Any
    guard_events: Any
    tool_calls: Any
    registry: Any = None


def _build_metrics(enabled: bool) -> _Metrics:
    if not enabled:
        noop = _NoopMetric()
        return _Metrics(*(noop,) * 10)
    from prometheus_client import CollectorRegistry, Counter, Histogram

    registry = CollectorRegistry(auto_describe=True)
    common = ["role", "team"]
    return _Metrics(
        llm_duration=Histogram("copilot_llm_request_duration_seconds", "LLM request duration",
                               ["model", "phase", *common], buckets=LLM_BUCKETS, registry=registry),
        llm_requests=Counter("copilot_llm_requests_total", "LLM requests by status",
                             ["model", "phase", "status", *common], registry=registry),
        llm_tokens=Counter("copilot_llm_tokens_total", "LLM tokens by direction",
                           ["model", "phase", "direction", *common], registry=registry),
        llm_cost=Counter("copilot_llm_cost_units_total", "LLM cost in internal units",
                         ["model", "phase", *common], registry=registry),
        context_utilization=Histogram("copilot_context_utilization_ratio", "Prompt tokens / context window",
                                      ["model", "phase", *common], buckets=RATIO_BUCKETS, registry=registry),
        loop_iterations=Histogram("copilot_agent_loop_iterations", "LLM requests per agent turn",
                                  ["phase", *common], buckets=ITERATION_BUCKETS, registry=registry),
        gate_decisions=Counter("copilot_gate_decisions_total", "GATE decisions",
                               ["phase", "decision", *common], registry=registry),
        tolerance_verdicts=Counter("copilot_tolerance_verdicts_total", "Tolerance Judge verdicts",
                                   ["pair", "verdict", *common], registry=registry),
        guard_events=Counter("copilot_guard_events_total", "Guardrail events",
                             ["component", "type", "action", *common], registry=registry),
        tool_calls=Counter("copilot_tool_calls_total", "Tool calls by status",
                           ["tool", "status", *common], registry=registry),
        registry=registry,
    )


class Telemetry:
    def __init__(self, settings: Settings, *, metrics: bool = True, tracer: Any = None) -> None:
        self.settings = settings
        self._common = {"role": settings.role, "team": settings.team}
        self._lock = threading.Lock()
        try:
            self.metrics = _build_metrics(metrics)
        except ImportError:
            logger.warning("gate_plugin: prometheus_client is not installed; metrics are disabled")
            self.metrics = _build_metrics(False)
        self._tracer = tracer if tracer is not None else self._build_tracer()
        self._turn_spans: dict[str, Any] = {}
        self._tool_spans: dict[str, Any] = {}
        self._turn_iterations: dict[str, int] = {}
        self._turn_phase: dict[str, str] = {}
        self._server_started = False

    # --- setup -------------------------------------------------------------------------------------

    def _build_tracer(self) -> Any:
        if not self.settings.otlp_endpoint:
            return None
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor
        except ImportError:
            logger.warning("gate_plugin: opentelemetry SDK is not installed; traces are disabled")
            return None
        endpoint = self.settings.otlp_endpoint.rstrip("/")
        if not endpoint.endswith("/v1/traces"):
            endpoint += "/v1/traces"
        # A private provider: we do not touch the global one Hermes or other plugins may configure.
        provider = TracerProvider(resource=Resource.create({"service.name": self.settings.service_name}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
        self._provider = provider
        return provider.get_tracer("gate_plugin")

    def start_server(self) -> None:
        if self._server_started or not self.settings.metrics_port or self.metrics.registry is None:
            return
        from prometheus_client import start_http_server

        start_http_server(self.settings.metrics_port, addr=self.settings.metrics_host, registry=self.metrics.registry)
        self._server_started = True

    def shutdown(self) -> None:
        provider = getattr(self, "_provider", None)
        if provider is not None:
            provider.shutdown()

    # --- spans -------------------------------------------------------------------------------------

    def _context_for(self, span: Any) -> Any:
        if span is None:
            return None
        from opentelemetry import trace

        return trace.set_span_in_context(span)

    def _start_span(self, name: str, parent: Any = None, start_ns: int | None = None,
                    attributes: dict[str, Any] | None = None) -> Any:
        if self._tracer is None:
            return None
        return self._tracer.start_span(name, context=self._context_for(parent), start_time=start_ns,
                                       attributes={k: v for k, v in (attributes or {}).items() if v is not None})

    @staticmethod
    def _trim(store: dict[str, Any]) -> None:
        while len(store) > _MAX_OPEN_SPANS:
            span = store.pop(next(iter(store)))
            if span is not None:
                span.end()

    def parent_for(self, turn_id: str = "", tool_call_id: str = "") -> Any:
        return self._tool_spans.get(tool_call_id) or self._turn_spans.get(turn_id)

    def turn_started(self, turn_id: str, session_id: str, model: str, phase: str) -> None:
        if not turn_id:
            return
        with self._lock:
            self._turn_iterations[turn_id] = 0
            self._turn_phase[turn_id] = phase
            span = self._start_span("agent.turn", attributes={
                "session.id": session_id, "llm.model": model, "agent.phase": phase})
            if span is not None:
                self._turn_spans[turn_id] = span
                self._trim(self._turn_spans)

    def turn_finished(self, turn_id: str, phase: str) -> None:
        with self._lock:
            iterations = self._turn_iterations.pop(turn_id, None)
            phase = self._turn_phase.pop(turn_id, phase)
            span = self._turn_spans.pop(turn_id, None)
        if iterations is not None:
            self.metrics.loop_iterations.labels(phase=phase, **self._common).observe(iterations)
        if span is not None:
            span.set_attribute("agent.loop_iterations", iterations or 0)
            span.end()

    @contextmanager
    def span(self, name: str, turn_id: str = "", tool_call_id: str = "", **attributes: Any) -> Iterator[Any]:
        span = self._start_span(name, self.parent_for(turn_id, tool_call_id), attributes=attributes)
        try:
            yield span
        finally:
            if span is not None:
                span.end()

    # --- LLM ---------------------------------------------------------------------------------------

    def llm_request(self, *, turn_id: str, model: str, phase: str, duration: float, started_at: float | None,
                    prompt_tokens: int, completion_tokens: int, context_length: int | None, status: str = "ok",
                    finish_reason: str = "") -> None:
        labels = {"model": model, "phase": phase, **self._common}
        self.metrics.llm_duration.labels(**labels).observe(duration)
        self.metrics.llm_requests.labels(status=status, **labels).inc()
        if prompt_tokens:
            self.metrics.llm_tokens.labels(direction="input", **labels).inc(prompt_tokens)
        if completion_tokens:
            self.metrics.llm_tokens.labels(direction="output", **labels).inc(completion_tokens)
        cost = cost_units(prompt_tokens, completion_tokens, self.settings.price_in_per_1k,
                          self.settings.price_out_per_1k)
        if cost:
            self.metrics.llm_cost.labels(**labels).inc(cost)
        if context_length and prompt_tokens:
            self.metrics.context_utilization.labels(**labels).observe(min(prompt_tokens / context_length, 1.0))
        with self._lock:
            if turn_id in self._turn_iterations:
                self._turn_iterations[turn_id] += 1
        start = started_at or time.time() - duration
        span = self._start_span("llm.request", self._turn_spans.get(turn_id), int(start * 1e9), {
            "llm.model": model, "llm.status": status, "llm.finish_reason": finish_reason or None,
            "llm.tokens.input": prompt_tokens, "llm.tokens.output": completion_tokens, "llm.cost_units": cost})
        if span is not None:
            span.end(end_time=int((start + duration) * 1e9))

    # --- tools -------------------------------------------------------------------------------------

    def tool_started(self, tool_call_id: str, turn_id: str, tool: str) -> None:
        if not tool_call_id:
            return
        with self._lock:
            span = self._start_span("tool.call", self._turn_spans.get(turn_id), attributes={"tool.name": tool})
            if span is not None:
                self._tool_spans[tool_call_id] = span
                self._trim(self._tool_spans)

    def tool_finished(self, tool_call_id: str, tool: str, status: str, duration_ms: int) -> None:
        self.metrics.tool_calls.labels(tool=tool, status=status, **self._common).inc()
        with self._lock:
            span = self._tool_spans.pop(tool_call_id, None)
        if span is not None:
            span.set_attribute("tool.status", status)
            span.set_attribute("tool.duration_ms", duration_ms)
            span.end()

    # --- domain events -----------------------------------------------------------------------------

    def guard_event(self, component: str, event_type: str, action: str, *, turn_id: str = "",
                    tool_call_id: str = "", count: int = 1) -> None:
        self.metrics.guard_events.labels(component=component, type=event_type, action=action,
                                         **self._common).inc(count)
        with self.span(f"guard.{component}", turn_id, tool_call_id,
                       **{"guard.type": event_type, "guard.action": action, "guard.count": count}):
            pass

    def gate_decision(self, phase: str, decision: str) -> None:
        self.metrics.gate_decisions.labels(phase=phase, decision=decision, **self._common).inc()

    def tolerance_verdict(self, pair: str, verdict: str) -> None:
        self.metrics.tolerance_verdicts.labels(pair=pair, verdict=verdict, **self._common).inc()


def phase_label(phase: int | None) -> str:
    return f"{phase:02d}" if isinstance(phase, int) else "unknown"
