"""The test suite itself: pairwise cases come from `covertable`, helpers are defined once."""

import ast
import re
import tomllib
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
# The exam lane's fixture data and generator scripts are not test modules.
FIXTURES = TESTS / "fixtures"
WRITING_TESTS_SKILL = ROOT / ".claude" / "skills" / "writing-tests" / "SKILL.md"


def _pyproject() -> dict[str, Any]:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _test_modules() -> list[Path]:
    return sorted(path for path in TESTS.rglob("*.py") if FIXTURES not in path.parents)


def _requirement_name(requirement: str) -> str:
    match = re.match(r"[A-Za-z0-9_.-]+", requirement.strip())
    return match.group(0).lower() if match else ""


def _mypy_override_modules_ignoring_imports() -> set[str]:
    modules: set[str] = set()
    for entry in _pyproject()["tool"]["mypy"].get("overrides", []):
        if entry.get("ignore_missing_imports") is not True:
            continue
        module = entry.get("module", [])
        modules.update([module] if isinstance(module, str) else module)
    return modules


def _covertable_imports_with_type_ignore() -> list[str]:
    problems: list[str] = []
    for path in _test_modules():
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            if not any(name.split(".")[0] == "covertable" for name in names):
                continue
            span = lines[node.lineno - 1 : node.end_lineno]
            if any("type: ignore" in line for line in span):
                problems.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    return problems


def _helper_names_defined_in_several_files() -> dict[str, list[str]]:
    files_by_name: dict[str, list[str]] = defaultdict(list)
    for path in _test_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if not node.name.startswith("test_"):
                files_by_name[node.name].append(str(path.relative_to(ROOT)))
    return {name: files for name, files in sorted(files_by_name.items()) if len(files) > 1}


def _skill_text() -> str:
    return " ".join(WRITING_TESTS_SKILL.read_text(encoding="utf-8").split()).lower()


def test_rule1_covertable_is_a_dev_dependency() -> None:
    dev = _pyproject()["project"]["optional-dependencies"]["dev"]
    assert "covertable" in [_requirement_name(requirement) for requirement in dev]


def test_rule1_mypy_override_ignores_missing_covertable_types() -> None:
    modules = _mypy_override_modules_ignoring_imports()
    assert modules & {"covertable", "covertable.*"}, f"mypy overrides: {sorted(modules)}"


def test_rule1_no_type_ignore_on_a_covertable_import() -> None:
    assert _covertable_imports_with_type_ignore() == []


def test_rule4_no_helper_name_is_defined_in_two_test_files() -> None:
    duplicated = _helper_names_defined_in_several_files()
    assert duplicated == {}, f"{len(duplicated)} names defined in several files: {duplicated}"


@pytest.mark.parametrize(
    "phrase",
    [
        pytest.param("covertable", id="covertable"),
        pytest.param("three or more", id="three-or-more-parameters"),
        pytest.param("boundary value", id="boundary-values"),
        pytest.param("explicit", id="listed-explicitly"),
    ],
)
def test_rule2_writing_tests_skill_states_the_pairwise_rule(phrase: str) -> None:
    assert phrase in _skill_text()
