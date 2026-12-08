---
name: adding-an-api-route
description: Adds a FastAPI route the way this repository splits it - the rule as a service function over a session with an explicit actor, a thin router that only parses, calls, commits and answers, role rights checked by API key, and service errors mapped in one handler. Use when a step adds or changes an endpoint under src/mca_intake/api.
---

# Adding an API route

The rules are in [AGENTS.md](../../../AGENTS.md), "Forbidden" (keys, secrets, content in
errors) and "Python conventions". How the API is built, with the role matrix, is in
[docs/architecture.md](../../../docs/architecture.md), "API rules".

## Steps

1. **Write the rule as a service** in `src/mca_intake/services/[area].py`:
   - a function with the session first and the author as a keyword `actor: Role` when it
     records a decision, a flag or an event;
   - request and answer models are pydantic models in the same module;
   - it raises only project exceptions from `errors.py` (`NotFoundError`, `ConflictError`,
     `ValidationFailed`, ...), never `HTTPException`, and never commits;
   - events go only through `services/events.py` (`record_event`) with their payload model;
   - a repeated call creates nothing twice: find the idempotency key first.
2. **Write the router** in `src/mca_intake/api/[area].py`. It imports neither `db` nor
   `sqlalchemy` (import-linter fails otherwise). The whole body:

   ```python
   @router.post("/things/{thing_id}", status_code=status.HTTP_201_CREATED)
   def post_thing(thing_id: uuid.UUID, body: ThingIn, session: SessionDep, role: RoleDep) -> ThingOut:
       """Record a thing: 201 when written, 200 when it repeats the stored one."""
       result = things.record_thing(session, thing_id, body, actor=role)
       session.commit()
       return result
   ```

3. **Set the role rights.** The router has `dependencies=[Depends(current_role)]`; limit a
   route with `require_role(Role.AGENT, Role.HUMAN, action="...")` from `api/auth.py`, or
   `forbid(request, role, "...")` when the right depends on the body. The 403 detail reads
   `role [role] may not [action]`.
4. **Register** the router with `app.include_router(...)` in `api/app.py`.
5. **Map a new exception** to its status in `ERROR_STATUS` of `api/app.py` only when it is a
   new class; the detail is the exception's message, so it names ids, never content.
6. **Write the tests** (see the `writing-tests` skill), one per behaviour:
   - the success answer and the rows written;
   - a repeated call writes nothing new;
   - 401 without a key and 403 for each role outside the matrix;
   - each error status the service can raise, with nothing written.
7. **Update the docs** through the coordinator: the route, its rights row and its errors in
   `docs/architecture.md`, "API keys and roles" and "Rules".

## Check

```bash
make db
make lint typecheck rules
REQUIRE_DB=1 pytest tests/test_api_[area].py tests/test_services_[area].py -q
```

## Done when

- [ ] the rule lives in `services/`, the router only parses, calls, commits and answers;
- [ ] every role of the matrix is tested (allowed, 403) and a missing key gives 401;
- [ ] a repeated call creates nothing twice;
- [ ] no email content in error details, logs or exception messages (`make rules`);
- [ ] the route and its rights are in `docs/architecture.md`.
