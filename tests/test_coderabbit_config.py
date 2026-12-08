"""`.coderabbit.yaml`: CodeRabbit reviews every PR against the spec issue it closes.

The file is read as text: the repository has no YAML parser among its dependencies, and each
rule is one fixed block of the file.
"""

from pathlib import Path

import pytest

CONFIG = (Path(__file__).resolve().parents[1] / ".coderabbit.yaml").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "block",
    [
        pytest.param("reviews:\n  assess_linked_issues: true\n", id="rule1-assess-linked-issues"),
        pytest.param(
            "    issue_assessment:\n      mode: error\n", id="rule1-issue-assessment-is-an-error"
        ),
        pytest.param(
            "      - name: Spec rules\n        mode: error\n        uses_linked_issues: true\n",
            id="rule2-spec-rules-check",
        ),
        pytest.param(
            '    filePatterns:\n      - ".claude/skills/**/SKILL.md"\n', id="rule3-skills-read"
        ),
    ],
)
def test_coderabbit_config_has_the_spec_block(block: str) -> None:
    assert block in CONFIG


@pytest.mark.parametrize(
    "phrase",
    ["numbered rule", "name the test", "no rule asks for", "review comments within the spec"],
)
def test_spec_rules_check_instructions_name_what_fails(phrase: str) -> None:
    assert phrase in CONFIG
