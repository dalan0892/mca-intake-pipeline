---
description: Build a feature on its own branch and open a PR into main
argument-hint: <name> [what to build]
---

Build a new feature from a `feature/` branch to an open pull request.

Arguments: `$ARGUMENTS`. The first word is the feature name; anything after it describes
the work. Build only a step whose spec D has approved; if there is no approved spec, stop and
ask for it before writing code.

1. **Check the name.** It must match `^[a-z0-9._-]+$` (CI rejects anything else). If it
   does not, propose a fixed name and stop.
2. **Branch.** Make sure the working tree is clean, then:
   `git fetch origin main && git switch -c feature/<name> origin/main`.
   If the branch exists already, run `gh pr list --head feature/<name> --state open` first.
   If it lists a PR, stop and ask whether to pick a new name or continue on that PR;
   otherwise switch to the branch.
3. **Do the work.** Build exactly the spec and follow `CLAUDE.md` ("What is forbidden"):
   change only files of your lane, money only in code, no sending without approval, no
   MCA-specific logic in the core, no secrets. Write only your own unit tests; the
   acceptance tests come from the isolated test writer, and you do not look for or read
   them. Keep coverage of new code at 90% or more.
4. **Check.** Run `make db`, then `make check` (without PostgreSQL the database tests are
   skipped). If the acceptance tests are already merged into the branch, run only
   `make lint typecheck` and your own test files instead; the coordinator runs the full
   check. Fix every failure and run it again until it passes. Never
   skip, delete or weaken a test to make it pass.
5. **Commit and push.** Small commits with Conventional Commits messages, then
   `git push -u origin feature/<name>`.
6. **Open the PR** into `main`:
   - title: `feat: <short summary>` (or `feat(scope): ...`), under 72 characters;
   - body: fill every section of `.github/pull_request_template.md` (What, How to test,
     Checklist) and tick only the checklist items that are actually true;
   - `gh pr create --base main --head feature/<name> --title "..." --body-file <file>`.
7. Reply with the PR link and a two-line summary of what changed. Do not merge yourself:
   the PR is merged once the coordinator review is passed, CI is green and every CodeRabbit
   comment is handled.
