---
name: adding-an-exam-case
description: Adds an exam case - synthetic .eml fixtures built by the deterministic generator from licensed public templates, an expected.json written before any run, and a README for the case. Use when the exam lane adds an intake case or a filter exam case under tests/fixtures.
---

# Adding an exam case

The exam lane owns `tests/fixtures/`, `tests/exam/` and the exam script and never touches
application code ([AGENTS.md](../../../AGENTS.md), "Lanes"). The fixtures, the story and the
template sources are described in [tests/fixtures/README.md](../../../tests/fixtures/README.md);
the `expected.json` format is the docstring of `tests/exam/expected.py`.

## Steps

1. **Pick the case and its number.** An intake case is `case_NN/`; a filter exam case is the
   next free `filter/NN/` (numbered consecutively from `01`).
2. **Write `expected.json` first,** from the rule the case checks, before the case runs
   through any code under test: the decisions (or the `filter` list of outcome, reason and candidates
   per file and run), `given` (stored emails, `after`), and the rows of each table. Cases are
   named by letters (A, B); row counts are exact, fields a subset. Never fill it in from a run.
3. **Choose a template** with a license from the list in `tests/fixtures/README.md` (CPython
   test data, Sisimai set-of-emails, MimeKit test data, RFC examples). Copy only header names
   and the MIME skeleton; every value is ours. A new source needs its license added to that
   list.
4. **Add the email to the generator,** never by hand:
   - intake cases: `tests/fixtures/_generator/gen.py`;
   - filter cases: `tests/fixtures/_generator/filter_exam.py`, which reuses the PDF helpers of
     `gen.py` and never writes its files.
   Everything is fictional (`.example` domains); every PDF and image is marked SAMPLE /
   SYNTHETIC and lives only inside the `.eml`. Seeds are fixed so the output is deterministic.
5. **Generate:**

   ```bash
   pip install -e ".[fixtures]"
   python -I tests/fixtures/_generator/filter_exam.py   # or gen.py for intake cases
   git status tests/fixtures                            # only the new case's files change
   ```

   It needs `DejaVuSans-Bold.ttf` where Pillow finds it. Existing files must stay
   byte-identical; if they change, stop and find why.
6. **Write the case's `README.md`** in the shape of the others: the email, what it checks,
   the files in order, the database before, the expected outcome per file and run, the state
   after, the template and its license.
7. **Fill in the sha256 values** of the attachments in `expected.json` from the generated
   files (`shasum -a 256`), and nothing else from the output.
8. **Check:**

   ```bash
   make db
   REQUIRE_DB=1 pytest tests/test_exam_fixtures.py tests/test_exam_expected.py tests/test_filter_cases.py -q
   ```

   A filter case that disagrees with the filter is a finding for the coordinator, not a
   reason to change `expected.json`.

## Done when

- [ ] `expected.json` was written before the first run and changed only for sha256 values;
- [ ] the emails come from the generator, and a rerun is byte-identical;
- [ ] the case has a `README.md` naming its template and license;
- [ ] the fixture tests pass; only files under `tests/fixtures/` and `tests/exam/` changed.
