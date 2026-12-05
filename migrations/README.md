# Migrations

Alembic migrations for the tables in `src/mca_intake/db/models.py`.

- `make migrate` applies all migrations (`alembic upgrade head`).
- `make migration name=add_something` generates a new one from the difference between the
  models and the database. Read the generated file before committing it: autogenerate
  misses renames (it emits a drop and an add) and changes to server defaults.
- `tests/test_migrations.py` applies every migration to an empty database and fails if the
  models and the schema differ, so a forgotten migration does not pass CI.
