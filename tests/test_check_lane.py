"""The lane check: a PR changes only files of the lanes it is labelled with."""

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent
LANES_FILE = ROOT / ".github" / "lanes.toml"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_lane", ROOT / "scripts" / "check_lane.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_lane"] = module
    spec.loader.exec_module(module)
    return module


check_lane = _load_script()


@pytest.fixture(scope="module")
def lanes() -> dict[str, tuple[str, ...]]:
    result: dict[str, tuple[str, ...]] = check_lane.load_lanes(LANES_FILE)
    return result


def test_lane_labels_are_read_and_other_labels_ignored() -> None:
    labels = ["bug", "lane:api-db", "lane:test-writer"]
    assert check_lane.lanes_from_labels(labels) == ["api-db", "test-writer"]


def test_pr_without_lane_label_fails(lanes: dict[str, tuple[str, ...]]) -> None:
    problems = check_lane.lane_problems(["src/mca_intake/api/app.py"], lanes, [])
    assert len(problems) == 1
    assert "no lane label" in problems[0]


def test_unknown_lane_label_fails(lanes: dict[str, tuple[str, ...]]) -> None:
    problems = check_lane.lane_problems(["README.md"], lanes, ["nobody"])
    assert problems == ["unknown lane label: lane:nobody"]


def test_files_of_the_labelled_lane_pass(lanes: dict[str, tuple[str, ...]]) -> None:
    changed = ["src/mca_intake/api/cases.py", "migrations/versions/x.py", "tests/test_api.py"]
    assert check_lane.lane_problems(changed, lanes, ["api-db"]) == []


def test_file_of_another_lane_fails(lanes: dict[str, tuple[str, ...]]) -> None:
    changed = ["src/mca_intake/api/cases.py", "src/mca_intake/adapters/folder.py"]
    problems = check_lane.lane_problems(changed, lanes, ["api-db"])
    assert problems == [
        "src/mca_intake/adapters/folder.py is outside the lanes of this PR (api-db)"
    ]


def test_shared_file_needs_the_shared_label(lanes: dict[str, tuple[str, ...]]) -> None:
    changed = ["src/mca_intake/api/cases.py", "pyproject.toml"]
    assert check_lane.lane_problems(changed, lanes, ["api-db"]) != []
    assert check_lane.lane_problems(changed, lanes, ["api-db", "shared"]) == []


def test_step_pr_with_acceptance_tests_needs_both_labels(
    lanes: dict[str, tuple[str, ...]],
) -> None:
    changed = ["src/mca_intake/core/filter.py", "tests/acceptance/test_step.py"]
    assert check_lane.lane_problems(changed, lanes, ["core"]) != []
    assert check_lane.lane_problems(changed, lanes, ["core", "test-writer"]) == []


def test_refactor_lane_never_owns_acceptance_tests(lanes: dict[str, tuple[str, ...]]) -> None:
    changed = ["src/mca_intake/api/cases.py", "tests/acceptance/test_2_5_case_detail.py"]
    problems = check_lane.lane_problems(changed, lanes, ["refactor"])
    assert problems == [
        "tests/acceptance/test_2_5_case_detail.py is outside the lanes of this PR (refactor)"
    ]


def test_every_tracked_file_belongs_to_some_lane(lanes: dict[str, tuple[str, ...]]) -> None:
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.splitlines()
    assert check_lane.lane_problems(tracked, lanes, list(lanes)) == []


def _commit(repo: Path, name: str) -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(name, encoding="utf-8")
    subprocess.run(["git", "add", name], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", name],
        cwd=repo,
        check=True,
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    _commit(tmp_path, "README.md")
    subprocess.run(["git", "switch", "-qc", "feature/x"], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_main_passes_on_own_lane_files(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _commit(repo, "src/mca_intake/core/filter.py")
    code = check_lane.main(
        ["--base", "main", "--labels", '["lane:core"]', "--lanes-file", str(LANES_FILE)]
    )
    assert code == 0
    assert "every changed file" in capsys.readouterr().out


def test_main_fails_and_annotates_foreign_files(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, "src/mca_intake/db/models.py")
    code = check_lane.main(
        ["--base", "main", "--labels", '["lane:core"]', "--lanes-file", str(LANES_FILE)]
    )
    assert code == 1
    assert "::error::src/mca_intake/db/models.py is outside" in capsys.readouterr().err


def test_main_checks_deleted_files(repo: Path) -> None:
    subprocess.run(["git", "rm", "-q", "README.md"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "rm"],
        cwd=repo,
        check=True,
    )
    code = check_lane.main(
        ["--base", "main", "--labels", '["lane:core"]', "--lanes-file", str(LANES_FILE)]
    )
    assert code == 1


@pytest.mark.parametrize(
    "path",
    [
        ".github/lanes.toml",
        "scripts/check_lane.py",
        ".github/workflows/ci.yml",
        ".gitleaks.toml",
        ".gitleaks-dir.toml",
        ".gitleaksignore",
        "tests/test_check_lane.py",
        "tests/test_gitleaks_config.py",
        "tests/test_repo_hygiene.py",
        "scripts/check_spec.py",
        "tests/test_check_spec.py",
    ],
)
def test_ci_gate_files_need_the_shared_label(path: str) -> None:
    lanes = {"anything": ("*",), "shared": (path,)}
    problems = check_lane.lane_problems([path], lanes, ["anything"])
    assert problems == [f"{path} changes a CI gate; only lane:shared may"]
    assert check_lane.lane_problems([path], lanes, ["shared"]) == []


@pytest.mark.parametrize(
    "path", ["src/mca_intake/config.py", "src/mca_intake/errors.py", "src/mca_intake/domain.py"]
)
def test_refactor_lane_does_not_own_shared_package_files(
    lanes: dict[str, tuple[str, ...]], path: str
) -> None:
    assert check_lane.lane_problems([path], lanes, ["refactor"]) != []
    assert check_lane.lane_problems([path], lanes, ["refactor", "shared"]) == []


@pytest.mark.parametrize("lane", ["api-db", "refactor"])
def test_service_layer_belongs_to_the_api_and_refactor_lanes(
    lanes: dict[str, tuple[str, ...]], lane: str
) -> None:
    path = "src/mca_intake/services/decisions.py"
    assert check_lane.lane_problems([path], lanes, [lane]) == []
    assert check_lane.lane_problems([path], lanes, ["core"]) != []


@pytest.mark.parametrize("path", [".coderabbit.yaml", ".coderabbit/pre-merge-checks/spec-rules.md"])
def test_coderabbit_config_belongs_to_the_shared_lane_only(
    lanes: dict[str, tuple[str, ...]], path: str
) -> None:
    owners = [name for name, patterns in lanes.items() if check_lane.is_owned(path, patterns)]
    assert owners == ["shared"]
