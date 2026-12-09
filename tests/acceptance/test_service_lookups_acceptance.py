"""Acceptance tests: the services find an email or a case in one place, and check NUL once.

Each test names the rule of the step's contract it checks (rule 4 to rule 6).

rule 4: no service looks a row up with `session.get(...)`, compares it to `None` and raises
`NotFoundError` by hand, except the shared lookups: the pattern is in at most two functions
(one for emails and one for cases, or one for both), all in one module.
rule 5: each lookup keeps its row lock: a decision locks the email for update, so a second
decision on it waits; a flag takes a key-share lock, which a plain read and another flag pass
but a link to the case (`FOR UPDATE`) waits for; reads lock nothing. Two real PostgreSQL
sessions, through the service functions.
rule 6: the NUL character is written once in the services and the API, so it is checked in one
place; the 422 messages stay word for word.
"""

import ast
import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, text
from sqlalchemy.orm import Session

from factories import (
    ROOT,
    api_settings,
    backend_pid,
    bearer,
    email,
    seed_case,
    seed_email,
    wait_until_blocked_by,
)
from mca_intake.api.app import create_app
from mca_intake.config import get_settings
from mca_intake.db.models import Case, CaseFlag, Event, InboundItemRecord
from mca_intake.domain import Role
from mca_intake.services.cases import get_case_detail
from mca_intake.services.decisions import (
    DecisionIn,
    DecisionOut,
    FlagIn,
    create_flag,
    record_decision,
)
from mca_intake.services.inbound import get_inbound

SERVICES = ROOT / "src" / "mca_intake" / "services"
NUL_MESSAGE = "Value error, must not contain NUL (U+0000) characters"
NUL_EMAIL_MESSAGE = "Value error, text fields must not contain NUL (U+0000) characters"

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


# --- rule 5: the row locks of the lookups --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Committed:
    """Rows committed for real, so a second session sees them; removed after the test."""

    engine: Engine
    case_id: uuid.UUID
    item_id: uuid.UUID
    other_item_id: uuid.UUID


@pytest.fixture
def committed(migrated_engine: Engine) -> Iterator[Committed]:
    with Session(migrated_engine) as setup:
        case_id = seed_case(setup)
        rows = Committed(migrated_engine, case_id, seed_email(setup), seed_email(setup))
    yield rows
    items = [rows.item_id, rows.other_item_id]
    with migrated_engine.begin() as conn:
        conn.execute(delete(CaseFlag).where(CaseFlag.inbound_item_id.in_(items)))
        conn.execute(
            delete(Event).where(Event.payload["inbound_item_id"].astext.in_(map(str, items)))
        )
        conn.execute(delete(InboundItemRecord).where(InboundItemRecord.id.in_(items)))
        conn.execute(delete(Case).where(Case.id == case_id))


def _no_waiting(session: Session) -> Session:
    """`session` in a transaction that fails instead of waiting a second for a row lock."""
    session.execute(text("SET LOCAL lock_timeout = '1s'"))
    return session


def _in_thread(
    engine: Engine, call: "Callable[[Session], DecisionOut]"
) -> tuple[threading.Thread, list[int], list[DecisionOut]]:
    """Run `call` in its own session and thread and commit; its backend pid and result are kept."""
    pids: list[int] = []
    results: list[DecisionOut] = []

    def run() -> None:
        with Session(engine) as other:
            pids.append(backend_pid(other))
            results.append(call(other))
            other.commit()

    thread = threading.Thread(target=run)
    thread.start()
    return thread, pids, results


NOISE = DecisionIn(kind="noise", reason="out of office")


@pytest.mark.db
def test_rule5_second_decision_on_one_email_waits_for_the_first(committed: Committed) -> None:
    with Session(committed.engine) as first:
        record_decision(first, committed.item_id, NOISE, actor=Role.HUMAN)
        thread, pids, results = _in_thread(
            committed.engine,
            lambda s: record_decision(s, committed.item_id, NOISE, actor=Role.HUMAN),
        )
        wait_until_blocked_by(
            committed.engine, backend_pid(first), pids, what="the second decision"
        )
        first.commit()
    thread.join(timeout=10)

    assert [(r.kind, r.duplicate) for r in results] == [("noise", True)]


@pytest.mark.db
def test_rule5_reading_an_email_does_not_wait_for_its_decision(committed: Committed) -> None:
    with Session(committed.engine) as deciding, Session(committed.engine) as reading:
        record_decision(deciding, committed.item_id, NOISE, actor=Role.HUMAN)

        found = get_inbound(_no_waiting(reading), committed.item_id)

    assert (found.id, found.classification) == (committed.item_id, None)


