"""Contract tests: code using the team library is checked against its contracts snapshot (stub `corelib`)."""

from pathlib import Path

import pytest

from gate_plugin.api_check import ApiChecker, load_contracts


@pytest.fixture
def checker():
    return ApiChecker(load_contracts())


def test_shipped_stub_contracts():
    contracts = load_contracts()
    assert contracts.package == "corelib" and "Pipeline" in contracts.modules["corelib.pipeline"]


def test_code_using_contracts_passes(checker):
    source = (Path(__file__).parent / "fixtures" / "uses_corelib.py").read_text()
    assert checker.check_source(source) == []


@pytest.mark.parametrize(("source", "symbol"), [
    ("from corelib.pipeline import Pipeline, MagicPipeline", "corelib.pipeline.MagicPipeline"),
    ("from corelib.autofix import fix_all", "corelib.autofix.fix_all"),
    ("import corelib.quantize", "corelib.quantize"),
    ("import corelib\ncorelib.pipeline.SuperPipeline()", "corelib.pipeline.SuperPipeline"),
    ("from corelib import metrics\nmetrics.FancyMetric()", "corelib.metrics.FancyMetric"),
])
def test_unknown_api_reported(checker, source, symbol):
    assert [v.symbol for v in checker.check_source(source)] == [symbol]


def test_other_imports_ignored(checker):
    assert checker.check_source("import numpy\nfrom omegaconf import DictConfig\n") == []


def test_check_files_reads_only_python(checker, tmp_path):
    (tmp_path / "a.py").write_text("from corelib.io import Nope\n")
    (tmp_path / "b.md").write_text("from corelib.io import Nope\n")
    found = checker.check_files(["a.py", "b.md", "missing.py"], tmp_path)
    assert [(v.path, v.line) for v in found] == [("a.py", 1)]


def test_contracts_file_is_configurable(tmp_path):
    path = tmp_path / "contracts.json"
    path.write_text('{"package": "teamlib", "modules": {"teamlib.api": ["run"]}}')
    checker = ApiChecker(load_contracts(path))
    assert checker.check_source("from teamlib.api import run") == []
    assert [v.symbol for v in checker.check_source("from teamlib.api import walk")] == ["teamlib.api.walk"]
