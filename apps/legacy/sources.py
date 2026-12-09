"""
Reading the old databases. Nothing here can write to them: every read happens
inside one READ ONLY, REPEATABLE READ transaction (a consistent snapshot of
all tables), checked before the first query and rolled back at the end.

Times stored without a time zone (Prisma's columns on drbaffourjan.com) are
UTC, and are returned as such.

The read-only setting is sent as a transaction statement, not a connection
option, because the poolers in front of Neon and Supabase drop connection
options without saying so.
"""

from datetime import UTC, datetime

import psycopg
from psycopg import sql
from psycopg.rows import dict_row


class NotReadOnly(RuntimeError):
    pass


class Source:
    """An old database, read table by table."""

    def __init__(self, url: str):
        self.conn = psycopg.connect(url, row_factory=dict_row, autocommit=True, connect_timeout=20)
        self.conn.execute("BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if self.conn.execute("SELECT current_setting('transaction_read_only') AS ro").fetchone()["ro"] != "on":
            self.close()
            raise NotReadOnly("The source connection is not read-only; refusing to read from it.")
        self._cache: dict[str, list[dict]] = {}

    def table(self, name: str) -> list[dict]:
        if name not in self._cache:
            query = sql.SQL("SELECT * FROM {}").format(sql.Identifier(name))
            self._cache[name] = [utc_times(row) for row in self.conn.execute(query).fetchall()]
        return self._cache[name]

    def close(self) -> None:
        try:
            self.conn.execute("ROLLBACK")
        finally:
            self.conn.close()


def utc_times(row: dict) -> dict:
    return {k: v.replace(tzinfo=UTC) if isinstance(v, datetime) and v.tzinfo is None else v for k, v in row.items()}


class FakeSource:
    """Rows given in memory, for tests: {"table": [row, …]}."""

    def __init__(self, tables: dict[str, list[dict]]):
        self.tables = tables

    def table(self, name: str) -> list[dict]:
        return [utc_times(row) for row in self.tables.get(name, [])]

    def close(self) -> None:
        pass