@pytest.mark.db
def test_rule5_flag_on_a_case_does_not_block_reading_it(committed: Committed) -> None:
    flag = FlagIn(case_id=committed.case_id, kind="missing_statement", severity="soft")
    with Session(committed.engine) as flagging, Session(committed.engine) as reading:
        create_flag(flagging, flag, actor=Role.HUMAN)

        detail = get_case_detail(_no_waiting(reading), committed.case_id)

    assert (detail.case_id, detail.flags) == (committed.case_id, [])


@pytest.mark.db
def test_rule5_flag_on_a_case_does_not_block_another_flag_on_it(committed: Committed) -> None:
    first = FlagIn(case_id=committed.case_id, kind="missing_statement", severity="soft")
    second = FlagIn(case_id=committed.case_id, kind="company_mismatch", severity="soft")
    with Session(committed.engine) as flagging, Session(committed.engine) as other:
        create_flag(flagging, first, actor=Role.HUMAN)

        result = create_flag(_no_waiting(other), second, actor=Role.HUMAN)

    assert (result.case_id, result.kind, result.duplicate) == (
        committed.case_id,
        "company_mismatch",
        False,
    )


@pytest.mark.db
def test_rule5_flag_on_a_case_blocks_a_link_to_it_until_commit(committed: Committed) -> None:
    flag = FlagIn(case_id=committed.case_id, kind="missing_statement", severity="soft")
    link = DecisionIn(kind="link", case_id=committed.case_id)
    with Session(committed.engine) as flagging:
        create_flag(flagging, flag, actor=Role.HUMAN)
        thread, pids, results = _in_thread(
            committed.engine,
            lambda s: record_decision(s, committed.other_item_id, link, actor=Role.HUMAN),
        )
        wait_until_blocked_by(committed.engine, backend_pid(flagging), pids, what="the link")
        flagging.commit()
    thread.join(timeout=10)

    assert [(r.kind, r.case_id, r.duplicate) for r in results] == [
        ("link", committed.case_id, False)
    ]


# --- rule 6: one NUL check, the same messages ----------------------------------------------------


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


@pytest.fixture
def plain_client() -> Iterator[TestClient]:
    """The API with the known role keys; the requests here are refused before the database."""
    app = create_app()
    app.dependency_overrides[get_settings] = api_settings
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("body", "field"),
    [
        pytest.param({"kind": "noise", "reason": "a\x00b"}, "reason", id="reason"),
        pytest.param(
            {"kind": "new_case", "company": "Deli\x00 Corp", "confidence": 0.99},
            "company",
            id="company",
        ),
        pytest.param(
            {"kind": "flag", "flag_kind": "x\x00", "classification": "reply"},
            "flag_kind",
            id="flag_kind",
        ),
    ],
)
def test_rule6_nul_in_a_decision_field_keeps_its_message(
    plain_client: TestClient, body: dict[str, object], field: str
) -> None:
    response = plain_client.post(
        f"/inbound/{uuid.uuid4()}/decision", json=body, headers=bearer(Role.AGENT)
    )

    assert response.status_code == 422
    assert [(e["loc"], e["msg"]) for e in response.json()["detail"]] == [
        (["body", field], NUL_MESSAGE)
    ]


def test_rule6_nul_in_a_flag_keeps_its_message(plain_client: TestClient) -> None:
    body = {"case_id": str(uuid.uuid4()), "kind": "x\x00", "severity": "soft", "reason": "y\x00"}

    response = plain_client.post("/flags", json=body, headers=bearer(Role.AGENT))

    assert response.status_code == 422
    assert [(e["loc"], e["msg"]) for e in response.json()["detail"]] == [
        (["body", "kind"], NUL_MESSAGE),
        (["body", "reason"], NUL_MESSAGE),
    ]


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"subject": "Deli\x00 Corp"}, id="subject"),
        pytest.param({"headers": [["X-Note", "a\x00b"]]}, id="header"),
    ],
)
def test_rule6_nul_in_an_inbound_email_keeps_its_message(
    plain_client: TestClient, fields: dict[str, object]
) -> None:
    response = plain_client.post("/inbound", json=email(**fields), headers=bearer(Role.FILTER))

    assert response.status_code == 422
    assert [(e["loc"], e["msg"]) for e in response.json()["detail"]] == [
        (["body"], NUL_EMAIL_MESSAGE)
    ]
