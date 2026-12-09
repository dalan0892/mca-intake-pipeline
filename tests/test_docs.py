"""Checks of the documentation set: AGENTS.md, CLAUDE.md, the skills and every tracked md file."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parents[1]
AGENTS_MD = ROOT / "AGENTS.md"
CLAUDE_MD = ROOT / "CLAUDE.md"
README_MD = ROOT / "README.md"
SKILLS_DIR = ROOT / ".claude" / "skills"
PDF_SKILL = ".claude/skills/pdf/"

SKILLS = (
    "starting-a-step",
    "writing-acceptance-tests",
    "implementing-a-step",
    "writing-tests",
    "adding-a-migration",
    "adding-an-api-route",
    "breaking-the-code",
    "handling-pr-review",
    "adding-an-exam-case",
)
REMOVED = (
    "CONTRIBUTING.md",
    "docs/sample-intake-emails.md",
    ".claude/commands/new-feature.md",
    ".claude/skills/README.md",
)

AGENTS_MAX_LINES = 200
CLAUDE_MAX_LINES = 20
SKILL_BODY_MAX_LINES = 500
DESCRIPTION_MAX_CHARS = 1024
SKILL_NAME = re.compile(r"^[a-z0-9-]{1,64}$")
FRONTMATTER_KEY = re.compile(r"^([A-Za-z0-9_-]+):(.*)$")
BLOCK_INDICATORS = frozenset({">", "|", ">-", "|-", ">+", "|+"})

LINK = re.compile(r"!?\[[^\]]*\]\(\s*(<[^>]*>|[^)\s]+)(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
INLINE_CODE = re.compile(r"`[^`]*`")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
HISTORY_MARKERS = re.compile(
    r"\b(previously|no\s+longer|superseded|was\s+dropped|replaced)\b", re.IGNORECASE
)
PR_NUMBER = re.compile(r"\(#\d+\)|\bPR\s*#\d+", re.IGNORECASE)
AUTHOR_MARKERS = re.compile(r"co-authored-by|generated with", re.IGNORECASE)

SKIPPED_DIRS = frozenset({".git", ".venv", "node_modules", "design-notes"})


@dataclass(frozen=True)
class Frontmatter:
    """A parsed SKILL.md header and the body after it."""

    fields: dict[str, str]
    body_lines: int


def _walk_md() -> list[str]:
    found: list[str] = []
    for path in ROOT.rglob("*.md"):
        rel = path.relative_to(ROOT)
        if SKIPPED_DIRS.intersection(rel.parts):
            continue
        if rel.as_posix().startswith(".claude/worktrees/"):
            continue
        found.append(rel.as_posix())
    return sorted(found)


def _tracked_files(pattern: str) -> list[str]:
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z", "--", pattern],
            cwd=ROOT,
            capture_output=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return []
    names = result.stdout.decode("utf-8").split("\0")
    return sorted(name for name in names if name and (ROOT / name).is_file())


@pytest.fixture(scope="module")
def md_files() -> list[str]:
    """Every md file of the repository, as paths relative to the root."""
    tracked = _tracked_files("*.md")
    return tracked or _walk_md()


def _lines(rel: str) -> list[str]:
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace").splitlines()


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _join_block(indicator: str, parts: list[str]) -> str:
    if indicator.startswith("|"):
        return "\n".join(parts).strip()
    return " ".join(part for part in parts if part).strip()


def _parse_fields(header: list[str]) -> dict[str, str]:
    fields: dict[str, str] = {}
    key = ""
    indicator = ""
    parts: list[str] = []
    for line in [*header, "__end__:"]:
        match = FRONTMATTER_KEY.match(line)
        if match is None:
            parts.append(line.strip())
            continue
        if key:
            fields[key] = _strip_quotes(_join_block(indicator, parts))
        key, value = match.group(1), match.group(2).strip()
        indicator = value if value in BLOCK_INDICATORS else ">"
        parts = [] if value in BLOCK_INDICATORS else [value]
    return fields


def _frontmatter(rel: str) -> Frontmatter | None:
    lines = _lines(rel)
    if not lines or lines[0].strip() != "---":
        return None
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            body = lines[index + 1 :]
            return Frontmatter(_parse_fields(lines[1:index]), len(body))
    return None


def _skill_files() -> list[str]:
    return sorted(p.relative_to(ROOT).as_posix() for p in SKILLS_DIR.glob("*/SKILL.md"))


def _skill_dirs(md: list[str]) -> set[str]:
    on_disk = {p.name for p in SKILLS_DIR.iterdir() if p.is_dir()} if SKILLS_DIR.is_dir() else set()
    tracked = {rel.split("/")[2] for rel in md if rel.startswith(".claude/skills/")}
    tracked = {name for name in tracked if not name.endswith(".md")}
    return on_disk | tracked


# Rule 1: AGENTS.md exists and is short; CLAUDE.md is short and starts with @AGENTS.md.


def test_r1_agents_md_exists() -> None:
    assert AGENTS_MD.is_file(), "AGENTS.md is missing at the repository root"


def test_r1_agents_md_has_at_most_200_lines() -> None:
    assert AGENTS_MD.is_file(), "AGENTS.md is missing at the repository root"
    count = len(_lines("AGENTS.md"))
    assert count <= AGENTS_MAX_LINES, f"AGENTS.md has {count} lines, the limit is 200"


def test_r1_claude_md_has_at_most_20_lines() -> None:
    count = len(_lines("CLAUDE.md"))
    assert count <= CLAUDE_MAX_LINES, f"CLAUDE.md has {count} lines, the limit is 20"


def test_r1_claude_md_first_line_imports_agents_md() -> None:
    lines = _lines("CLAUDE.md")
    first = lines[0].strip() if lines else ""
    assert first == "@AGENTS.md", f"CLAUDE.md:1 is {first!r}, expected '@AGENTS.md'"


# Rule 2: every SKILL.md has a valid header and a body of at most 500 lines.


def test_r2_skills_exist_to_check() -> None:
    assert _skill_files(), "no .claude/skills/*/SKILL.md found"


@pytest.mark.parametrize("rel", _skill_files())
def test_r2_skill_starts_with_frontmatter(rel: str) -> None:
    assert _frontmatter(rel) is not None, f"{rel}:1 does not open a '---' ... '---' header"


@pytest.mark.parametrize("rel", _skill_files())
def test_r2_skill_name_matches_folder_and_format(rel: str) -> None:
    header = _frontmatter(rel)
    assert header is not None, f"{rel}:1 does not open a '---' ... '---' header"
    name = header.fields.get("name", "")
    folder = rel.split("/")[2]
    assert name == folder, f"{rel}: name {name!r} differs from the folder {folder!r}"
    assert SKILL_NAME.match(name), f"{rel}: name {name!r} is not ^[a-z0-9-]{{1,64}}$"
    for word in ("claude", "anthropic"):
        assert word not in name, f"{rel}: name {name!r} contains {word!r}"


@pytest.mark.parametrize("rel", _skill_files())
def test_r2_skill_description_is_valid(rel: str) -> None:
    header = _frontmatter(rel)
    assert header is not None, f"{rel}:1 does not open a '---' ... '---' header"
    description = header.fields.get("description", "")
    assert description.strip(), f"{rel}: description is missing or empty"
    assert len(description) <= DESCRIPTION_MAX_CHARS, (
        f"{rel}: description has {len(description)} characters, the limit is 1024"
    )
    assert "<" not in description, f"{rel}: description contains '<'"
    assert ">" not in description, f"{rel}: description contains '>'"


@pytest.mark.parametrize("rel", _skill_files())
def test_r2_skill_body_has_at_most_500_lines(rel: str) -> None:
    header = _frontmatter(rel)
    assert header is not None, f"{rel}:1 does not open a '---' ... '---' header"
    assert header.body_lines <= SKILL_BODY_MAX_LINES, (
        f"{rel}: body has {header.body_lines} lines, the limit is 500"
    )


def test_r2_parser_reads_folded_and_quoted_descriptions() -> None:
    folded = _parse_fields(["name: x", "description: >", "  one", "  two"])
    quoted = _parse_fields(["name: 'x'", 'description: "a: b"'])
    assert folded == {"name": "x", "description": "one two"}
    assert quoted == {"name": "x", "description": "a: b"}


# Rule 3: exactly the listed skills (plus pdf) exist, and the AGENTS.md map names each.


@pytest.mark.parametrize("skill", SKILLS)
def test_r3_skill_exists(skill: str) -> None:
    path = SKILLS_DIR / skill / "SKILL.md"
    assert path.is_file(), f".claude/skills/{skill}/SKILL.md is missing"


@pytest.mark.parametrize("skill", SKILLS)
def test_r3_agents_md_mentions_skill(skill: str) -> None:
    assert AGENTS_MD.is_file(), "AGENTS.md is missing at the repository root"
    text = AGENTS_MD.read_text(encoding="utf-8")
    assert skill in text, f"AGENTS.md does not mention the skill {skill!r}"


def test_r3_no_extra_skills(md_files: list[str]) -> None:
    extra = sorted(_skill_dirs(md_files) - {*SKILLS, "pdf"})
    assert not extra, f"skills outside the list in .claude/skills/: {extra}"


# Rule 4: the removed files are gone and no md names them.


@pytest.mark.parametrize("rel", REMOVED)
def test_r4_removed_file_is_absent(rel: str) -> None:
    assert not (ROOT / rel).exists(), f"{rel} still exists"


def test_r4_no_md_mentions_removed_files(md_files: list[str]) -> None:
    hits = [
        f"{rel}:{number}: {removed}"
        for rel in md_files
        for number, line in enumerate(_lines(rel), start=1)
        for removed in REMOVED
        if removed in line
    ]
    assert not hits, "md files mention removed files:\n" + "\n".join(hits)


# Rule 5: every relative markdown link points at an existing file.


def _link_targets(rel: str) -> list[tuple[int, str]]:
    targets: list[tuple[int, str]] = []
    in_fence = False
    for number, line in enumerate(_lines(rel), start=1):
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for match in LINK.finditer(INLINE_CODE.sub("", line)):
            targets.append((number, match.group(1).strip("<>")))
    return targets


def _resolve(rel: str, target: str) -> Path | None:
    if not target or target.startswith("#") or SCHEME.match(target):
        return None
    path = unquote(target.split("#", 1)[0].split("?", 1)[0])
    if not path:
        return None
    if path.startswith("/"):
        return ROOT / path.lstrip("/")
    return (ROOT / rel).parent / path


def test_r5_relative_links_resolve(md_files: list[str]) -> None:
    broken = []
    for rel in md_files:
        for number, target in _link_targets(rel):
            resolved = _resolve(rel, target)
            if resolved is not None and not resolved.exists():
                broken.append(f"{rel}:{number}: {target}")
    assert not broken, "broken relative links:\n" + "\n".join(broken)


def test_r5_link_resolution_skips_external_and_anchor_links() -> None:
    assert _resolve("docs/a.md", "https://example.com/x.md") is None
    assert _resolve("docs/a.md", "mailto:someone@example.com") is None
    assert _resolve("docs/a.md", "#section") is None
    assert _resolve("docs/a.md", "../README.md#start") == ROOT / "docs" / ".." / "README.md"


# Rule 6: no history markers in AGENTS.md, CLAUDE.md, README.md, docs/ and the skills.


def _rule_zero_files() -> list[str]:
    tracked = _tracked_files("docs") + _tracked_files(".claude/skills")
    if not tracked:
        tracked = [p.relative_to(ROOT).as_posix() for p in ROOT.glob("docs/**/*") if p.is_file()]
        tracked += [p.relative_to(ROOT).as_posix() for p in SKILLS_DIR.rglob("*") if p.is_file()]
    files = [name for name in ("AGENTS.md", "CLAUDE.md", "README.md") if (ROOT / name).is_file()]
    files += [rel for rel in tracked if not rel.startswith(PDF_SKILL)]
    return sorted(set(files))


def test_r6_rule_zero_files_include_the_top_docs() -> None:
    files = _rule_zero_files()
    assert "CLAUDE.md" in files
    assert "README.md" in files
    assert not [rel for rel in files if rel.startswith(PDF_SKILL)]


def test_r6_no_history_words() -> None:
    hits = [
        f"{rel}:{number}: {match.group(0)!r}"
        for rel in _rule_zero_files()
        for number, line in enumerate(_lines(rel), start=1)
        for match in HISTORY_MARKERS.finditer(line)
    ]
    assert not hits, "history markers (rule zero):\n" + "\n".join(hits)


def test_r6_no_pr_numbers() -> None:
    hits = [
        f"{rel}:{number}: {match.group(0)!r}"
        for rel in _rule_zero_files()
        for number, line in enumerate(_lines(rel), start=1)
        for match in PR_NUMBER.finditer(line)
    ]
    assert not hits, "PR numbers (rule zero):\n" + "\n".join(hits)


def test_r6_markers_match_words_only() -> None:
    assert HISTORY_MARKERS.search("It was Replaced by X")
    assert HISTORY_MARKERS.search("no  longer used")
    assert not HISTORY_MARKERS.search("replace the value")
    assert PR_NUMBER.search("merged (#42)")
    assert PR_NUMBER.search("see PR #7")
    assert not PR_NUMBER.search("case #3 and colour #fff")


# Rule 7: no md (but the pdf skill) names Claude as an author.


def test_r7_no_md_names_claude_as_author(md_files: list[str]) -> None:
    hits = [
        f"{rel}:{number}: {match.group(0)!r}"
        for rel in md_files
        if not rel.startswith(PDF_SKILL)
        for number, line in enumerate(_lines(rel), start=1)
        for match in AUTHOR_MARKERS.finditer(line)
    ]
    assert not hits, "authorship lines in md files:\n" + "\n".join(hits)


# CodeRabbit reviews every PR against its spec issue (`.coderabbit.yaml` and the `Spec rules`
# check file, read as text: no YAML parser is among the dependencies).

CODERABBIT_CONFIG = (ROOT / ".coderabbit.yaml").read_text(encoding="utf-8")
AGENTS_MD_TEXT = " ".join(AGENTS_MD.read_text(encoding="utf-8").split())


SPEC_RULES_CHECK = ROOT / ".coderabbit" / "pre-merge-checks" / "spec-rules.md"
SPEC_RULES_INSTRUCTIONS = (
    "The issue this PR closes (`Closes #N`) is its approved spec, with numbered rules.",
    "List every numbered rule of that issue.",
    "For each, say whether the diff implements it and name the test that checks it.",
    "Fail when a rule is not implemented, when a rule has no test, or when the diff changes "
    "behaviour that no rule asks for.",
    "Fixes made for review comments within the spec's rules do not fail this check.",
    "Docs, configuration and test-only changes that a rule names count as implemented by the "
    "files the rule names.",
)
REPORT_LINE = re.compile(r"^report:.*$", re.MULTILINE)


def _spec_rules_parts() -> tuple[str, str]:
    """The check file's front matter and its whitespace-normalised body."""
    _, front, body = SPEC_RULES_CHECK.read_text(encoding="utf-8").split("---\n", 2)
    return front, " ".join(body.split())


