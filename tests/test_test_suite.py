"""The test suite itself: pairwise cases come from `covertable`, helpers are defined once."""

import ast
import re
import tomllib
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
# The exam lane's fixture data and generator scripts are not test modules.
FIXTURES = TESTS / "fixtures"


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


# New tests go to the module's test file: `tests/acceptance/` holds only these files, and they
# leave it when their module is changed for a feature.
ACCEPTANCE_FILES = frozenset(
    {
        "test_attached_emails_acceptance.py",
        "test_auth_acceptance.py",
        "test_blob_storage_acceptance.py",
        "test_case_detail_acceptance.py",
        "test_decisions_acceptance.py",
        "test_domain_acceptance.py",
        "test_flags_acceptance.py",
        "test_inbound_blob_check_acceptance.py",
        "test_noise_signals_acceptance.py",
        "test_noise_table_acceptance.py",
        "test_quarantine_acceptance.py",
        "test_rerun_noise_acceptance.py",
        "test_service_lookups_acceptance.py",
        "test_services_acceptance.py",
        "test_signature_images_acceptance.py",
    }
)


def test_rule3_no_new_file_in_tests_acceptance() -> None:
    folder = ROOT / "tests" / "acceptance"
    present = {
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*.py")
        if "__pycache__" not in path.parts
    }
    assert present <= ACCEPTANCE_FILES, sorted(present - ACCEPTANCE_FILES)


# A test is named after spec rules by the id tokens that follow `test_`: `rule3` and `r3`
# (rule 3), a lettered rule id such as `n1` or `n4a` (rule N1, N4a); a merged test carries all
# of them (`test_n1_n2_n5_...`, `test_rule3_rule4_...`). A method of a `TestRule3...` class
# without its own ids is named after rule 3. The id is "3" for a numbered rule and the
# lowercase id for a lettered one.
RULE_ID_TOKEN = re.compile(r"(?:rule|r)(\d+[a-z]?)|([a-z]\d+[a-z]?)")
RULE_CLASS_NAME = re.compile(r"TestRule(\d+)")
# The rule ids each test file under `tests/` names on `main`; a test file may not drop one.
RULE_IDS_BY_FILE: dict[str, tuple[str, ...]] = {
    "acceptance/test_attached_emails_acceptance.py": ("7", "8", "9"),
    "acceptance/test_auth_acceptance.py": (
        "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "13"
    ),
    "acceptance/test_blob_storage_acceptance.py": ("7", "8", "9", "10", "11", "12", "13"),
    "acceptance/test_case_detail_acceptance.py": (
        "c1", "c2", "c3", "c4", "c5", "c6", "c7", "c8", "c9"
    ),
    "acceptance/test_decisions_acceptance.py": (
        "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11",
        "d1", "f1", "f2", "f3", "f4", "l1", "l2", "l3", "l4", "l5",
        "n1", "n2", "n3", "n4", "n5", "s1", "z1", "z2", "z3",
    ),
    "acceptance/test_domain_acceptance.py": ("1", "2", "3", "4", "5", "7", "8"),
    "acceptance/test_flags_acceptance.py": ("b1", "b2", "b3", "b4", "b5", "b6"),
    "acceptance/test_inbound_blob_check_acceptance.py": ("10", "11", "12", "13"),
    "acceptance/test_noise_signals_acceptance.py": ("1", "2", "3", "4", "5", "6"),
    "acceptance/test_quarantine_acceptance.py": (
        "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13"
    ),
    "acceptance/test_rerun_noise_acceptance.py": ("1", "2", "3", "4"),
    "acceptance/test_services_acceptance.py": ("1", "2", "3", "4", "5", "6", "7", "8", "9"),
    "acceptance/test_signature_images_acceptance.py": ("5", "6"),
    "test_check_spec.py": ("1", "2", "3", "4"),
    "test_core_filter.py": (
        "a1", "f1", "f2", "f3", "f4", "f5", "n1", "n2", "n3", "n4", "n5", "n6",
        "p1", "p2", "z1", "z2", "z3",
    ),
    "test_docs.py": ("1", "2", "3", "4", "5", "6", "7"),
    "test_filter_cases.py": ("k1", "k2", "k3", "k4", "k5", "p1", "p2", "p3"),
    "test_filter_delivery_reports.py": ("n4", "n4a", "n4b", "n4c"),
    "test_test_suite.py": ("1", "3", "4"),
}  # fmt: skip


def _rule_ids(test_name: str, class_rule: str | None) -> set[str]:
    if not test_name.startswith("test_"):
        return set()
    ids: set[str] = set()
    for token in test_name.removeprefix("test_").split("_"):
        match = RULE_ID_TOKEN.fullmatch(token)
        if not match:
            break
        ids.add(match.group(1) or match.group(2))
    if not ids and class_rule is not None:
        ids.add(class_rule)
    return ids


def _rule_ids_in_source(source: str) -> set[str]:
    ids: set[str] = set()
    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            ids |= _rule_ids(node.name, None)
        elif isinstance(node, ast.ClassDef):
            class_match = RULE_CLASS_NAME.match(node.name)
            class_rule = class_match.group(1) if class_match else None
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    ids |= _rule_ids(item.name, class_rule)
    return ids


def _rule_ids_in(path: Path) -> set[str]:
    return _rule_ids_in_source(path.read_text(encoding="utf-8"))


def _rule_ids_lost() -> list[str]:
    problems: list[str] = []
    for name, expected in sorted(RULE_IDS_BY_FILE.items()):
        path = TESTS / name
        if not path.is_file():
            problems.append(f"tests/{name}: file is missing; a file with rule tests must stay")
            continue
        lost = sorted(set(expected) - _rule_ids_in(path))
        if lost:
            problems.append(f"tests/{name}: no test is named after rule(s) {lost}")
    return problems


def test_rule4_rule_id_mapping_is_not_empty() -> None:
    assert len(RULE_IDS_BY_FILE) > 0


MERGED_TESTS_SOURCE = """
def test_n1_n2_n5_new_case_is_created() -> None: ...
def test_rule3_rule4_closed_case_gives_409() -> None: ...
def test_r6_r7_reply_links_by_thread() -> None: ...
def test_rule9_bucket_s3_after_a_word_is_not_an_id() -> None: ...
def helper_r8_is_not_a_test() -> None: ...
class TestRule5Events:
    def test_event_is_recorded(self) -> None: ...
    def test_z1_z2_own_ids_win_over_the_class(self) -> None: ...
"""


def test_rule4_merged_test_names_count_every_leading_rule_id() -> None:
    assert _rule_ids_in_source(MERGED_TESTS_SOURCE) == {
        "n1", "n2", "n5", "3", "4", "6", "7", "9", "5", "z1", "z2"
    }  # fmt: skip


def test_rule4_every_rule_keeps_a_test_named_after_it() -> None:
    assert _rule_ids_lost() == []
