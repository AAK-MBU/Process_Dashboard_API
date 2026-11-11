-- Adds process_run.sbsys_case_id: the SBSYS case a run belongs to.
--
-- MUST be run before deploying a version whose ProcessRun model has
-- sbsys_case_id. The ORM selects every mapped column, so without this column
-- every query on process_run fails, in /api/v1 as well as /api/v2.
-- SQLModel's create_all only creates missing tables; it never adds columns or
-- indexes to an existing table, so this is not applied at startup.
--
--   sqlcmd -S <server> -d <database> -U <user> -P <password> -C -i scripts/migrations/002_add_sbsys_case_id_to_process_run.sql
--
-- Idempotent: the column and the index are only created when missing. The
-- column type and index name match what create_all produces for a new database.

IF COL_LENGTH('dbo.process_run', 'sbsys_case_id') IS NULL
    ALTER TABLE dbo.process_run ADD sbsys_case_id VARCHAR(100) NULL;
GO

-- Access check (EXISTS on mock_sbsys_case_access) and the sbsys_case_id filter/sort.
IF NOT EXISTS (SELECT 1 FROM sys.indexes
               WHERE name = 'ix_process_run_sbsys_case_id'
                 AND object_id = OBJECT_ID('dbo.process_run'))
    CREATE INDEX ix_process_run_sbsys_case_id ON dbo.process_run (sbsys_case_id);
GO
