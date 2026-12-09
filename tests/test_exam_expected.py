"""The `expected.json` format: what it accepts, what it rejects, and run order."""

import copy
from typing import Any

import pytest
from pydantic import ValidationError

from exam.expected import Expected, known_letters, run_order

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
            "inbound_attachments": {"added": []},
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


def _case_expected(name: str, after: list[str], creates: str | None = None) -> Expected:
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


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("unknown_field", 1),
        ("db.case_flags", ...),
        ("db.inbound_attachments", ...),
        (
            "db.inbound_attachments.added",
            [
                {
                    "message_id_header": MID,
                    "position": -1,
                    "filename": "a.pdf",
                    "content_type": "application/pdf",
                    "sha256": "0" * 64,
                }
            ],
        ),
        (
            "db.inbound_attachments.added",
            [
                {
                    "message_id_header": MID,
                    "position": 0,
                    "filename": "a.pdf",
                    "content_type": "pdf",
                    "sha256": "0" * 64,
                }
            ],
        ),
        ("db.inbound_items.added", [{"message_id_header": MID, "subject_length": -1}]),
        ("decision", ...),
        ("runs", 3),
        ("db.outbox", ...),
        ("db.outbox.added", [{"case": "A", "status": "queued"}]),
        ("db.cases.changed", ...),
        ("input", []),
        ("input", ["sub/01.eml"]),
        ("case", "1"),
        ("case", "filter/1"),
        ("case", "case_01"),
        ("given", {"after": ["filter_01"]}),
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
    expected = Expected.model_validate(_with("decision", decision)).decision
    assert expected is not None
    assert expected.case is None


def test_agent_flag_needs_no_min_confidence() -> None:
    decision = {"by": "agent", "kind": "flag", "case": "A"}
    expected = Expected.model_validate(_with("decision", decision)).decision
    assert expected is not None
    assert expected.min_confidence is None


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
        "01": _case_expected("01", [], "A"),
        "02": _case_expected("02", ["01"]),
        "03": _case_expected("03", ["01", "02"]),
    }
    assert run_order(catalogue, "03") == ["01", "02"]
    assert run_order(catalogue, "01") == []


def test_filter_exam_cases_are_named_by_their_folder() -> None:
    catalogue = {
        "01": _case_expected("01", [], "A"),
        "filter/07": _case_expected("filter/07", ["01"]),
    }
    assert run_order(catalogue, "filter/07") == ["01"]


def test_run_order_rejects_a_cycle() -> None:
    catalogue = {"01": _case_expected("01", ["02"]), "02": _case_expected("02", ["01"])}
    with pytest.raises(ValueError, match="cycle"):
        run_order(catalogue, "01")


def test_run_order_rejects_an_unknown_case() -> None:
    with pytest.raises(KeyError):
        run_order({"02": _case_expected("02", ["01"])}, "02")


def test_known_letters_come_from_earlier_cases() -> None:
    catalogue = {
        "01": _case_expected("01", [], "A"),
        "02": _case_expected("02", ["01"], "B"),
        "03": _case_expected("03", []),
    }
    assert known_letters(catalogue, "02") == {"A", "B"}
    assert known_letters(catalogue, "03") == set()


