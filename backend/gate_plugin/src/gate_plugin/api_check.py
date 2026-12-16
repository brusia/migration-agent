"""API Check (`pre_verify`): calls into the team library in changed files must exist in its published contracts.

Contracts are a JSON snapshot `{"package": <root module>, "modules": {module: [names]}}`. The shipped
`data/library_contracts.json` describes a stub library `corelib`; a real deployment points
`api_check.contracts_file` at the snapshot of its own library.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

CONTRACTS_FILE = Path(__file__).with_name("data") / "library_contracts.json"


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    symbol: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.symbol} is not in the library contracts"


@dataclass(frozen=True)
class Contracts:
    package: str
    modules: Mapping[str, set[str]]


def load_contracts(path: Path | None = None) -> Contracts:
    data = json.loads((path or CONTRACTS_FILE).read_text(encoding="utf-8"))
    return Contracts(str(data["package"]), {module: set(names) for module, names in data["modules"].items()})


class ApiChecker:
    def __init__(self, contracts: Contracts) -> None:
        self.package = contracts.package
        self.contracts = contracts.modules

    def _known_module(self, module: str) -> bool:
        return module in self.contracts or any(m.startswith(module + ".") for m in self.contracts)

    def check_source(self, source: str, path: str = "<string>") -> list[Violation]:
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return []
        violations: list[Violation] = []
        module_aliases: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module.split(".")[0] != self.package:
                    continue
                for alias in node.names:
                    full = f"{node.module}.{alias.name}"
                    if alias.name in self.contracts.get(node.module, set()):
                        continue
                    if self._known_module(full):
                        module_aliases[alias.asname or alias.name] = full
                        continue
                    violations.append(Violation(path, node.lineno, full))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] != self.package:
                        continue
                    if alias.name != self.package and not self._known_module(alias.name):
                        violations.append(Violation(path, node.lineno, alias.name))
                    elif alias.asname:
                        module_aliases[alias.asname] = alias.name
                    else:
                        module_aliases[self.package] = self.package
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                dotted = _dotted(node)
                if not dotted:
                    continue
                head, _, tail = dotted.partition(".")
                if head not in module_aliases or not tail:
                    continue
                violations += self._check_attribute(module_aliases[head], tail, path, node.lineno)
        return sorted(set(violations), key=lambda v: (v.path, v.line, v.symbol))

    def _check_attribute(self, module: str, tail: str, path: str, line: int) -> list[Violation]:
        parts = tail.split(".")
        current = module
        for i, part in enumerate(parts):
            candidate = f"{current}.{part}"
            if part in self.contracts.get(current, set()):
                return []
            if self._known_module(candidate):
                current = candidate
                continue
            if i == 0 or part[:1].isupper() or current in self.contracts:
                return [Violation(path, line, candidate)]
            return []
        return []

    def check_files(self, paths: Iterable[str], repo_root: Path) -> list[Violation]:
        violations: list[Violation] = []
        for raw in paths:
            path = Path(raw) if Path(raw).is_absolute() else repo_root / raw
            if path.suffix != ".py" or not path.is_file():
                continue
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            violations += self.check_source(source, str(raw))
        return violations


def _dotted(node: ast.AST) -> str:
    names = []
    while isinstance(node, ast.Attribute):
        names.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    names.append(node.id)
    return ".".join(reversed(names))


def nudge_message(violations: list[Violation]) -> str:
    listed = "\n".join(f"- {v}" for v in violations[:20])
    return (
        "API Check (gate_plugin): the changed code uses names that are not in the library contracts. "
        "Do not invent library API. Re-read the library documentation, fix these calls, "
        "or ask the engineer if the API is really missing:\n" + listed
    )


def escalation_message(violations: list[Violation]) -> str:
    listed = "\n".join(f"- {v}" for v in violations[:20])
    return (
        "API Check (gate_plugin): the retry limit is reached and these calls are still not in the library "
        "contracts. Stop and report them to the engineer in your answer; do not claim the code is done:\n" + listed
    )
