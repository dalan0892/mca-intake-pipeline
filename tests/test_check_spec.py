"""The spec check: a PR names an open issue that its owner approved."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from factories import load_script

ROOT = Path(__file__).resolve().parent.parent
OWNER = "owner-login"
BODY = "Adds the thing.\n\nCloses #46\n"
EDITED = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
BEFORE_EDIT = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
AFTER_EDIT = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


check_spec = load_script("check_spec")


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


@pytest.fixture
def code_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    """The PR's changes are code on a feature branch, so `main` takes the full path."""
    changes = ("feature/x", ["src/a.py"])
    monkeypatch.setattr(check_spec, "pr_changes", lambda pr: changes, raising=False)


@pytest.mark.usefixtures("code_pr")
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


@pytest.mark.usefixtures("code_pr")
def test_rule4_main_fails_without_an_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_REPOSITORY_OWNER", raising=False)
    monkeypatch.setattr(check_spec, "pr_body", lambda pr: "Closes #46")
    monkeypatch.setattr(check_spec, "read_issue", lambda number: _issue((_comment(),)))
    assert check_spec.main(["--pr", "47"]) == 1


# Part of #N: one issue for several PRs (issue #52, rules 1 to 3)

PART_OF_BODY = "Adds the lane-map entry.\n\nPart of #46\n"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param("Part of #46", 46, id="plain"),
        pytest.param("Summary\n\npart of #7\n", 7, id="lower-case"),
        pytest.param("PART OF #12", 12, id="upper-case"),
        pytest.param("Part Of #8", 8, id="mixed-case"),
    ],
)
def test_rule1_linked_issue_reads_part_of_line(body: str, expected: int) -> None:
    assert check_spec.linked_issue(body) == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param("Part of #3\nCloses #9", 3, id="part-of-first"),
        pytest.param("Closes #9\nPart of #3", 9, id="closes-first"),
        pytest.param("part of #4\nPART OF #5", 4, id="two-part-of"),
        pytest.param("Intro\n\nCLOSES #6\n\npart of #2\n", 6, id="text-around"),
    ],
)
def test_rule1_first_closes_or_part_of_line_wins(body: str, expected: int) -> None:
    assert check_spec.linked_issue(body) == expected


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("Part of the plan", id="part-of-without-number"),
        pytest.param("Part #5", id="part-without-of"),
    ],
)
def test_rule1_linked_issue_is_none_without_number_after_part_of(body: str) -> None:
    assert check_spec.linked_issue(body) is None


@pytest.mark.parametrize(
    ("body", "state"),
    [
        pytest.param(PART_OF_BODY, "OPEN", id="upper-state"),
        pytest.param("part of #46", "open", id="lower-state"),
    ],
)
def test_rule2_part_of_approved_open_issue_has_no_problems(body: str, state: str) -> None:
    issue = _issue(comments=(_comment(),), state=state)
    assert check_spec.spec_problems(body, issue, OWNER) == []


def test_rule2_part_of_missing_issue_gives_same_problem_as_closes() -> None:
    assert check_spec.spec_problems(PART_OF_BODY, None, OWNER) == check_spec.spec_problems(
        BODY, None, OWNER
    )


@pytest.mark.parametrize(
    "issue",
    [
        pytest.param(_issue(comments=(_comment(),), state="CLOSED"), id="closed"),
        pytest.param(_issue(), id="no-approval"),
        pytest.param(_issue(comments=(_comment(author="someone-else"),)), id="not-owner"),
        pytest.param(
            _issue(comments=(_comment(created_at=BEFORE_EDIT),), edited_at=EDITED),
            id="approval-before-edit",
        ),
        pytest.param(_issue(state="closed"), id="closed-and-no-approval"),
    ],
)
def test_rule2_part_of_gives_same_problems_as_closes(issue: Any) -> None:
    problems = check_spec.spec_problems(PART_OF_BODY, issue, OWNER)
    assert problems == check_spec.spec_problems(BODY, issue, OWNER)
    assert problems != []


