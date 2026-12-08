"""Spec check: a pull request names an open GitHub issue whose spec the owner approved.

Usage: python scripts/check_spec.py --pr 47

The PR body must name its issue as `Closes #N`. The issue must exist, be open and carry an
approval comment by the repository owner (`GITHUB_REPOSITORY_OWNER`): a comment whose first line
is `yes` or `да`, written after the last edit of the issue body. The PR and the issue are read
with `gh`; the edit time is the issue's GraphQL `lastEditedAt`, which changes only when the body
or title is edited, not when a comment is added. Exit code 0 when the spec is approved, 1
otherwise, with one line per problem.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

CLOSES = re.compile(r"\bcloses\s+#(\d+)\b", re.IGNORECASE)
APPROVALS = frozenset({"yes", "да"})
OPEN_STATE = "open"
OWNER_ENV = "GITHUB_REPOSITORY_OWNER"
NOT_FOUND = "NOT_FOUND"
ISSUE_QUERY = """
query($owner: String!, $repo: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $repo) {
    issueOrPullRequest(number: $number) {
      ... on Issue {
        number
        state
        lastEditedAt
        comments(first: 100, after: $endCursor) {
          nodes { author { login } body createdAt }
          pageInfo { hasNextPage endCursor }
        }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class Comment:
    """A comment on an issue: its author's login, its text and when it was written."""

    author: str
    body: str
    created_at: datetime


@dataclass(frozen=True)
class Issue:
    """A GitHub issue holding a spec: its state, the last edit of its body and its comments."""

    number: int
    state: str
    edited_at: datetime | None
    comments: tuple[Comment, ...]


def linked_issue(body: str) -> int | None:
    """The issue number from the first `Closes #N` of a PR body (any case), else None."""
    match = CLOSES.search(body)
    return int(match.group(1)) if match else None


def is_approval(comment: Comment, owner: str, edited_at: datetime | None) -> bool:
    """Whether a comment approves the spec: by the owner, saying yes, after the last body edit."""
    if comment.author.casefold() != owner.casefold():
        return False
    if edited_at is not None and comment.created_at <= edited_at:
        return False
    lines = comment.body.splitlines()
    first = lines[0] if lines else ""
    return first.strip().lower().rstrip(".!") in APPROVALS


def spec_problems(body: str, issue: Issue | None, owner: str) -> list[str]:
    """Everything wrong with a PR's link to its approved spec; empty when it is fine."""
    number = linked_issue(body)
    if number is None:
        return ["the PR body names no issue; add `Closes #N` with the spec's issue"]
    if issue is None:
        return [f"issue #{number} does not exist"]
    problems = []
    if issue.state.lower() != OPEN_STATE:
        problems.append(f"issue #{issue.number} is {issue.state.lower()}, not open")
    if not any(is_approval(comment, owner, issue.edited_at) for comment in issue.comments):
        problems.append(
            f"issue #{issue.number} has no approval comment (`yes` or `да`) by {owner} "
            "after its last edit"
        )
    return problems


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _gh_json(args: Sequence[str]) -> dict[str, object]:
    out = subprocess.run(["gh", *args], check=True, capture_output=True).stdout
    result: dict[str, object] = json.loads(out)
    return result


def pr_body(pr: int) -> str:
    """The body of a pull request of the current repository."""
    body = _gh_json(["pr", "view", str(pr), "--json", "body"]).get("body")
    return body if isinstance(body, str) else ""


def _issue_page(number: int, cursor: str | None) -> dict[str, Any] | None:
    """One page of an issue's data from GraphQL; None when the number is no issue."""
    args = ["gh", "api", "graphql", "-f", f"query={ISSUE_QUERY}"]
    args += ["-F", "owner={owner}", "-F", "repo={repo}", "-F", f"number={number}"]
    if cursor is not None:
        args += ["-f", f"endCursor={cursor}"]
    result = subprocess.run(args, check=False, capture_output=True)
    # The GraphQL answer is free-form JSON.
    answer: dict[str, Any] = json.loads(result.stdout or b"{}")
    errors = answer.get("errors") or []
    if result.returncode != 0 and not all(err.get("type") == NOT_FOUND for err in errors):
        raise subprocess.CalledProcessError(result.returncode, args, result.stdout, result.stderr)
    node = ((answer.get("data") or {}).get("repository") or {}).get("issueOrPullRequest")
    # A pull request with that number comes back as an empty object: it is not an issue.
    return dict(node) if node else None


def read_issue(number: int) -> Issue | None:
    """An issue of the current repository with all its comments; None when it does not exist."""
    comments: list[Comment] = []
    cursor: str | None = None
    while True:
        node = _issue_page(number, cursor)
        if node is None:
            return None
        page = node["comments"]
        comments += [
            Comment(
                author=(item.get("author") or {}).get("login", ""),
                body=item["body"],
                created_at=_parse_time(item["createdAt"]),
            )
            for item in page["nodes"]
        ]
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]
    edited = node["lastEditedAt"]
    return Issue(
        number=int(node["number"]),
        state=str(node["state"]),
        edited_at=_parse_time(edited) if edited else None,
        comments=tuple(comments),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the check from the command line; returns the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pr", type=int, required=True, help="the pull request's number")
    args = parser.parse_args(argv)

    owner = os.environ.get(OWNER_ENV, "")
    if not owner:
        sys.stderr.write(f"::error::{OWNER_ENV} is not set\n")
        return 1
    body = pr_body(args.pr)
    number = linked_issue(body)
    issue = read_issue(number) if number is not None else None
    problems = spec_problems(body, issue, owner)
    for problem in problems:
        sys.stderr.write(f"::error::{problem}\n")
    if not problems:
        sys.stdout.write(f"issue #{number} holds a spec approved by {owner}\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
