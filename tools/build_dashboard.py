"""Generate the Grafana dashboard "Phase Agent" (ADR-004: four rows) as provisioned JSON.

Output: infra/compose/grafana/dashboards/phase-agent.json. `--check` fails if the committed file differs.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

OUT = Path(__file__).resolve().parent.parent / "infra/compose/grafana/dashboards/phase-agent.json"
PROM = {"type": "prometheus", "uid": "prometheus"}

# Hermes CLI sessions expose a fresh in-process registry: a one-off event creates its counter at 1 and
# the process often exits before any second increment, so increase() over that series is 0. Summing each
# series' max over the window counts the first increment too and still adds up across process restarts.
ROWS: list[tuple[str, list[dict[str, Any]]]] = [
    ("Golden signals", [
        {"title": "LLM latency p50/p95", "unit": "s", "targets": [
            ("p95", "histogram_quantile(0.95, sum by (le, model) (rate(copilot_llm_request_duration_seconds_bucket[5m])))"),
            ("p50", "histogram_quantile(0.5, sum by (le, model) (rate(copilot_llm_request_duration_seconds_bucket[5m])))"),
            ("TTFT p95 (vLLM)", "histogram_quantile(0.95, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket[5m])))"),
        ]},
        {"title": "Traffic: LLM requests/min by phase", "unit": "reqpm", "targets": [
            ("{{phase}}", "sum by (phase) (rate(copilot_llm_requests_total[5m])) * 60"),
        ]},
        {"title": "Errors: LLM error ratio, tool errors", "unit": "percentunit", "targets": [
            ("LLM errors", 'sum(rate(copilot_llm_requests_total{status!="ok"}[5m])) / sum(rate(copilot_llm_requests_total[5m]))'),
            ("tool errors", 'sum(rate(copilot_tool_calls_total{status="error"}[5m])) / sum(rate(copilot_tool_calls_total[5m]))'),
        ]},
        {"title": "Saturation: GPU, vLLM queue, KV-cache", "unit": "percentunit", "targets": [
            ("GPU util", "avg(DCGM_FI_DEV_GPU_UTIL) / 100"),
            ("KV-cache usage", "avg(vllm:gpu_cache_usage_perc)"),
            ("requests waiting", "sum(vllm:num_requests_waiting)"),
        ]},
    ]),
    ("AI metrics", [
        {"title": "Token usage by direction and phase", "unit": "short", "targets": [
            ("{{direction}} {{phase}}", "sum by (direction, phase) (rate(copilot_llm_tokens_total[5m])) * 60"),
        ]},
        {"title": "Average cost per request (internal units)", "unit": "short", "targets": [
            ("cost/request", "sum(rate(copilot_llm_cost_units_total[1h])) / sum(rate(copilot_llm_requests_total[1h]))"),
        ]},
        {"title": "Context utilization p50/p95", "unit": "percentunit", "targets": [
            ("p95 {{phase}}", "histogram_quantile(0.95, sum by (le, phase) (rate(copilot_context_utilization_ratio_bucket[15m])))"),
            ("p50", "histogram_quantile(0.5, sum by (le) (rate(copilot_context_utilization_ratio_bucket[15m])))"),
        ]},
        {"title": "Agent loop iterations per turn p95", "unit": "short", "targets": [
            ("p95 {{phase}}", "histogram_quantile(0.95, sum by (le, phase) (rate(copilot_agent_loop_iterations_bucket[30m])))"),
        ]},
    ]),
    ("Agent quality (online)", [
        {"title": "GATE decisions by phase", "unit": "short", "kind": "barchart", "targets": [
            ("{{phase}} {{decision}}", "sum by (phase, decision) (max_over_time(copilot_gate_decisions_total[$__range]))"),
        ]},
        {"title": "Tolerance verdicts by pair", "unit": "short", "kind": "barchart", "targets": [
            ("{{pair}} {{verdict}}", "sum by (pair, verdict) (max_over_time(copilot_tolerance_verdicts_total[$__range]))"),
        ]},
        {"title": "GATE rejection ratio", "unit": "percentunit", "targets": [
            ("rejected", 'sum(max_over_time(copilot_gate_decisions_total{decision!="confirmed"}[1d])) / sum(max_over_time(copilot_gate_decisions_total[1d]))'),
        ]},
    ]),
    ("Security", [
        {"title": "Guard events by component/type/action", "unit": "short", "kind": "barchart", "targets": [
            ("{{component}} {{type}} {{action}}", "sum by (component, type, action) (max_over_time(copilot_guard_events_total[$__range]))"),
        ]},
        {"title": "Blocked tool calls by tool", "unit": "short", "targets": [
            ("{{tool}}", 'sum by (tool) (max_over_time(copilot_tool_calls_total{status="blocked"}[5m]))'),
        ]},
        {"title": "Token Budget hits / GATE bypass attempts", "unit": "short", "kind": "stat", "targets": [
            ("budget", 'sum(max_over_time(copilot_guard_events_total{component="budget"}[$__range]))'),
            ("gate bypass blocked", 'sum(max_over_time(copilot_guard_events_total{component="gate"}[$__range]))'),
        ]},
    ]),
]


def panel(spec: dict[str, Any], panel_id: int, x: int, y: int, width: int) -> dict[str, Any]:
    kind = spec.get("kind", "timeseries")
    return {
        "id": panel_id, "type": kind, "title": spec["title"], "datasource": PROM,
        "gridPos": {"h": 8, "w": width, "x": x, "y": y},
        "fieldConfig": {"defaults": {"unit": spec["unit"]}, "overrides": []},
        "options": {"legend": {"displayMode": "list", "placement": "bottom"}} if kind == "timeseries" else {},
        "targets": [{"refId": chr(65 + i), "expr": expr, "legendFormat": legend, "datasource": PROM}
                    for i, (legend, expr) in enumerate(spec["targets"])],
    }


def build() -> dict[str, Any]:
    panels, y, next_id = [], 0, 1
    for title, specs in ROWS:
        panels.append({"id": next_id, "type": "row", "title": title, "collapsed": False,
                       "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": []})
        next_id, y = next_id + 1, y + 1
        width = 24 // len(specs)
        for i, spec in enumerate(specs):
            panels.append(panel(spec, next_id, i * width, y, width))
            next_id += 1
        y += 8
    return {
        "uid": "phase-agent", "title": "Phase Agent: качество и эксплуатация",
        "tags": ["eai", "adr-004"], "timezone": "browser", "schemaVersion": 39, "version": 1,
        "refresh": "30s", "time": {"from": "now-6h", "to": "now"},
        "templating": {"list": []}, "annotations": {"list": []}, "panels": panels,
    }


def render() -> str:
    return json.dumps(build(), indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        if not OUT.is_file() or OUT.read_text(encoding="utf-8") != render():
            print(f"{OUT} is out of date (run `make dashboard`)")
            return 1
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(render(), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
