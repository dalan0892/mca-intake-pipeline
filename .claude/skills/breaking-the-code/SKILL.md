---
name: breaking-the-code
description: Runs the coordinator's break check on a step - breaks the step's code one rule at a time, runs the step's tests and records a break-to-failing-tests table for the PR. Use after the acceptance tests are merged into the feature branch and pass, before the PR goes to review.
---

# Breaking the code

A test that cannot fail checks nothing. The break check proves that every rule of the spec
has a test that notices when the rule is gone. It is the coordinator's step in
[AGENTS.md](../../../AGENTS.md), "How a step is done" (step 4).

## Steps

1. **Start green.** On `feature/[step]` with the acceptance tests merged (a pure refactoring has
   none: run the existing tests of the code it changes):

   ```bash
   make db
   REQUIRE_DB=1 PYTHONPATH=$PWD/src pytest tests/acceptance/test_[step]_acceptance.py [unit test files] -q
   ```

2. **List the breaks** before touching code, one or more per numbered rule of the spec:
   - remove the check (delete the `if`, return early, skip the call);
   - invert or shift a condition (`>=` to `>`, a limit by one);
   - for a bug fix, bring back the original bug;
   - drop a write (an event, a row, a commit of the router) or write it twice.
3. **For each break**, on a clean tree:
   1. make the one edit in the step's code;
   2. run the step's tests and count the failures;
   3. undo it: `git checkout -- [file]`, and check `git status` is clean.
   Never commit a break.
4. **Judge.** Every break must fail at least one test. A break that fails nothing means the
   rule is not tested: send it to the test writer as "rule N: breaking [what] fails no test",
   without the code. A break that fails only tests of another rule is worth a note too.
   On a pure refactoring the test writer is called only for such breaks.
5. **Repeat** after new tests arrive, for the breaks that failed nothing.

## The table for the PR

Put it in the PR description, under the test writer's report:

```
| Rule | Break | Tests failing |
|---|---|---|
| 1 | closed-case check removed in services/decisions.py | 3 |
| 2 | confidence threshold 0.8 -> 0.79 | 1 |
| 3 | event not recorded | 0 -> sent to the test writer |
```

## Done when

- [ ] every numbered rule has at least one break;
- [ ] every break fails at least one test (after the test writer's additions);
- [ ] the working tree is clean and no break is committed;
- [ ] the table is in the PR description.
