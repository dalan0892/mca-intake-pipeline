# Project skills

Skills that Claude Code loads for everyone who works in this repository.

| Skill | Why it is here |
|---|---|
| `pdf/` | Working with PDFs: pdfplumber text and table extraction (stage 4 parsing), OCR and page-to-image for scans, reportlab for the synthetic bank statement generator (stage 4 eval, stage 10 packages). Copied from Anthropic's skills (only whitespace normalized by pre-commit), Apache 2.0 (`pdf/LICENSE.txt`). |

Not copied on purpose:

- **claude-api** (Claude SDK, tool use, structured outputs, PDF input, prompt caching) is
  built into Claude Code and kept up to date with it; a copy here would go stale on model ids
  and prices. It loads by itself whenever code touches the Anthropic SDK.

`ruff` ignores this folder (`extend-exclude` in `pyproject.toml`): the skill scripts are
third-party code, not part of the package.

`packs/mca/SKILL.md` (stage 5) is a different thing: a skill for working with cases through
the MCP server, part of the domain pack.
