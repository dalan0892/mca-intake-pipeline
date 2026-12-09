"""Spec check: a pull request names an open GitHub issue whose spec the owner approved.

Usage: python scripts/check_spec.py --pr 47
       python scripts/check_spec.py --rerun-for-issue 52

The PR body must name its issue as `Closes #N` or `Part of #N` (any case; the first such line
counts). The issue must exist, be open and carry an
approval comment by the repository owner (`GITHUB_REPOSITORY_OWNER`): a comment whose first line
is `yes` or `да`, written after the last edit of the issue body. The PR and the issue are read
with `gh`; the edit time is the issue's GraphQL `lastEditedAt`, which changes only when the body
or title is edited, not when a comment is added. Exit code 0 when the spec is approved, 1
otherwise, with one line per problem.

A docs-only PR needs no spec: its branch starts with `fix/docs-` and it changes only `.md`
files, none of them a process file (`AGENTS.md`, `CLAUDE.md`, or anything under `.claude/`,
`.github/`, `.coderabbit/`).

`--rerun-for-issue N` reruns the `Spec` job of the latest `ci.yml` run of every open PR that names
issue N, so the owner's comment on the issue updates the check without a manual step. Exit code 0
when every rerun started, 1 otherwise.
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

LINK = re.compile(r"\b(?:closes|part\s+of)\s+#(\d+)\b", re.IGNORECASE)
APPROVALS = frozenset({"yes", "да"})
OPEN_STATE = "open"
OWNER_ENV = "GITHUB_REPOSITORY_OWNER"
NOT_FOUND = "NOT_FOUND"
CI_WORKFLOW = "ci.yml"
SPEC_JOB = "Spec"
PR_LIST_LIMIT = "1000"
DOCS_BRANCH_PREFIX = "fix/docs-"
DOCS_SUFFIX = ".md"
PROCESS_FILES = frozenset({"AGENTS.md", "CLAUDE.md"})
PROCESS_FOLDERS = (".claude/", ".github/", ".coderabbit/")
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
    """The issue number from the first `Closes #N` or `Part of #N` of a PR body (any case)."""
    match = LINK.search(body)
    return int(match.group(1)) if match else None


def prs_naming(issue: int, prs: Sequence[tuple[int, str]]) -> list[int]:
    """The numbers of the PRs, given as (number, body) pairs, whose body names the issue."""
    return [number for number, body in prs if linked_issue(body) == issue]


def spec_job_id(jobs: Sequence[dict[str, Any]]) -> int | None:
    """The id of the `Spec` job among a workflow run's jobs (free-form JSON), else None."""
    for job in jobs:
        if job.get("name") == SPEC_JOB:
            return int(job["databaseId"])
    return None


def is_approval(comment: Comment, owner: str, edited_at: datetime | None) -> bool:
    """Whether a comment approves the spec: by the owner, saying yes, after the last body edit."""
    if comment.author.casefold() != owner.casefold():
        return False
    if edited_at is not None and comment.created_at <= edited_at:
        return False
    lines = comment.body.splitlines()
    first = lines[0] if lines else ""
    return first.strip().lower().rstrip(".!") in APPROVALS


def is_docs_only(branch: str, files: Sequence[str]) -> bool:
    """Whether a PR takes the light path for docs: a `fix/docs-` branch changing only `.md` files.

    A process file (`AGENTS.md`, `CLAUDE.md`, anything under `.claude/`, `.github/`,
    `.coderabbit/`) keeps the PR on the full path.
    """
    if not branch.startswith(DOCS_BRANCH_PREFIX) or not files:
        return False
    return all(_is_plain_doc(path) for path in files)


def _is_plain_doc(path: str) -> bool:
    if not path.endswith(DOCS_SUFFIX) or path in PROCESS_FILES:
        return False
    return not path.startswith(PROCESS_FOLDERS)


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


def _gh_json(args: Sequence[str]) -> Any:
    out = subprocess.run(["gh", *args], check=True, capture_output=True).stdout
    # gh answers with free-form JSON.
    return json.loads(out)