def _empty_db() -> dict[str, Any]:
    return {
        "inbound_items": {"added": []},
        "inbound_attachments": {"added": []},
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


def test_outbox_rows_count_as_changes_and_letters() -> None:
    data = _with("db.outbox.added", [{"case": "B", "status": "draft"}])
    expected = Expected.model_validate(data)
    assert expected.db.changes() == 5
    assert "B" in expected.db.letters()


def _filter_case(results: list[dict[str, Any]], runs: int = 1, files: int = 1) -> dict[str, Any]:
    """The minimal case decided by the filter alone: no decision, one entry per file and run."""
    data = _with("decision", ...)
    data["input"] = [f"0{i}.eml" for i in range(1, files + 1)]
    data["db"] = _empty_db()
    data["filter"] = results
    if runs > 1:
        data["runs"] = runs
    return data


def _result(file: str = "01.eml", run: int = 1, **fields: Any) -> dict[str, Any]:
    return {"run": run, "file": file, "outcome": "agent", **fields}


def test_filter_case_without_decision_is_valid() -> None:
    expected = Expected.model_validate(_filter_case([_result(candidates=["A"])]))
    assert expected.decision is None
    assert expected.used() == {"A"}


@pytest.mark.parametrize(
    "fields",
    [
        {"outcome": "noise"},
        {"outcome": "rejected"},
        {"outcome": "rejected", "reason": "bad_email"},
        {"outcome": "agent", "reason": "Auto-Submitted: auto-replied"},
        {"outcome": "duplicate", "reason": "x"},
        {"outcome": "duplicate", "candidates": ["A"]},
        {"outcome": "rejected", "reason": "malformed_email", "candidates": ["A"]},
        {"outcome": "agent", "candidates": ["A", "A"]},
        {"outcome": "agent", "candidates": ["a"]},
        {"outcome": "merge"},
        {"run": 0},
    ],
)
def test_invalid_filter_result_is_rejected(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Expected.model_validate(_filter_case([_result(**fields)]))


def test_case_needs_a_decision_or_filter_outcomes() -> None:
    with pytest.raises(ValidationError, match="needs a decision or the filter"):
        Expected.model_validate(_filter_case([]))


def test_second_run_needs_filter_outcomes() -> None:
    with pytest.raises(ValidationError, match="second run"):
        Expected.model_validate(_with("runs", 2))


@pytest.mark.parametrize(
    "results",
    [
        [_result("01.eml")],
        [_result("02.eml"), _result("01.eml")],
        [_result("01.eml"), _result("02.eml"), _result("01.eml", run=2)],
    ],
)
def test_filter_needs_every_file_of_every_run_in_order(results: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError, match="one entry per input file per run"):
        Expected.model_validate(_filter_case(results, runs=2 if len(results) == 3 else 1, files=2))


def test_two_runs_list_every_file_twice() -> None:
    results = [_result("01.eml"), _result("01.eml", run=2, outcome="duplicate")]
    data = _filter_case(results, runs=2)
    data["db"]["inbound_items"]["added"] = [{"message_id_header": MID}]
    assert Expected.model_validate(data).runs == 2


def test_stored_file_must_be_an_input() -> None:
    data = _filter_case([_result()])
    data["given"] = {"stored": ["02.eml"]}
    with pytest.raises(ValidationError, match=r"given\.stored"):
        Expected.model_validate(data)
    data["given"] = {"stored": ["01.eml"]}
    assert Expected.model_validate(data).given.stored == ["01.eml"]


def test_rejected_and_duplicate_files_write_nothing() -> None:
    results = [
        _result("01.eml", outcome="rejected", reason="malformed_email"),
        _result("02.eml", outcome="duplicate"),
    ]
    data = _filter_case(results, files=2)
    assert Expected.model_validate(data).rejected_files() == {"01.eml"}
    data["db"]["events"]["added"] = [{"type": "inbound_received"}]
    with pytest.raises(ValidationError, match="writes nothing"):
        Expected.model_validate(data)


def test_file_rejected_in_one_run_only_is_not_exempt() -> None:
    results = [
        _result("01.eml", outcome="rejected", reason="malformed_email"),
        _result("01.eml", run=2),
    ]
    data = _filter_case(results, runs=2)
    assert Expected.model_validate(data).rejected_files() == set()


def test_attachment_rows_count_as_changes() -> None:
    row = {
        "message_id_header": MID,
        "position": 0,
        "filename": "a.eml",
        "content_type": "message/rfc822",
        "sha256": "0" * 64,
    }
    data = _with("db.inbound_attachments.added", [row])
    assert Expected.model_validate(data).db.changes() == 5
