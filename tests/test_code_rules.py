"""Source guards of the services (spec #62): rules that read the code itself.

rule 4: no service looks a row up with `session.get(...)`, compares it to `None` and raises
`NotFoundError` by hand, except the shared lookups: the pattern is in at most two functions,
all in one module. rule 6: the NUL character is written once in the services and the API.
The nightly mutation run skips this file: it rewrites `src/`, which these tests read.
"""

import ast
from pathlib import Path

import pytest

from factories import ROOT

SERVICES = ROOT / "src" / "mca_intake" / "services"


# --- rule 4: one lookup or 404 -----------------------------------------------------------------


def _is_session_get(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "session"
    )


def _looked_up_names(function: ast.AST) -> set[str]:
    """Names bound to the result of a `session.get(...)` in `function`."""
    names: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Assign) and _is_session_get(node.value):
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        if isinstance(node, ast.NamedExpr) and _is_session_get(node.value):
            names.add(node.target.id)
    return names


def _is_looked_up(node: ast.AST, names: set[str]) -> bool:
    if isinstance(node, ast.NamedExpr):
        return _is_session_get(node.value)
    return _is_session_get(node) or (isinstance(node, ast.Name) and node.id in names)


def _is_none_check(node: ast.AST, names: set[str]) -> bool:
    if isinstance(node, ast.Compare):
        to_none = any(isinstance(c, ast.Constant) and c.value is None for c in node.comparators)
        return to_none and _is_looked_up(node.left, names)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _is_looked_up(node.operand, names)
    return False


def _checks_for_none(function: ast.AST) -> bool:
    """Whether `function` compares a `session.get(...)` result to `None` or negates it."""
    names = _looked_up_names(function)
    return any(_is_none_check(node, names) for node in ast.walk(function))


def _raises_not_found(function: ast.AST) -> bool:
    for node in ast.walk(function):
        if isinstance(node, ast.Raise) and node.exc is not None:
            raised = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            if isinstance(raised, ast.Name) and raised.id == "NotFoundError":
                return True
    return False


def lookups_or_404(source: str) -> list[str]:
    """Functions of `source` that look a row up with `session.get` and raise `NotFoundError`."""
    return [
        node.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and _checks_for_none(node)
        and _raises_not_found(node)
    ]


def _service_lookups() -> dict[str, list[str]]:
    found = {
        path.name: lookups_or_404(path.read_text(encoding="utf-8"))
        for path in SERVICES.glob("*.py")
    }
    return {name: functions for name, functions in found.items() if functions}


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            "def f(session, i):\n"
            "    item = session.get(Item, i)\n"
            "    if item is None:\n"
            "        raise NotFoundError('inbound item not found')\n",
            id="assigned",
        ),
        pytest.param(
            "def f(session, i):\n"
            "    if i is not None and session.get(Case, i, with_for_update=True) is None:\n"
            "        raise NotFoundError('case not found')\n",
            id="inline",
        ),
        pytest.param(
            "def f(session, i):\n"
            "    if not (case := session.get(Case, i)):\n"
            "        raise NotFoundError('case not found')\n"
            "    return case\n",
            id="walrus-negated",
        ),
    ],
)
def test_rule4_guard_finds_a_hand_written_lookup(source: str) -> None:
    assert lookups_or_404(source) == ["f"]


def test_rule4_guard_ignores_a_lookup_without_not_found() -> None:
    source = "def f(session, i):\n    flag = session.get(Flag, i)\n    return flag is None\n"

    assert lookups_or_404(source) == []


def test_rule4_services_look_rows_up_or_404_in_one_place() -> None:
    lookups = _service_lookups()

    assert len(lookups) <= 1, lookups
    assert sum(len(functions) for functions in lookups.values()) <= 2, lookups


# --- rule 6: one NUL check ----------------------------------------------------


def _nul_literals(path: Path) -> list[str]:
    """Where `path` writes a string holding the NUL character, as `file:line`."""
    return [
        f"{path.parent.name}/{path.name}:{node.lineno}"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "\x00" in node.value
    ]


def test_rule6_services_and_api_write_the_nul_check_once() -> None:
    package = ROOT / "src" / "mca_intake"
    paths = sorted([*(package / "services").glob("*.py"), *(package / "api").glob("*.py")])

    found = [place for path in paths for place in _nul_literals(path)]

    assert len(found) == 1, found
