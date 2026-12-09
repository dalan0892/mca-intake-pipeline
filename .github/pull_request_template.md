Closes #

## What

<!-- What changes and why. The first line names the step's approved spec issue: `Closes #N`, or
`Part of #N` for a preparatory PR that leaves the issue open; the step's last PR says `Closes #N`. -->

## How to test

<!-- Commands or steps to check the change. -->

## Checklist

- [ ] Branch is `feature/<name>` or `fix/<name>`
- [ ] PR title follows Conventional Commits (`feat: ...`, `fix: ...`)
- [ ] `Closes #N` or `Part of #N` names the spec issue D approved; the change matches it, nothing more
- [ ] Every rule of the spec has a test; database behaviour is tested on PostgreSQL
- [ ] `make check` passes locally
- [ ] Coverage is at least 90% in total and on the changed lines
- [ ] Only files of my lane changed; the PR has a `lane:<name>` label for each lane it touches
- [ ] The test writer's "what is tested" report is in this description
- [ ] Docs describe the current state only, no history
- [ ] No secrets, `.env` or OAuth tokens in the diff
