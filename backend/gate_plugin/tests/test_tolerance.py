import json

import jsonschema
import pytest

from gate_plugin.settings import DEFAULT_TOLERANCES
from gate_plugin.tolerance import REPORT_SCHEMA, VERDICT_INVALID, VERDICT_OUT, VERDICT_WITHIN, judge, validate_report


def report(*diffs, ok=True):
    return json.dumps({"ok": ok, "summary": "s", "diffs": [
        {"pair": p, "metric": "max_abs", "value": v, "check": "smoke"} for p, v in diffs]})


@pytest.mark.parametrize(("pair", "value", "expected"), [
    ("reference-candidate", 1e-4, VERDICT_WITHIN),
    ("reference-candidate", 1.0001e-4, VERDICT_OUT),
    ("reference-candidate", 0.0, VERDICT_WITHIN),
    ("candidate-target", 1e-2, VERDICT_WITHIN),
    ("candidate-target", 1.01e-2, VERDICT_OUT),
    ("reference-target", 9.99e-3, VERDICT_WITHIN),
    ("reference-target", 0.5, VERDICT_OUT),
])
def test_boundaries(pair, value, expected):
    assert judge(report((pair, value)), DEFAULT_TOLERANCES).verdict == expected


def test_any_pair_out_fails_whole_report():
    j = judge(report(("reference-candidate", 1e-6), ("candidate-target", 0.2)), DEFAULT_TOLERANCES)
    assert j.verdict == VERDICT_OUT
    assert [d.within for d in j.diffs] == [True, False]


def test_claimed_ok_does_not_override_numbers():
    j = judge(report(("candidate-target", 0.5), ok=True), DEFAULT_TOLERANCES)
    assert j.verdict == VERDICT_OUT
    assert j.claim_mismatch


RC = {"pair": "reference-candidate", "metric": "m"}


@pytest.mark.parametrize("raw", [
    "not json",
    "{\"ok\": true}",
    "[]",
    json.dumps({"ok": "yes", "summary": "", "diffs": [{**RC, "value": 0}]}),
    json.dumps({"ok": True, "summary": "", "diffs": []}),
    json.dumps({"ok": True, "summary": "", "diffs": [{"pair": "reference-other", "metric": "m", "value": 0}]}),
    json.dumps({"ok": True, "summary": "", "diffs": [{**RC, "value": "1e-5"}]}),
    json.dumps({"ok": True, "summary": "", "diffs": [{**RC, "value": -1}]}),
    json.dumps({"ok": True, "summary": "", "diffs": [{**RC, "value": True}]}),
    json.dumps({"ok": True, "summary": "", "diffs": [{**RC, "value": 0}], "x": 1}),
    '{"ok": true, "summary": "", "diffs": [{"pair": "reference-candidate", "metric": "m", "value": NaN}]}',
])
def test_invalid_report_is_refusal(raw):
    j = judge(raw, DEFAULT_TOLERANCES)
    assert j.verdict == VERDICT_INVALID
    assert not j.ok and j.errors


def test_validator_agrees_with_json_schema():
    good = json.loads(report(("reference-candidate", 1e-5)))
    jsonschema.validate(good, REPORT_SCHEMA)
    assert validate_report(good) == []
    bad = {"ok": True, "summary": "", "diffs": [{"pair": "x", "metric": "", "value": -1}]}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, REPORT_SCHEMA)
    assert validate_report(bad)