def test_rule1_agents_md_step_is_one_spec_issue_and_one_pr() -> None:
    assert "One step is one spec issue and one PR" in AGENTS_MD_TEXT


@pytest.mark.parametrize("phrase", ["one spec issue and one PR", "Part of #N", "Closes #N"])
def test_rule1_agents_md_names_the_step_wording(phrase: str) -> None:
    assert phrase in AGENTS_MD_TEXT


def test_rule2_spec_rules_check_file_starts_with_front_matter() -> None:
    assert SPEC_RULES_CHECK.read_text(encoding="utf-8").startswith("---\n")


def test_rule2_spec_rules_check_blocks_the_merge() -> None:
    front, _ = _spec_rules_parts()
    assert re.search(r"^mode: error\s*$", front, re.MULTILINE)


def test_rule2_spec_rules_check_reports_to_the_platform() -> None:
    front, _ = _spec_rules_parts()
    assert REPORT_LINE.findall(front) in ([], ["report: platform"])


@pytest.mark.parametrize("sentence", SPEC_RULES_INSTRUCTIONS)
def test_rule2_spec_rules_check_keeps_the_instructions(sentence: str) -> None:
    _, body = _spec_rules_parts()
    assert sentence in body


def test_rule2_coderabbit_config_has_no_inline_checks() -> None:
    assert "custom_checks" not in CODERABBIT_CONFIG