def pr_body(pr: int) -> str:
    """The body of a pull request of the current repository."""
    body = _gh_json(["pr", "view", str(pr), "--json", "body"]).get("body")
    return body if isinstance(body, str) else ""


INCOMPLETE_FILE_LIST = "(file list incomplete)"


def changed_paths(records: Sequence[dict[str, Any]], expected: int) -> list[str]:
    """Every path a PR touches, from GitHub's file records: a renamed file gives both its names.

    When GitHub returned fewer records than the PR changes (`expected`), the list ends with
    `INCOMPLETE_FILE_LIST`, which is no doc, so the PR keeps the full path.
    """
    paths: list[str] = []
    for record in records:
        paths.extend(
            str(record[key]) for key in ("filename", "previous_filename") if record.get(key)
        )
    if len(records) != expected:
        paths.append(INCOMPLETE_FILE_LIST)
    return paths


def pr_changes(pr: int) -> tuple[str, list[str]]:
    """The head branch of a pull request and every path it touches, renames by both names."""
    view = _gh_json(["pr", "view", str(pr), "--json", "headRefName,changedFiles"])
    branch = view.get("headRefName")
    pages = _gh_json(["api", f"repos/{{owner}}/{{repo}}/pulls/{pr}/files", "--paginate", "--slurp"])
    records = [record for page in pages for record in page]
    expected = int(view.get("changedFiles") or 0)
    return (branch if isinstance(branch, str) else ""), changed_paths(records, expected)


def open_prs() -> list[tuple[int, str, str]]:
    """The open pull requests of the current repository as (number, body, head sha)."""
    fields = "number,body,headRefOid"
    items = _gh_json(["pr", "list", "--state", "open", "--limit", PR_LIST_LIMIT, "--json", fields])
    return [(int(it["number"]), str(it["body"] or ""), str(it["headRefOid"])) for it in items]


def latest_ci_run(head_sha: str) -> int | None:
    """The id of the newest `ci.yml` pull request run of a commit, else None."""
    args = ["run", "list", "--workflow", CI_WORKFLOW, "--event", "pull_request"]
    args += ["--commit", head_sha, "--limit", "1", "--json", "databaseId"]
    runs = _gh_json(args)
    return int(runs[0]["databaseId"]) if runs else None


def rerun_spec(pr: int, head_sha: str) -> str | None:
    """Rerun the `Spec` job of a PR's latest CI run; a problem line when that is not possible."""
    run = latest_ci_run(head_sha)
    if run is None:
        return f"PR #{pr} has no {CI_WORKFLOW} run for {head_sha}"
    job = spec_job_id(_gh_json(["run", "view", str(run), "--json", "jobs"])["jobs"])
    if job is None:
        return f"run {run} of PR #{pr} has no {SPEC_JOB} job"
    result = subprocess.run(["gh", "run", "rerun", str(run), "--job", str(job)], check=False)
    if result.returncode != 0:
        return f"the {SPEC_JOB} job of PR #{pr} (run {run}) could not be rerun"
    sys.stdout.write(f"PR #{pr}: {SPEC_JOB} job of run {run} rerun\n")
    return None


def rerun_for_issue(issue: int) -> int:
    """Rerun the `Spec` job of every open PR that names the issue; returns the exit code."""
    prs = open_prs()
    heads = {number: head for number, _, head in prs}
    named = prs_naming(issue, [(number, body) for number, body, _ in prs])
    if not named:
        sys.stdout.write(f"no open PR names issue #{issue}\n")
    problems = [problem for pr in named if (problem := rerun_spec(pr, heads[pr])) is not None]
    for problem in problems:
        sys.stderr.write(f"::error::{problem}\n")
    return 1 if problems else 0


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
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pr", type=int, help="the pull request's number")
    mode.add_argument(
        "--rerun-for-issue", type=int, help="rerun the Spec check of the open PRs naming this issue"
    )
    args = parser.parse_args(argv)
    if args.rerun_for_issue is not None:
        return rerun_for_issue(args.rerun_for_issue)

    branch, files = pr_changes(args.pr)
    if is_docs_only(branch, files):
        sys.stdout.write(f"{branch} changes only docs: no spec needed\n")
        return 0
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
