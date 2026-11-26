# Database migrations

Schema changes are Alembic migrations in `migrations/` at the repository root. Run
`alembic upgrade head` before deploying a new version; mark an existing 2.18.0
database with `alembic stamp 0001_baseline` once first. See the README section
"Database migrations (Alembic)".
