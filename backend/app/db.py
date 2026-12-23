"""Database access. Tables are reflected from the SQL migration (one source of truth).

Every unit of work runs in a transaction that sets app.org_id, which the
row-level security policies read. The setting is transaction-local, so pooled
connections never carry one tenant into the next request.
"""
import warnings
from contextlib import contextmanager

from sqlalchemy import MetaData, Table, create_engine, delete, insert, select, text, update
from sqlalchemy.engine import Connection

from .config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True)
metadata = MetaData()


class _Tables:
    def __getattr__(self, name: str) -> Table:
        if not metadata.tables:
            with warnings.catch_warnings():  # pgvector's type is only used through raw SQL
                warnings.filterwarnings("ignore", message="Did not recognize type")
                metadata.reflect(engine)
        return metadata.tables[name]


T = _Tables()


def set_tenant(conn: Connection, org_id: int | None, user_id: int | None = None):
    conn.execute(text("SELECT set_config('app.org_id', :o, true), set_config('app.user_id', :u, true)"),
                 {"o": "" if org_id is None else str(org_id), "u": "" if user_id is None else str(user_id)})


@contextmanager
def tenant(org_id: int | None, user_id: int | None = None):
    with engine.begin() as conn:
        set_tenant(conn, org_id, user_id)
        yield conn


def rows(conn, stmt) -> list[dict]:
    return [dict(r) for r in conn.execute(stmt).mappings()]


def one(conn, stmt) -> dict | None:
    row = conn.execute(stmt).mappings().first()
    return dict(row) if row else None


def add(conn, table: Table, **values) -> dict:
    return dict(conn.execute(insert(table).values(**values).returning(*table.c)).mappings().one())


def get(conn, table: Table, row_id: int) -> dict | None:
    return one(conn, select(table).where(table.c.id == row_id))


def change(conn, table: Table, row_id: int, **values) -> dict | None:
    return one(conn, update(table).where(table.c.id == row_id).values(**values).returning(*table.c))


def remove(conn, table: Table, row_id: int) -> int:
    return conn.execute(delete(table).where(table.c.id == row_id)).rowcount