@pytest.mark.parametrize(
    ("issue", "prs", "expected"),
    [
        pytest.param(
            5,
            [(10, "Closes #5"), (11, "Closes #50"), (12, "Part of #5"), (13, "Closes #15")],
            [10, 12],
            id="exact-number-only",
        ),
        pytest.param(
            50,
            [(21, "Part of #50"), (20, "Closes #5"), (19, "closes #50")],
            [21, 19],
            id="input-order",
        ),
        pytest.param(
            7,
            [(30, "No issue here."), (31, ""), (32, "part of #7")],
            [32],
            id="skips-prs-naming-no-issue",
        ),
        pytest.param(
            7,
            [(40, "Closes #8\nPart of #7"), (41, "Part of #7\nCloses #8")],
            [41],
            id="first-line-decides",
        ),
        pytest.param(9, [(50, "Closes #1"), (51, "See #9")], [], id="none-match"),
        pytest.param(9, [], [], id="no-prs"),
    ],
)
def test_rule3_prs_naming_picks_prs_linked_to_the_issue(
    issue: int, prs: list[tuple[int, str]], expected: list[int]
) -> None:
    assert check_spec.prs_naming(issue, prs) == expected


# Only the owner approves: a bot's `yes` does not count (issue #67, rule 3)

BOT = "mca-agent-bot"


@pytest.mark.parametrize("text", [pytest.param("yes", id="yes"), pytest.param("да", id="da")])
def test_rule3_bot_approval_does_not_count(text: str) -> None:
    issue = _issue(comments=(_comment(body=text, author=BOT),))
    assert check_spec.spec_problems(BODY, issue, OWNER) != []


def test_rule3_owner_approval_counts_beside_bot_comment() -> None:
    comments = (_comment(author=BOT), _comment())
    assert check_spec.spec_problems(BODY, _issue(comments=comments), OWNER) == []


@pytest.mark.usefixtures("code_pr")
def test_rule3_main_fails_when_only_the_bot_approved(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", OWNER)
    monkeypatch.setattr(check_spec, "pr_body", lambda pr: "Closes #46")
    monkeypatch.setattr(check_spec, "read_issue", lambda n: _issue((_comment(author=BOT),)))
    assert check_spec.main(["--pr", "47"]) == 1


# Light path for docs (issue #67, rules 5 and 6)

DOCS_FILES = ["README.md", "docs/architecture.md", "tests/fixtures/README.md"]


@pytest.mark.parametrize(
    ("branch", "files"),
    [
        pytest.param("fix/docs-x", ["README.md"], id="readme"),
        pytest.param("fix/docs-x", ["docs/architecture.md"], id="docs-folder"),
        pytest.param("fix/docs-x", ["tests/fixtures/README.md"], id="nested-readme"),
        pytest.param("fix/docs-typo", DOCS_FILES, id="several-docs"),
    ],
)
def test_rule5_docs_branch_with_only_md_files_is_docs_only(branch: str, files: list[str]) -> None:
    assert check_spec.is_docs_only(branch, files) is True


@pytest.mark.parametrize(
    "branch",
    [
        pytest.param("feature/docs-x", id="feature-prefix"),
        pytest.param("fix/doc-x", id="doc-singular"),
        pytest.param("fix/docsx", id="no-dash"),
        pytest.param("fix/x", id="plain-fix"),
        pytest.param("docs-x", id="no-type"),
    ],
)
def test_rule5_other_branches_are_not_docs_only(branch: str) -> None:
    assert check_spec.is_docs_only(branch, ["README.md"]) is False


@pytest.mark.parametrize(
    "files",
    [
        pytest.param([], id="no-files"),
        pytest.param([*DOCS_FILES, "src/mca_intake/config.py"], id="py-among-md"),
        pytest.param(["README.md", "pyproject.toml"], id="toml-among-md"),
        pytest.param(["README.mdx"], id="mdx"),
        pytest.param(["x.md.py"], id="md-then-py"),
    ],
)
def test_rule5_files_other_than_md_are_not_docs_only(files: list[str]) -> None:
    assert check_spec.is_docs_only("fix/docs-x", files) is False


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("AGENTS.md", id="agents"),
        pytest.param("CLAUDE.md", id="claude"),
        pytest.param(".claude/skills/x/SKILL.md", id="claude-folder"),
        pytest.param(".github/pull_request_template.md", id="github-folder"),
        pytest.param(".coderabbit/pre-merge-checks/spec-rules.md", id="coderabbit-folder"),
    ],
)
def test_rule6_process_files_are_not_docs_only(path: str) -> None:
    assert check_spec.is_docs_only("fix/docs-x", ["README.md", path]) is False


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("docs/AGENTS.md", id="nested-agents"),
        pytest.param("packs/CLAUDE.md", id="nested-claude"),
    ],
)
def test_rule6_nested_file_named_like_a_process_file_is_a_doc(path: str) -> None:
    assert check_spec.is_docs_only("fix/docs-x", [path]) is True


