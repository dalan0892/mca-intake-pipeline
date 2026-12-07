"""Secrets stay out of the repository: `.env`, OAuth files and tool caches are never tracked."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SECRET_FILES = [".env", ".env.local", ".env.production", "credentials.json", "token.json"]
SECRET_NAME_ENDINGS = ("_KEY", "_TOKEN", "_SECRET")
# The working-tree secrets scan skips these folders (`.gitleaks-dir.toml`), so none is tracked.
CACHE_DIRS = {
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".hypothesis",
    "mutants",
}


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture(scope="module")
def tracked_files() -> list[str]:
    # NUL-separated bytes, so no path comes back quoted and none fails to decode.
    raw = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True
    ).stdout
    return [os.fsdecode(path) for path in raw.split(b"\0") if path]


@pytest.mark.parametrize("name", SECRET_FILES)
def test_secret_files_are_git_ignored(name: str) -> None:
    result = subprocess.run(
        ["git", "check-ignore", "--quiet", "--no-index", name], cwd=ROOT, check=False
    )
    assert result.returncode == 0, f"{name} is not git-ignored"


def test_only_env_example_is_tracked(tracked_files: list[str]) -> None:
    env_files = [path for path in tracked_files if Path(path).name.startswith(".env")]
    assert env_files == [".env.example"]


def test_no_oauth_files_are_tracked(tracked_files: list[str]) -> None:
    names = {Path(path).name for path in tracked_files}
    assert not names & {"credentials.json", "token.json"}


def test_no_tool_cache_is_tracked(tracked_files: list[str]) -> None:
    cached = [
        path
        for path in tracked_files
        if CACHE_DIRS & set(Path(path).parts) or path.endswith((".pyc", ".pyo"))
    ]
    assert cached == []


def test_env_example_has_no_secret_values() -> None:
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    settings = [line.split("=", 1) for line in lines if line and not line.startswith("#")]
    filled = [
        name for name, value in settings if name.endswith(SECRET_NAME_ENDINGS) and value.strip()
    ]
    assert filled == []
