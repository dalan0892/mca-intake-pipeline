"""Lane ownership check: a pull request changes only files of the lanes it is labelled with.

Usage: python scripts/check_lane.py --base origin/main --labels '["lane:api-db"]'

The labels come from the PR as a JSON list; the lanes and their path patterns come from
`.github/lanes.toml`. Exit code 0 when every changed file belongs to a labelled lane, 1
otherwise, with one line per problem.
"""

import argparse
import json
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from fnmatch import fnmatchcase
from pathlib import Path

LABEL_PREFIX = "lane:"
DEFAULT_LANES_FILE = Path(".github/lanes.toml")
# The check itself: CI runs it from the base branch, and only the coordinator's shared lane
# may change it.
GUARD_FILES = (
    ".github/lanes.toml",
    "scripts/check_lane.py",
    "scripts/check_spec.py",
    ".github/workflows/*",
    ".gitleaks.toml",
    ".gitleaks-dir.toml",
    ".gitleaksignore",
    "tests/test_check_lane.py",
    "tests/test_check_spec.py",
    "tests/test_gitleaks_config.py",
    "tests/test_repo_hygiene.py",
)
GUARD_LANE = "shared"

Lanes = Mapping[str, tuple[str, ...]]


def load_lanes(path: Path) -> dict[str, tuple[str, ...]]:
    """Read the lane map: lane name to its path patterns."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return {name: tuple(lane["paths"]) for name, lane in data["lanes"].items()}


def lanes_from_labels(labels: Iterable[str]) -> list[str]:
    """Lane names named by `lane:<name>` labels, in label order; other labels are ignored."""
    return [label.removeprefix(LABEL_PREFIX) for label in labels if label.startswith(LABEL_PREFIX)]


def is_owned(path: str, patterns: Iterable[str]) -> bool:
    """Whether a repository path matches one of the patterns."""
    return any(fnmatchcase(path, pattern) for pattern in patterns)


def lane_problems(changed: Sequence[str], lanes: Lanes, chosen: Sequence[str]) -> list[str]:
    """Everything wrong with a PR's changed files for its chosen lanes; empty when it is fine."""
    if not chosen:
        known = ", ".join(f"{LABEL_PREFIX}{name}" for name in lanes)
        return [f"the PR has no lane label; add one of: {known}"]
    unknown = [name for name in chosen if name not in lanes]
    if unknown:
        return [f"unknown lane label: {LABEL_PREFIX}{name}" for name in unknown]
    if GUARD_LANE not in chosen:
        guarded = [path for path in changed if is_owned(path, GUARD_FILES)]
        if guarded:
            return [
                f"{path} changes a CI gate; only {LABEL_PREFIX}{GUARD_LANE} may" for path in guarded
            ]
    patterns = [pattern for name in chosen for pattern in lanes[name]]
    lane_list = ", ".join(chosen)
    return [
        f"{path} is outside the lanes of this PR ({lane_list})"
        for path in changed
        if not is_owned(path, patterns)
    ]


def changed_files(base: str) -> list[str]:
    """Paths changed on this branch since it left `base`, deleted and renamed ones included."""
    out = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", f"{base}...HEAD"],
        check=True,
        capture_output=True,
    ).stdout
    return [name for name in out.decode("utf-8").split("\0") if name]


def main(argv: Sequence[str] | None = None) -> int:
    """Run the check from the command line; returns the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True, help="branch the PR goes into, e.g. origin/main")
    parser.add_argument("--labels", required=True, help="the PR's labels as a JSON list")
    parser.add_argument("--lanes-file", type=Path, default=DEFAULT_LANES_FILE)
    args = parser.parse_args(argv)

    labels = json.loads(args.labels)
    problems = lane_problems(
        changed_files(args.base), load_lanes(args.lanes_file), lanes_from_labels(labels)
    )
    for problem in problems:
        sys.stderr.write(f"::error::{problem}\n")
    if not problems:
        sys.stdout.write("every changed file belongs to a lane of this PR\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
