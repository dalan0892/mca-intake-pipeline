---
name: starting-a-step
description: Takes one step of the plan from an approved spec to an open pull request into main - checks the spec and the branch name, creates the feature or fix branch, builds, checks and opens the PR with the template filled in. Use when D has approved a step's spec and the work on it starts; called by hand as /starting-a-step [name] [what to build].
disable-model-invocation: true
argument-hint: "[name] [what to build]"
---

# Starting a step

Arguments: `$ARGUMENTS`. The first word is the step name; the rest describes the work. The
rules this follows are in [AGENTS.md](../../../AGENTS.md), "How a step is done" and "Lanes".

## 1. Check the spec

Build only a step whose spec D has approved. No approved spec: stop and ask for it. A spec
names, each in a line:

- what changes: files, tables, interfaces, the lane;
- numbered rules, each to be checked by at least one acceptance test;
- open questions (none left when D says "yes");
- one phrase each on: rights (role, 401 / 403, the author taken from the key), personal data
  (only ids in logs and answers), retries and races, errors (transient and quarantine),
  limits, events and logs, what was checked against the docs of an external system.

## 2. Branch

1. The name must match `^[a-z0-9._-]+$`; CI refuses anything else. If not, propose a fixed
   name and stop.
2. Make sure the working tree is clean, then:
   `git fetch origin main && git switch -c feature/[name] origin/main`
   (`fix/[name]` for a bug fix).
3. If the branch exists already, run `gh pr list --head feature/[name] --state open`. A PR
   listed: stop and ask whether to pick a new name or continue on that PR. None: switch to it.

## 3. Build

Follow the `implementing-a-step` skill: the spec exactly, only your lane's files, your own unit
tests only. The acceptance tests come from the test writer; do not look for them.

## 4. Check

```bash
make db
make check
```

Once the coordinator has merged `tests/[name]` into the branch, run only
`make lint typecheck` and `pytest [your test files]`. Fix every failure and run again.

## 5. Commit, push, open the PR

1. Small commits with Conventional Commits messages; no AI attribution lines.
2. `git push -u origin feature/[name]`
3. Write the body from [the PR template](../../../.github/pull_request_template.md): every
   section filled, the spec linked, only the checklist items that are true ticked.
4. `gh pr create --base main --head feature/[name] --title "feat: [summary]" --body-file [file]`
   with a title under 72 characters (`feat(scope): ...` and `fix: ...` work too).
5. Reply with the PR link and a two-line summary. Do not merge: the coordinator does.

## Done when

- [ ] the branch is `feature/[name]` or `fix/[name]` off `origin/main`;
- [ ] `make check` was green before the acceptance tests arrived;
- [ ] the PR is open with every template section filled and the spec linked;
- [ ] only files of your lane are in the diff (`git diff --stat origin/main`).
