---
name: writing-tests
description: Shows how to write short, focused pytest tests in this repository - shared factories, pairwise parametrize, one behaviour per test, no logic in asserts, PostgreSQL for database behaviour. Use when writing or reviewing any test, acceptance or unit, and when a test file grows long or repetitive.
---

# Writing tests

The rules on tests are in [AGENTS.md](../../../AGENTS.md), "Python conventions" (item 8),
"Forbidden" (no network, no mocked PostgreSQL) and "Database".

## How many tests

- **One test file per module**, `tests/test_[package]_[module].py`; a step adds its tests there.
- **One to three tests per spec rule:** boundary and typical values, not every value. Test from
  outside the module (its public functions or the API), so a refactoring keeps the tests.
- **A PR that removes tests proves nothing is lost:** coverage stays at least 90% and the
  mutants killed (nightly scope) are not fewer than on `main`; the PR shows both numbers.
  Other PRs leave the mutation run to the nightly job.

## Shape of a test

- **One behaviour per test.** The name says the behaviour:
  `test_reply_links_to_case_by_thread_key`, not `test_inbound_3`.
- **Aim for a body of 5 to 15 lines:** arrange with factories, one action, then the asserts.
  A longer body is a sign to move setup into a factory or split the test.
- **No logic in asserts:** no loops, `if` or computed expectations; write the expected value
  out. `assert response.json() == {"id": item_id, "duplicate": True}`.
- **Assert the whole outcome** the behaviour promises: status, body, and the database rows
  it writes or does not write.

## Test data

- Inputs come from `tests/factories.py`: `email(...)`, `post_email(client, ...)`,
  `seed_case(session, ...)`, `seed_email(...)`, `seed_flag(...)`, `bearer(role)`,
  `new_message_id()`, `ListSource`. Override only the fields the test is about.
- A helper two test files need goes into `tests/factories.py` (test writer's lane), a fixture
  two test files need into `tests/conftest.py`; a helper for one file stays a short function
  in that file. No function name (other than `test_*`) is defined at module level in two files
  under `tests/`: a helper of one file that differs from a shared one gets its own name.
- Factories build inputs only; they hold no assertions about behaviour, apart from the shared
  check `assert_invalid`.
- Exam emails are read from `tests/fixtures/` (`FIXTURES` in the factories).

## Parametrize

- Parametrize over the values that change the outcome, with an `id` per case.
- **One or two parameters:** write the cases out by hand, one per value that takes another
  code path, never the full cross product of two lists.
- **Three or more independent parameters:** take the cases from `covertable` (pairwise: each
  pair of values at least once), with constraints for combinations that cannot happen.
- **Boundary values are always listed explicitly** (for example 31, 32 and 33 for a limit of
  32), in a hand-written list or as values of a factor.
- `covertable.make` is deterministic: its default sorter orders pairs by a hash of their
  positions, so the same factors give the same rows on every run. Leave `sorter` at its
  default (never `sorters.random`); `salt="..."` gives another fixed order when needed.

```python
from covertable import make
from covertable.shortcuts import Constraint

FACTORS = {"method": ["GET", "POST"], "status": [429, 500, 503], "body": [None, "{}", "[]"]}
c = Constraint()
NO_GET_BODY = c.or_(c.eq("$method", "POST"), c.eq("$body", None))  # a GET sends no body
CASES = [
    tuple(row[name] for name in FACTORS) for row in make(FACTORS, constraints=[NO_GET_BODY])
]

@pytest.mark.parametrize(("method", "status", "body"), CASES)
def test_unavailable_api_raises(method: str, status: int, body: str | None) -> None: ...
```

  For `dict` factors `make` returns one `dict` per row in no fixed key order, so build the
  tuple by factor name as above. For `list` factors it returns one `list` in factor order,
  so without constraints `make([methods, statuses, bodies])` goes to `parametrize` as it is.
- A rule over a whole class of inputs is a property test in `tests/properties/`.

## Database and the API

- Database behaviour runs on PostgreSQL ("Database" in `AGENTS.md`): mark the test
  (`@pytest.mark.db` or `pytestmark = pytest.mark.db`) and use the `session` or `api_app`
  fixtures of `tests/conftest.py`.
- Call the API through `TestClient(api_app)` with `bearer(role)` headers.

## Running

```bash
make db
pytest tests/test_x.py -q                      # one file
REQUIRE_DB=1 pytest tests/test_x.py -q         # fail instead of skip without PostgreSQL
pytest tests/test_x.py --cov=mca_intake --cov-report=term-missing
```

## Done when

- [ ] every test fails without the behaviour it names (break the code once to see it);
- [ ] test bodies are short (aim for 5 to 15 lines), and no assert computes its expectation;
- [ ] shared inputs come from `tests/factories.py`;
- [ ] `make lint` and mypy pass on the test files.
