---
name: adding-a-migration
description: Changes the PostgreSQL schema the way this repository requires - a model change in db/models.py plus a reviewed Alembic migration in the same PR, with CHECK values from domain.py. Use when a step adds or changes a table, column, constraint or index; only the API and database lane does this.
---

# Adding a migration

The rules are in [AGENTS.md](../../../AGENTS.md), "Database" and "Lanes" (only the API and
database lane changes the schema). The tables are described in
[docs/architecture.md](../../../docs/architecture.md), "Database".

## Steps

1. **Start from the types.** A new status, kind or event type is a `StrEnum` value in
   `src/mca_intake/domain.py`; a new event type also gets its payload model in
   `EVENT_PAYLOADS`. `domain.py` is shared: ask the coordinator for the change.
2. **Change the model** in `src/mca_intake/db/models.py`:
   - statuses are `String` columns with a CHECK whose values come from the `StrEnum`, never a
     PostgreSQL enum type;
   - leave constraint and index names to `NAMING_CONVENTION`; do not name them by hand;
   - timestamps are timezone-aware.
3. **Generate** against a database at head:

   ```bash
   make db
   make migrate
   make migration name=add_[what]
   ```

   The file lands in `migrations/versions/` as `[date]_[rev]_[slug].py`.
4. **Read the generated file** line by line. Autogenerate misses or gets wrong:
   - a rename (it writes a drop and an add: rewrite as `op.alter_column(..., new_column_name=...)`
     or `op.rename_table`);
   - a server-default change and a CHECK constraint's text (write them by hand);
   - data that existing rows need (backfill before a `NOT NULL`).
   Make `downgrade()` undo exactly what `upgrade()` does.
5. **Apply and roll back** once on the dev database:

   ```bash
   make migrate
   alembic downgrade -1 && alembic upgrade head
   ```

6. **Check that models and migrations agree:**

   ```bash
   REQUIRE_DB=1 pytest tests/test_migrations.py tests/test_db_models.py -q
   ```

   `tests/test_migrations.py` fails on any difference between the two.
7. **Test the new constraint** with a `db`-marked test that writes a row breaking it and
   expects `IntegrityError` (see the `writing-tests` skill).
8. Commit the model and the migration together in one commit of the step's PR.

## Done when

- [ ] one migration per schema change, in the same PR as the model change;
- [ ] `upgrade` and `downgrade` both run, and `tests/test_migrations.py` passes;
- [ ] every CHECK takes its values from a `StrEnum` of `domain.py`;
- [ ] no hand-named constraints; no PostgreSQL enum types;
- [ ] the table list in `docs/architecture.md` describes the new schema (through the
      coordinator).
