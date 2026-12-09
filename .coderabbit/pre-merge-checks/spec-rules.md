---
id: spec-rules
name: Spec rules
mode: error
---

The issue this PR closes (`Closes #N`) is its approved spec, with numbered rules.
List every numbered rule of that issue. For each, say whether the diff implements it
and name the test that checks it.
Fail when a rule is not implemented, when a rule has no test, or when the diff changes
behaviour that no rule asks for. Fixes made for review comments within the spec's rules
do not fail this check. Docs, configuration and test-only changes that a rule names
count as implemented by the files the rule names.
Pass without a spec when the PR's branch starts with `fix/docs-` and it changes only `.md`
files, none of them `AGENTS.md`, `CLAUDE.md` or under `.claude/`, `.github/`, `.coderabbit/`.