@pytest.mark.parametrize(
    "block",
    [
        "reviews:\n  assess_linked_issues: true\n",
        "    issue_assessment:\n      mode: error\n",
    ],
)
def test_rule2_coderabbit_config_assesses_the_linked_issue(block: str) -> None:
    assert block in CODERABBIT_CONFIG


def test_coderabbit_reads_the_skills_as_guidelines() -> None:
    assert '  code_guidelines:\n    filePatterns:\n      - ".claude/skills/**/SKILL.md"\n' in (
        CODERABBIT_CONFIG
    )


@pytest.mark.parametrize(
    "phrase",
    [
        "an independent reviewer reads the diff",
        "CI and CodeRabbit pass, then a `Spec` rerun passes",
    ],
)
def test_agents_md_blocks_the_merge_on_the_spec_checks(phrase: str) -> None:
    assert phrase in AGENTS_MD_TEXT


# Spec format: the starting-a-step skill describes it, AGENTS.md points to it.

STARTING_A_STEP_TEXT = " ".join(
    (SKILLS_DIR / "starting-a-step" / "SKILL.md").read_text(encoding="utf-8").split()
)


def test_agents_md_points_to_the_spec_format() -> None:
    assert "a GitHub issue in the spec format of the `starting-a-step` skill" in AGENTS_MD_TEXT


