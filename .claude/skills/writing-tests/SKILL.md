---
name: writing-tests
description: Shows how to write short, focused pytest tests in this repository - shared factories, pairwise parametrize, one behaviour per test, no logic in asserts, PostgreSQL for database behaviour. Use when writing or reviewing any test, acceptance or unit, and when a test file grows long or repetitive.
---

# Writing tests

The rules on tests are in [AGENTS.md](../../../AGENTS.md), "Python conventions" (item 8),
"Forbidden" (no network, no mocked PostgreSQL) and "Database".

## Shape of a test

- **One behaviour per test.** The name says the behaviour:
  `test_reply_links_to_case_by_thread_key`, not `test_inbound_3`.
- **Body of 5 to 15 lines:** arrange with factories, one action, then the asserts.
- **No logic in asserts:** no loops, `if` or computed expectations; write the expected value
  out. `assert response.json() == {"id": item_id, "duplicate": True}`.
- **Assert the whole outcome** the behaviour promises: status, body, and the database rows
  it writes or does not write.

## Test data

- Inputs come from `tests/factories.py`: `email(...)`, `post_email(client, ...)`,
  `seed_case(session, ...)`, `seed_email(...)`, `seed_flag(...)`, `bearer(role)`,
  `new_message_id()`, `ListSource`. Override only the fields the test is about.
- A helper two test files need goes into `tests/factories.py` (test writer's lane); a helper
  for one file stays a short function in that file.
- Factories build inputs only; they hold no assertions about behaviour.
- Exam emails are read from `tests/fixtures/` (`FIXTURES` in the factories).

## Parametrize

- Parametrize over the values that change the outcome, with an `id` per case.
- Several independent dimensions: cover them **pairwise** (each pair of values once), not the
  full cross product. Three roles by four routes is a table of the cases that matter, not
  twelve generated tests.
- A rule over a whole class of inputs is a property test in `tests/properties/`.

## Database and the API

- Database behaviour runs on PostgreSQL: mark the test (`@pytest.mark.db` or
  `pytestmark = pytest.mark.db`) and use the `session` or `api_app` fixtures of
  `tests/conftest.py`; each test runs in a transaction that is rolled back.
- Call the API through `TestClient(api_app)` with `bearer(role)` headers.
- External services (Gmail, Drive, HubSpot, Sheets, Claude) are mocked; nothing goes to the
  network.

## Running

```bash
make db
pytest tests/test_x.py -q                      # one file
REQUIRE_DB=1 pytest tests/test_x.py -q         # fail instead of skip without PostgreSQL
pytest tests/test_x.py --cov=mca_intake --cov-report=term-missing
```

## Done when

- [ ] every test fails without the behaviour it names (break the code once to see it);
- [ ] no test body is longer than 15 lines, and no assert computes its expectation;
- [ ] shared inputs come from `tests/factories.py`;
- [ ] `make lint` and mypy pass on the test files.
