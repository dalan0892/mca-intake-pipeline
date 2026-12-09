---
name: writing-acceptance-tests
description: Writes the acceptance tests of a step from its approved spec alone, on a tests branch, one or more per numbered rule, and hands in the what-is-tested report. Use when given the test writer role for a step, or when surviving mutants or failing nightly property examples come back as work.
---

# Writing acceptance tests

The test writer checks the spec, not the code. The rules are in
[AGENTS.md](../../../AGENTS.md), "How a step is done" (step 3) and "Lanes" (test writer).

The test writer is called for a step that changes behaviour. A pure refactoring has none; the
coordinator's break check sends a break that no test catches here, as a rule to test.

## Steps

1. **Read the spec** and number its rules. The spec is the only contract; read `main`'s existing
   code only for its interfaces, never the step's implementation: never open `feature/[step]`,
   another worktree or the implementer's diff, never ask the implementer anything. An unclear
   rule goes to the coordinator.
2. **Branch** off `main`: `git fetch origin main && git switch -c tests/[step] origin/main`.
3. **Plan** one to three tests per rule before writing: the input, the call, the expected
   answer and database rows; boundary and typical values, the edges the spec names (limits,
   roles, repeats, errors). Check from outside the module: its public functions or the API.
4. **Write** the tests in the test file of the module the step changes, one file per module
   (`tests/test_[package]_[module].py`), next to the tests already there; never a new file in
   `tests/acceptance/`. Follow the `writing-tests` skill:
   - each test name or docstring names its rule, for example
     `test_rule3_closed_case_gives_409`;
   - database behaviour runs on PostgreSQL: `pytestmark = pytest.mark.db`, the `session` and
     `api_app` fixtures of `tests/conftest.py`;
   - inputs come from `tests/factories.py`; add a factory there when two files need it.
5. **Property tests**, when a rule holds for a whole class of inputs (any email, any order),
   go in `tests/properties/` with hypothesis; they run with the `ci` profile on PRs.
6. **Lint** so no lint output ever shows the tests to the implementer:

   ```bash
   make lint
   ```

   The tests may fail against `main`: the code does not exist yet.
7. **Commit** on `tests/[step]`. Do not open a PR: the coordinator merges the branch into
   `feature/[step]`.

## The "what is tested" report

At most 30 lines, for the PR description:

```
Rule 1 (closed case gives 409): test_rule1_... - link, new case and noise on a closed case.
Rule 2 (...): ...
Not checked on purpose: ... (why)
```

## When a test fails on the implementer's branch

The coordinator sends "test N (rule N) fails: expected X, got Y". Reread the rule. If the test
reads the spec wrongly, fix the test; if it reads it rightly, say so with the rule's text.

## Mutants and nightly examples

A surviving mutant (from `mutation.yml`) or a failing property example (from
`properties-nightly.yml`, with its reproduction blob) is a missing test: add the smallest test
that kills it, then rerun `pytest [file]`.

## Done when

- [ ] every numbered rule has at least one test named after it;
- [ ] `make lint` passes on the branch;
- [ ] only files under `tests/` changed;
- [ ] the report is written, with what is deliberately not checked.