@pytest.mark.parametrize(
    "phrase",
    [
        "### Spec format",
        "sections in this order: Why, What changes, Rules (numbered), Done when, "
        "Not in this step, Questions",
        "plain, short sentences; one idea per rule",
        "each rule says what behaves how, not how the code does it",
        "Leave out internal function names, line numbers, code and choices the implementer "
        "can make alone",
        "a list or a set of cases is a table",
    ],
)
def test_starting_a_step_describes_the_spec_format(phrase: str) -> None:
    assert phrase in STARTING_A_STEP_TEXT


# Noise signals (spec #62, rule 3): adding a signal is one row and its test.


def test_architecture_says_a_noise_signal_is_one_row_and_its_test() -> None:
    text = " ".join((ROOT / "docs" / "architecture.md").read_text(encoding="utf-8").split())
    assert "Adding a noise signal is one row in `core/noise_signals.py` and its test" in text


# Process (spec #67): one PR per step, the bot, the light path for docs, when the test writer works.


@pytest.mark.parametrize(
    "phrase",
    [
        "a PR changing several lanes says why",
        "Agents commit, push and open PRs as the bot",
        "agents commit as the bot",
        "a `fix/docs-[name]` branch changing only `.md` files, none of `AGENTS.md`, `CLAUDE.md`, "
        "`.claude/`, `.github/`, `.coderabbit/`, needs no spec and no break check",
        "a test writer tests a step that changes behaviour",
        "A pure refactoring has no test writer; a break no test catches goes to one for a test",
        "by the owner (never the bot)",
    ],
)
def test_agents_md_states_the_process_rules(phrase: str) -> None:
    assert phrase in AGENTS_MD_TEXT


def test_spec_rules_check_passes_docs_only_prs() -> None:
    _, body = _spec_rules_parts()
    assert "Pass without a spec when the PR's branch starts with `fix/docs-`" in body
