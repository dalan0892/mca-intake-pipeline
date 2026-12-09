---
name: starting-a-step
description: Takes one step of the plan from an approved spec to a branch ready for the coordinator's pull request - checks the spec and the branch name, creates the feature or fix branch, builds, checks and commits, and lists what the PR description needs. Use when D has approved a step's spec and the work on it starts; called by hand as /starting-a-step [name] [what to build].
disable-model-invocation: true
argument-hint: "[name] [what to build]"
---

# Starting a step

Arguments: `$ARGUMENTS`. The first word is the step name; the rest describes the work. The
rules this follows are in [AGENTS.md](../../../AGENTS.md), "How a step is done" and "Lanes".

## 1. Check the spec

Every change (feature, fix, refactoring, tests, docs, config) is a step, and every step has its
spec in a GitHub issue; a small fix gets a short spec, but still an issue. Read it with
`gh issue view [N] --comments`. Build only when the issue is open and D has approved it: a
comment from the owner's account whose first line is `yes` or `да`, written after the last edit
of the issue body. A change of scope needs a new approval comment after the edit; fixes for
review comments within the spec belong to the same issue and need none. A step that needs a
preparatory PR (a lane-map entry before the file it owns, for example) keeps one issue: the
preparatory PR says `Part of #N` and leaves the issue open, the step's last PR says `Closes #N`.
No issue or no approval: stop and ask for it. A spec has these sections: why, what changes, numbered rules,
done when, questions. It names, each in a line:

- what changes: files, tables, interfaces, the lane;
- numbered rules, each to be checked by at least one acceptance test;
- open questions (none left when D approves);
- one phrase each on: rights (role, 401 / 403, the author taken from the key), personal data
  (only ids in logs and answers), retries and races, errors (transient and quarantine),
  limits, events and logs, what was checked against the docs of an external system.

## 2. Branch

1. The name must match `^[a-z0-9._-]+$`; CI refuses anything else. If not, propose a fixed
   name and stop.
2. Make sure the working tree is clean and fetch: `git fetch origin main`.
3. Check whether the branch exists: `git branch -a --list '*feature/[name]'`. If it does, run
   `gh pr list --head feature/[name] --state open`. A PR listed: stop and ask whether to pick a
   new name or continue on that PR. None: `git switch feature/[name]` and go on.
4. Otherwise create it: `git switch -c feature/[name] origin/main` (`fix/[name]` for a bug fix).

## 3. Build

Follow the `implementing-a-step` skill: the spec exactly, only your lane's files, your own unit
tests only. The acceptance tests come from the test writer; do not look for them.

## 4. Check

```bash
make db
make check
```

Once the coordinator has merged `tests/[name]` into the branch, follow "How a step is done"
(check) in `AGENTS.md`. Fix every failure and run again.

## 5. Commit and hand over

1. Small commits with Conventional Commits messages (`feat: ...`, `feat(scope): ...`,
   `fix: ...`).
2. Report to the coordinator: the branch, the commit sha, each rule of the spec and where it is
   built, the check results. Do not push or open the PR yourself.
3. The coordinator pushes and opens the PR into `main` with a title under 72 characters and a
   body from [the PR template](../../../.github/pull_request_template.md): `Closes #N` with the
   spec's issue on the first line, or `Part of #N` for a preparatory PR (CI check `Spec` fails
   without it, or when the issue is closed or not approved; the owner's comment on the issue
   reruns `Spec` on every open PR naming it, nobody reruns it by hand), every section filled, the test writer's "what is tested" report and the break table (see
   the `breaking-the-code` skill), only the checklist items that are true ticked.
4. Nobody but the coordinator merges.

## Done when

- [ ] the branch is `feature/[name]` or `fix/[name]` off `origin/main`;
- [ ] `make check` was green before the acceptance tests arrived;
- [ ] only files of your lane are in the diff (`git diff --stat origin/main`);
- [ ] the coordinator has the report it needs to open the PR.