def _must_not_be_read(_: int) -> Any:
    raise AssertionError("a docs-only PR is passed without reading its body or issue")


def test_rule5_main_passes_docs_only_pr_without_reading_body_or_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", OWNER)
    monkeypatch.setattr(check_spec, "pr_changes", lambda pr: ("fix/docs-x", ["README.md"]))
    monkeypatch.setattr(check_spec, "pr_body", _must_not_be_read)
    monkeypatch.setattr(check_spec, "read_issue", _must_not_be_read)
    assert check_spec.main(["--pr", "47"]) == 0


@pytest.mark.parametrize(
    "files",
    [
        pytest.param(["AGENTS.md"], id="agents-only"),
        pytest.param(["README.md", "AGENTS.md"], id="readme-and-agents"),
    ],
)
def test_rule6_main_fails_docs_branch_changing_agents_md_without_issue(
    monkeypatch: pytest.MonkeyPatch, files: list[str]
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", OWNER)
    monkeypatch.setattr(check_spec, "pr_changes", lambda pr: ("fix/docs-x", files))
    monkeypatch.setattr(check_spec, "pr_body", lambda pr: "Fixes a typo.")
    monkeypatch.setattr(check_spec, "read_issue", lambda number: None)
    assert check_spec.main(["--pr", "47"]) == 1


def test_rule6_main_passes_process_file_change_with_approved_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", OWNER)
    monkeypatch.setattr(check_spec, "pr_changes", lambda pr: ("fix/docs-x", ["AGENTS.md"]))
    monkeypatch.setattr(check_spec, "pr_body", lambda pr: "Closes #46")
    monkeypatch.setattr(check_spec, "read_issue", lambda number: _issue((_comment(),)))
    assert check_spec.main(["--pr", "47"]) == 0


# Rule 6 (review fix): a renamed file counts by both names; GitHub's paths are plain text.


def test_rule6_renamed_process_file_keeps_the_full_path() -> None:
    records = [{"filename": "docs/template.md", "previous_filename": ".github/template.md"}]

    paths = check_spec.changed_paths(records, 1)

    assert paths == ["docs/template.md", ".github/template.md"]
    assert not check_spec.is_docs_only("fix/docs-x", paths)


def test_rule5_non_ascii_doc_name_is_docs_only() -> None:
    paths = check_spec.changed_paths([{"filename": "docs/инструкция.md"}], 1)

    assert check_spec.is_docs_only("fix/docs-x", paths)


def test_rule6_incomplete_file_list_keeps_the_full_path() -> None:
    paths = check_spec.changed_paths([{"filename": "README.md"}], 3001)

    assert not check_spec.is_docs_only("fix/docs-x", paths)
