---
name: implementing-a-step
description: Builds the code of an approved step spec as the implementer, in one lane, without seeing the acceptance tests, and checks it until green. Use when given the implementer role for a step, or when asked to build what a spec describes on a feature or fix branch.
---

# Implementing a step

The implementer turns an approved spec into code. The rules are in
[AGENTS.md](../../../AGENTS.md): "How a step is done", "Lanes", "Forbidden" and "Python
conventions". The design is in [docs/architecture.md](../../../docs/architecture.md).

## Steps

1. **Read the spec** to the end and list its numbered rules. Anything unclear goes to the
   coordinator as a question; do not guess and do not widen the scope.
2. **Check the lane.** List the files the spec needs (`git ls-files [paths]`) and compare them
   with `.github/lanes.toml`. A file outside your lane: stop and ask the coordinator.
3. **Branch** `feature/[step]` off `origin/main` (see the `starting-a-step` skill), or work on
   the branch the coordinator names.
4. **Stay blind to the acceptance tests.** Never open the `tests/[step]` branch, another
   worktree, or a file the test writer is writing. The spec is the only thing you share.
5. **Build rule by rule.** For each numbered rule, the smallest code that does it:
   - a rule of the intake goes in a service (`services/`), a router stays HTTP only (see the
     `adding-an-api-route` skill);
   - a schema change follows the `adding-a-migration` skill;
   - a new event type or field starts in `domain.py` (a shared file: through the coordinator).
6. **Write your own unit tests** next to the code's lane (`tests/test_[module]*.py`), one per
   behaviour (see the `writing-tests` skill). They do not count as acceptance tests.
7. **Check** until green:

   ```bash
   make db
   make check
   ```

   In a worktree, run pytest with `PYTHONPATH=$PWD/src` so it uses the worktree's code.
8. **After the coordinator merges the acceptance tests** into the branch, run only
   `make lint typecheck` and `pytest [your test files]`, never the whole suite. Failures come
   from the coordinator as "test N (rule N) fails: expected X, got Y": fix the code to match
   the spec. If you think the test reads the spec wrongly, say so to the coordinator with the
   rule's text; do not ask to see the test.
9. **Commit** with a Conventional Commits message, without AI attribution lines. Push and open
   the PR only when the coordinator asks.

## Hand-off

Report to the coordinator in at most 20 lines: the commit sha, the files changed, each rule of
the spec with where it is built, the check results, and what you could not do.

## Done when

- [ ] every numbered rule is built, nothing beyond the spec;
- [ ] `make check` is green (or, after the merge, `make lint typecheck` and your tests);
- [ ] coverage of the changed lines is at least 90% (`make test && make diff-cover`);
- [ ] `git diff --stat origin/main` shows only files of your lane;
- [ ] no `# noqa`, `type: ignore` or `# nosemgrep` without a comment why;
- [ ] docs touched by the change still describe only the current state.
