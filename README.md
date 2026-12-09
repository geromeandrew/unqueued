# Unqueued

## Database migrations

Alembic manages Unqueued's tables in PostgreSQL, including on Supabase. Set
`DATABASE_URL` in your shell or in `.env` to a PostgreSQL connection string for
the database you want to migrate. Use a database role that owns the application
tables or can create and alter them.

For a database where the Unqueued tables have yet to be created, run:

```powershell
uv run alembic upgrade head
uv run alembic current
```

For a local database that already has the original Supabase migration, verify
that all four tables and their constraints and row-level security match
revision `0001` before running `uv run alembic stamp 0001`. Stamping records the
revision without executing its SQL.

### Generate a migration from the models

With `DATABASE_URL` pointing to a development database at the current revision,
edit the models in `app/models.py` and run:

```powershell
uv run alembic revision --autogenerate -m "describe the schema change"
```

Review the new revision in `migrations/versions/`. Write explicit operations for
renames, table removals, data backfills, and row-level security changes. Apply
the migration locally with `uv run alembic upgrade head` and commit it with the
model changes. For deployment, run `uv run alembic upgrade head` against the
target database.

`supabase start` can still run the local Supabase stack. After a local Supabase
database reset, run Alembic against the local database to recreate Unqueued's
tables.
