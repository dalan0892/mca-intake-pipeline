@AGENTS.md

# Claude Code specifics

The rules are in `AGENTS.md` (imported above). Only what is particular to Claude Code is here.

- After every edit of a `.py` file, a hook in `.claude/settings.json` runs ruff and mypy on that
  file. Fix what it reports before moving on.
- `.claude/settings.json` denies reading `.env`, `credentials.json` and `token.json`.
- In a git worktree (`.claude/worktrees/[name]`) the installed package still points at the
  main checkout's `src/`. Run tests and tools there with `PYTHONPATH=[worktree]/src`, for
  example `PYTHONPATH=$PWD/src pytest tests/test_x.py`.
- Project skills live in `.claude/skills/` and are called as `/[name]`, for example
  `/starting-a-step`; the table in `AGENTS.md`, "Docs and skills", says which to use when.
