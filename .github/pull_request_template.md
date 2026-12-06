## What

<!-- What changes and why. Link the approved spec of the step. -->

## How to test

<!-- Commands or steps to check the change. -->

## Checklist

- [ ] Branch is `feature/<name>` or `fix/<name>`
- [ ] PR title follows Conventional Commits (`feat: ...`, `fix: ...`)
- [ ] The change matches the approved spec, nothing more
- [ ] Every rule of the spec has a test; database behaviour is tested on PostgreSQL
- [ ] `make check` passes locally
- [ ] Coverage of new code is at least 90%
- [ ] Only files of my lane changed (see `CONTRIBUTING.md`)
- [ ] Docs describe the current state only, no history
- [ ] No secrets, `.env` or OAuth tokens in the diff
