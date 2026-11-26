"""Tjek af, at SQL kan køre på SQL Server, selv om testene kører på SQLite.

``assert_mssql_compatible`` oversætter en SQLAlchemy-sætning med SQL Server-dialekten
(det fanger fx OFFSET uden ORDER BY) og parser resultatet som T-SQL med ``sqlglot``.
``assert_tsql_parses`` parser en rå SQL-streng som T-SQL.

SQLite-specifikke JSON-funktioner i ``text()`` (``json_extract``, ``json_each``) kan
ikke vurderes her; SQL Server-varianten af den slags SQL testes separat ved at bygge
den med ``dialect="mssql"`` (se ``tests/test_mssql_sql.py``).
"""

import re
from functools import lru_cache

import sqlglot
from sqlalchemy.dialects import mssql
from sqlalchemy.dialects.mssql import pyodbc as mssql_pyodbc
from sqlalchemy.sql import ClauseElement
from sqlalchemy.sql.ddl import ExecutableDDLElement
from sqlglot.errors import ParseError

_DIALECT = mssql_pyodbc.MSDialect_pyodbc()
# Som efter forbindelse til SQL Server 2019: OFFSET/FETCH i stedet for ROW_NUMBER().
_DIALECT.server_version_info = (15, 0)
_DIALECT._supports_offset_fetch = True
_DIALECT._supports_nvarchar_max = True
_DIALECT.deprecate_large_types = True
# Efter-kompilerede parametre (IN-lister, TOP n) står som __[POSTCOMPILE_x].
_POSTCOMPILE = re.compile(r"__\[POSTCOMPILE_\w+\]")


def compile_mssql(statement: ClauseElement) -> str:
    """SQL Server-SQL for sætningen. Kaster en fejl, hvis dialekten afviser den."""
    sql = str(statement.compile(dialect=_DIALECT))
    return _POSTCOMPILE.sub("1", sql)


def assert_tsql_parses(sql: str) -> None:
    """Parse rå SQL som T-SQL; fejler testen ved syntaksfejl."""
    _parse_tsql(sql)


@lru_cache(maxsize=4096)
def _parse_tsql(sql: str) -> None:
    try:
        sqlglot.parse(sql, read="tsql", error_level=sqlglot.ErrorLevel.RAISE)
    except ParseError as e:  # pragma: no cover - vises kun ved fejl
        raise AssertionError(f"Not valid T-SQL: {e}\n{sql}") from e


def assert_mssql_compatible(statement) -> None:
    """Oversæt en SQLAlchemy-sætning til SQL Server og parse den som T-SQL.

    DDL (create_all/drop_all) og andet end SQLAlchemy-udtryk springes over.
    """
    if not isinstance(statement, ClauseElement) or isinstance(statement, ExecutableDDLElement):
        return
    assert_tsql_parses(compile_mssql(statement))


__all__ = ["assert_mssql_compatible", "assert_tsql_parses", "compile_mssql", "mssql"]
