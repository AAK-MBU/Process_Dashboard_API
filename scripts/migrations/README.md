# Database migrations

Tables are created at startup by SQLModel's `create_all`, which only creates
missing tables. Changes to an existing table (new columns, new indexes) are
applied by hand with the numbered, idempotent SQL Server scripts in this folder,
in number order, before deploying the code that needs them:

```bash
sqlcmd -S <server> -d <database> -U <user> -P <password> -C -i scripts/migrations/<file>.sql
```

Each script checks before it changes anything, so running it twice is safe.

| Script | Required by |
|---|---|
| `002_add_sbsys_case_id_to_process_run.sql` | `process_run.sbsys_case_id` (v1 and v2 fail without it) |
