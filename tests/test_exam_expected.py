"""The `expected.json` format: what it accepts, what it rejects, and run order."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from exam.expected import Expected, known_letters, letters_before, load_expected, run_order

MID = "<a1@mail.gmail.com>"


def _minimal() -> dict[str, Any]:
    """A valid case: the agent opens case A from one email."""
    return {
        "case": "01",
        "title": "t",
        "spec": "s",
        "input": ["01.eml"],
        "decision": {
            "by": "agent",
            "kind": "new_case",
            "case": "A",
            "company": "Acme",
            "min_confidence": 0.8,
        },
        "db": {
            "inbound_items": {"added": [{"message_id_header": MID, "case": "A"}]},
            "cases": {"added": [{"case": "A", "status": "new"}], "changed": []},
            "case_threads": {"added": [{"case": "A", "thread_key": MID}]},
            "documents": {"added": []},
            "case_flags": {"added": []},
            "events": {"added": [{"type": "case_created", "case": "A"}]},
            "outbox": {"added": []},
        },
    }


def _with(path: str, value: object) -> dict[str, Any]:
    """The minimal case with one dotted path set (or removed when value is ...)."""
    data = copy.deepcopy(_minimal())
    *parents, last = path.split(".")
    node = data
    for key in parents:
        node = node[key]
    if value is ...:
        del node[last]
    else:
        node[last] = value
    return data


def _case(name: str, after: list[str], creates: str | None = None) -> Expected:
    data = _with("case", name)
    data["given"] = {"after": after}
    if creates is None:
        data["db"]["cases"]["added"] = []
        data["decision"] = {"by": "filter", "kind": "noise"}
    else:
        data["db"]["cases"]["added"] = [{"case": creates}]
    data["db"]["inbound_items"]["added"] = []
    data["db"]["case_threads"]["added"] = []
    data["db"]["events"]["added"] = []
    return Expected.model_validate(data)


def test_minimal_case_is_valid() -> None:
    expected = Expected.model_validate(_minimal())
    assert expected.created() == {"A"}
    assert expected.used() == {"A"}


def test_load_expected_reads_a_file(tmp_path: Path) -> None:
    path = tmp_path / "expected.json"
    path.write_text(json.dumps(_minimal()), encoding="utf-8")
    assert load_expected(path).case == "01"


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("unknown_field", 1),
        ("db.case_flags", ...),
        ("db.outbox", ...),
        ("db.outbox.added", [{"case": "A", "status": "queued"}]),
        ("db.cases.changed", ...),
        ("input", []),
        ("input", ["sub/01.eml"]),
        ("case", "1"),
        ("decision.kind", "merge"),
        ("decision.min_confidence", 1.5),
        ("decision.min_confidence", -0.1),
        ("decision.min_confidence", None),
        ("decision.case", "a"),
        ("decision.company", None),
        ("db.inbound_items.added", [{"message_id_header": "a1@mail.gmail.com"}]),
        ("db.inbound_items.added", [{"message_id_header": MID, "classification": "spam"}]),
        ("db.inbound_items.added", [{"message_id_header": MID, "references": -1}]),
        ("db.cases.added", [{"case": "A", "status": "open"}]),
        ("db.cases.changed", [{"case": "A", "status": "open"}]),
        ("db.documents.added", [{"case": "A", "filename": "a.pdf", "sha256": "ABC"}]),
        ("db.documents.added", [{"case": "A", "filename": "x/a.pdf", "sha256": "0" * 64}]),
        ("db.case_flags.added", [{"kind": "k", "severity": "red", "created_by": "agent"}]),
        ("db.case_flags.added", [{"kind": "k", "severity": "hard", "created_by": "bot"}]),
        ("db.events.added", [{"type": "case_merged"}]),
        (
            "db.case_flags.added",
            [{"message_id_header": "x", "kind": "k", "severity": "hard", "created_by": "agent"}],
        ),
        ("given", {"after": ["01"]}),
        ("given", {"case_status": {"A": "open"}}),
        (
            "given",
            {
                "outbox": [
                    {
                        "file": "_shared/a.eml",
                        "case": "A",
                        "status": "queued",
                        "message_id_header": MID,
                    }
                ]
            },
        ),
        (
            "given",
            {
                "outbox": [
                    {"file": "a.eml", "case": "A", "status": "sent", "message_id_header": MID}
                ]
            },
        ),
    ],
)
def test_invalid_case_is_rejected(path: str, value: object) -> None:
    with pytest.raises(ValidationError):
        Expected.model_validate(_with(path, value))


@pytest.mark.parametrize(
    "decision",
    [
        {"by": "filter", "kind": "link", "case": "A"},
        {"by": "filter", "kind": "noise", "min_confidence": 0.8},
        {"by": "filter", "kind": "noise", "company": "Acme"},
        {"by": "agent", "kind": "duplicate", "min_confidence": 0.8},
        {"by": "agent", "kind": "link", "company": "Acme", "min_confidence": 0.8},
    ],
)
def test_decision_must_fit_who_decides(decision: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Expected.model_validate(_with("decision", decision))


@pytest.mark.parametrize("kind", ["flag", "noise"])
def test_agent_flag_or_noise_needs_no_case(kind: str) -> None:
    decision = {"by": "agent", "kind": kind, "min_confidence": 0.8}
    assert Expected.model_validate(_with("decision", decision)).decision.case is None


def test_agent_flag_needs_no_min_confidence() -> None:
    decision = {"by": "agent", "kind": "flag", "case": "A"}
    assert Expected.model_validate(_with("decision", decision)).decision.min_confidence is None


def test_agent_noise_needs_min_confidence() -> None:
    with pytest.raises(ValidationError, match="needs min_confidence"):
        Expected.model_validate(_with("decision", {"by": "agent", "kind": "noise"}))


def test_flag_may_name_its_email() -> None:
    flag = {"case": "A", "message_id_header": MID, "kind": "k", "severity": "hard"}
    data = _with("db.case_flags.added", [{**flag, "created_by": "agent"}])
    assert Expected.model_validate(data).db.case_flags.added[0].message_id_header == MID


def test_used_letters_include_given_and_decision() -> None:
    data = _with("given", {"case_status": {"B": "new"}})
    data["decision"]["case"] = "C"
    data["db"]["case_flags"]["added"] = [
        {"case": "D", "kind": "k", "severity": "hard", "created_by": "agent"}
    ]
    assert Expected.model_validate(data).used() == {"A", "B", "C", "D"}


def test_run_order_puts_dependencies_first_once() -> None:
    catalogue = {
        "01": _case("01", [], "A"),
        "02": _case("02", ["01"]),
        "03": _case("03", ["01", "02"]),
    }
    assert run_order(catalogue, "03") == ["01", "02"]
    assert run_order(catalogue, "01") == []


def test_run_order_rejects_a_cycle() -> None:
    catalogue = {"01": _case("01", ["02"]), "02": _case("02", ["01"])}
    with pytest.raises(ValueError, match="cycle"):
        run_order(catalogue, "01")


def test_run_order_rejects_an_unknown_case() -> None:
    with pytest.raises(KeyError):
        run_order({"02": _case("02", ["01"])}, "02")


def test_known_letters_come_from_earlier_cases() -> None:
    catalogue = {
        "01": _case("01", [], "A"),
        "02": _case("02", ["01"], "B"),
        "03": _case("03", []),
    }
    assert known_letters(catalogue, "02") == {"A", "B"}
    assert known_letters(catalogue, "03") == set()


def _empty_db() -> dict[str, Any]:
    return {
        "inbound_items": {"added": []},
        "cases": {"added": [], "changed": []},
        "case_threads": {"added": []},
        "documents": {"added": []},
        "case_flags": {"added": []},
        "events": {"added": []},
        "outbox": {"added": []},
    }


def test_duplicate_with_empty_db_is_valid() -> None:
    data = _with("decision", {"by": "filter", "kind": "duplicate"})
    data["db"] = _empty_db()
    assert Expected.model_validate(data).db.changes() == 0


@pytest.mark.parametrize(
    ("table", "rows"),
    [
        ("inbound_items", [{"message_id_header": MID}]),
        ("events", [{"type": "inbound_received"}]),
        ("outbox", [{"case": "A", "status": "draft"}]),
    ],
)
def test_duplicate_that_writes_is_rejected(table: str, rows: list[dict[str, Any]]) -> None:
    data = _with("decision", {"by": "filter", "kind": "duplicate"})
    data["db"] = _empty_db()
    data["db"][table]["added"] = rows
    with pytest.raises(ValidationError, match="duplicate writes nothing"):
        Expected.model_validate(data)


def test_given_may_only_use_letters_of_earlier_cases() -> None:
    data = _with("given", {"case_status": {"A": "new"}})
    expected = Expected.model_validate(data)
    catalogue = {"01": expected}
    assert expected.given_letters() == {"A"}
    assert not expected.given_letters() <= letters_before(catalogue, "01")


def test_outbox_rows_count_as_changes_and_letters() -> None:
    data = _with("db.outbox.added", [{"case": "B", "status": "draft"}])
    expected = Expected.model_validate(data)
    assert expected.db.changes() == 5
    assert "B" in expected.db.letters()
