"""Tolerance Judge: the accuracy verdict is computed here, never by the LLM.

Input is the strict subagent report `{"ok": bool, "summary": str, "diffs": [...]}`. Anything that does not
match the schema is a refusal, not a pass.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

# Reference = the accepted baseline, candidate = the new implementation, target = the delivered artifact.
PAIRS = ("reference-candidate", "candidate-target", "reference-target")

REPORT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ok", "summary", "diffs"],
    "properties": {
        "ok": {"type": "boolean"},
        "summary": {"type": "string"},
        "diffs": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["pair", "metric", "value"],
                "properties": {
                    "pair": {"enum": list(PAIRS)},
                    "metric": {"type": "string", "minLength": 1},
                    "value": {"type": "number", "minimum": 0},
                    "check": {"type": "string"},
                },
            },
        },
    },
}

VERDICT_WITHIN = "within"
VERDICT_OUT = "out_of_tolerance"
VERDICT_INVALID = "invalid"


@dataclass(frozen=True)
class DiffVerdict:
    pair: str
    metric: str
    value: float
    threshold: float
    check: str
    within: bool


@dataclass(frozen=True)
class Judgement:
    verdict: str
    errors: list[str] = field(default_factory=list)
    diffs: list[DiffVerdict] = field(default_factory=list)
    claimed_ok: bool | None = None

    @property
    def ok(self) -> bool:
        return self.verdict == VERDICT_WITHIN

    @property
    def claim_mismatch(self) -> bool:
        """The subagent said ok, but the numbers say otherwise (or vice versa)."""
        return self.claimed_ok is not None and self.verdict != VERDICT_INVALID and self.claimed_ok != self.ok

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "ok": self.ok,
            "claim_mismatch": self.claim_mismatch,
            "errors": self.errors,
            "diffs": [d.__dict__ for d in self.diffs],
        }


def validate_report(report: Any) -> list[str]:
    """Strict structural check of the subagent report (mirrors REPORT_SCHEMA without a jsonschema dependency)."""
    if not isinstance(report, dict):
        return ["report must be a JSON object"]
    errors = []
    keys = set(report)
    if missing := {"ok", "summary", "diffs"} - keys:
        errors.append(f"missing keys: {sorted(missing)}")
    if extra := keys - {"ok", "summary", "diffs"}:
        errors.append(f"unexpected keys: {sorted(extra)}")
    if "ok" in report and not isinstance(report["ok"], bool):
        errors.append("ok must be boolean")
    if "summary" in report and not isinstance(report["summary"], str):
        errors.append("summary must be a string")
    diffs = report.get("diffs")
    if "diffs" in report and (not isinstance(diffs, list) or not diffs):
        errors.append("diffs must be a non-empty array")
        return errors
    for i, diff in enumerate(diffs or []):
        where = f"diffs[{i}]"
        if not isinstance(diff, dict):
            errors.append(f"{where} must be an object")
            continue
        if missing := {"pair", "metric", "value"} - set(diff):
            errors.append(f"{where} missing keys: {sorted(missing)}")
        if extra := set(diff) - {"pair", "metric", "value", "check"}:
            errors.append(f"{where} unexpected keys: {sorted(extra)}")
        if "pair" in diff and diff["pair"] not in PAIRS:
            errors.append(f"{where}.pair must be one of {list(PAIRS)}")
        if "metric" in diff and (not isinstance(diff["metric"], str) or not diff["metric"]):
            errors.append(f"{where}.metric must be a non-empty string")
        if "check" in diff and not isinstance(diff["check"], str):
            errors.append(f"{where}.check must be a string")
        value = diff.get("value")
        if "value" in diff and (
            isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0
        ):
            errors.append(f"{where}.value must be a finite non-negative number")
    return errors


def parse_report(raw: str | Mapping[str, Any]) -> tuple[Any, list[str]]:
    if isinstance(raw, Mapping):
        return dict(raw), []
    if not isinstance(raw, str):
        return None, ["report must be a JSON string or object"]
    try:
        return json.loads(raw), []
    except json.JSONDecodeError as exc:
        return None, [f"invalid JSON: {exc.msg}"]


def judge(raw: str | Mapping[str, Any], tolerances: Mapping[str, float]) -> Judgement:
    report, errors = parse_report(raw)
    errors = errors or validate_report(report)
    if errors:
        return Judgement(VERDICT_INVALID, errors=errors)
    verdicts = []
    for diff in report["diffs"]:
        threshold = float(tolerances[diff["pair"]])
        value = float(diff["value"])
        verdicts.append(DiffVerdict(diff["pair"], diff["metric"], value, threshold, diff.get("check", ""),
                                    value <= threshold))
    verdict = VERDICT_WITHIN if all(v.within for v in verdicts) else VERDICT_OUT
    return Judgement(verdict, diffs=verdicts, claimed_ok=report["ok"])
