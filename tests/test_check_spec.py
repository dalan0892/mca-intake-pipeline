"""The spec check: a PR names an open issue that its owner approved."""

import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
OWNER = "owner-login"
BODY = "Adds the thing.\n\nCloses #46\n"
EDITED = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
BEFORE_EDIT = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
AFTER_EDIT = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_spec", ROOT / "scripts" / "check_spec.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_spec"] = module
    spec.loader.exec_module(module)
    return module


check_spec = _load_script()


def _comment(body: str = "yes", author: str = OWNER, created_at: datetime = AFTER_EDIT) -> Any:
    return check_spec.Comment(author=author, body=body, created_at=created_at)


def _issue(
    comments: tuple[Any, ...] = (), state: str = "OPEN", edited_at: datetime | None = None
) -> Any:
    return check_spec.Issue(number=46, state=state, edited_at=edited_at, comments=comments)


# linked_issue (rule 3)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param("Closes #46", 46, id="plain"),
        pytest.param("Summary\n\ncloses #7\n", 7, id="lower-case"),
        pytest.param("CLOSES #12", 12, id="upper-case"),
        pytest.param("Closes #3\nCloses #9", 3, id="first-wins"),
    ],
)
def test_rule3_linked_issue_reads_first_closes_line(body: str, expected: int) -> None:
    assert check_spec.linked_issue(body) == expected


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("", id="empty"),
        pytest.param("Adds the thing.", id="no-reference"),
        pytest.param("See #5 for context", id="bare-reference"),
        pytest.param("Closes the gap", id="closes-without-number"),
    ],
)
def test_rule3_linked_issue_is_none_without_closes_line(body: str) -> None:
    assert check_spec.linked_issue(body) is None


# spec_problems (rule 4)


@pytest.mark.parametrize(
    ("body", "state"),
    [
        pytest.param(BODY, "OPEN", id="upper-state"),
        pytest.param("closes #46", "open", id="lower-state"),
    ],
)
def test_rule4_approved_open_issue_has_no_problems(body: str, state: str) -> None:
    issue = _issue(comments=(_comment(),), state=state)
    assert check_spec.spec_problems(body, issue, OWNER) == []


def test_rule4_body_without_issue_fails() -> None:
    issue = _issue(comments=(_comment(),))
    assert check_spec.spec_problems("Adds the thing.", issue, OWNER) != []


def test_rule4_missing_issue_fails() -> None:
    assert check_spec.spec_problems(BODY, None, OWNER) != []


@pytest.mark.parametrize(
    "state", [pytest.param("CLOSED", id="upper"), pytest.param("closed", id="lower")]
)
def test_rule4_closed_issue_fails(state: str) -> None:
    issue = _issue(comments=(_comment(),), state=state)
    assert check_spec.spec_problems(BODY, issue, OWNER) != []


def test_rule4_issue_without_comments_fails() -> None:
    assert check_spec.spec_problems(BODY, _issue(), OWNER) != []


def test_rule4_approval_by_someone_else_fails() -> None:
    issue = _issue(comments=(_comment(author="someone-else"),))
    assert check_spec.spec_problems(BODY, issue, OWNER) != []


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("yes", id="yes"),
        pytest.param("Yes.", id="capital-dot"),
        pytest.param("да!", id="da-bang"),
        pytest.param("  YES  ", id="padded-upper"),
        pytest.param("Да", id="da-capital"),
        pytest.param("yes\nLooks good, go ahead.", id="first-line-only"),
    ],
)
def test_rule4_owner_approval_words_are_accepted(text: str) -> None:
    issue = _issue(comments=(_comment(body=text),))
    assert check_spec.spec_problems(BODY, issue, OWNER) == []


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("Looks good.\nyes", id="yes-on-later-line"),
        pytest.param("yes, but change rule 2", id="yes-with-more"),
        pytest.param("yesterday", id="word-starting-with-yes"),
        pytest.param("no", id="no"),
        pytest.param("нет", id="net"),
    ],
)
def test_rule4_other_owner_comments_are_not_approval(text: str) -> None:
    issue = _issue(comments=(_comment(body=text),))
    assert check_spec.spec_problems(BODY, issue, OWNER) != []


def test_rule4_approval_before_edit_fails() -> None:
    issue = _issue(comments=(_comment(created_at=BEFORE_EDIT),), edited_at=EDITED)
    assert check_spec.spec_problems(BODY, issue, OWNER) != []


def test_rule4_approval_after_edit_passes() -> None:
    issue = _issue(comments=(_comment(created_at=AFTER_EDIT),), edited_at=EDITED)
    assert check_spec.spec_problems(BODY, issue, OWNER) == []


def test_rule4_new_approval_after_edit_passes_beside_old_one() -> None:
    comments = (_comment(created_at=BEFORE_EDIT), _comment(body="Да.", created_at=AFTER_EDIT))
    issue = _issue(comments=comments, edited_at=EDITED)
    assert check_spec.spec_problems(BODY, issue, OWNER) == []


def test_rule4_owner_approval_among_other_comments_passes() -> None:
    comments = (
        _comment(body="Question on rule 2?", author="reviewer"),
        _comment(body="yes"),
        _comment(body="yes", author="reviewer"),
    )
    assert check_spec.spec_problems(BODY, _issue(comments=comments), OWNER) == []


def test_rule4_issue_data_types_are_frozen() -> None:
    issue = _issue(comments=(_comment(),))
    with pytest.raises(AttributeError):
        issue.state = "CLOSED"


# main: the exit code (rule 4), with the GitHub reads replaced


@pytest.mark.parametrize(
    ("comments", "expected"),
    [
        pytest.param((_comment(),), 0, id="approved"),
        pytest.param((), 1, id="not-approved"),
    ],
)
def test_rule4_main_exit_code_follows_the_approval(
    monkeypatch: pytest.MonkeyPatch, comments: tuple[Any, ...], expected: int
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", OWNER)
    monkeypatch.setattr(check_spec, "pr_body", lambda pr: "Closes #46")
    monkeypatch.setattr(check_spec, "read_issue", lambda number: _issue(comments))
    assert check_spec.main(["--pr", "47"]) == expected


def test_rule4_main_fails_without_an_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_REPOSITORY_OWNER", raising=False)
    monkeypatch.setattr(check_spec, "pr_body", lambda pr: "Closes #46")
    monkeypatch.setattr(check_spec, "read_issue", lambda number: _issue((_comment(),)))
    assert check_spec.main(["--pr", "47"]) == 1
