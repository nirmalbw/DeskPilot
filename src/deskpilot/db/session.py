"""Database engine and session helpers with WAL + BEGIN IMMEDIATE serialization on SQLite."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from deskpilot.db.models import Base


def make_engine(database_url: str = "sqlite:///./deskpilot.db") -> Engine:
    is_sqlite = database_url.startswith("sqlite")
    connect_args: dict[str, Any] = {"check_same_thread": False, "timeout": 5.0} if is_sqlite else {}
    engine = create_engine(database_url, connect_args=connect_args, future=True)

    if is_sqlite:

        @event.listens_for(engine, "connect")
        def _configure_sqlite(dbapi_conn: Any, _connection_record: Any) -> None:
            # Disable pysqlite's implicit DEFERRED BEGIN so SQLAlchemy emits BEGIN IMMEDIATE.
            dbapi_conn.isolation_level = None
            cursor = dbapi_conn.cursor()
            try:
                cursor.execute("PRAGMA busy_timeout=5000")
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA journal_mode=WAL")
            finally:
                cursor.close()

        @event.listens_for(engine, "begin")
        def _begin_immediate(conn: Connection) -> None:
            conn.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def init_db(engine: Engine) -> None:
    Base.metadata.create_all(engine)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def begin_immediate(session: Session) -> None:
    """Acquire SQLite's write lock up front; PostgreSQL uses row-level FOR UPDATE."""
    bind = session.get_bind()
    if bind.dialect.name == "sqlite":
        # Triggers the engine `begin` listener (BEGIN IMMEDIATE) if not yet in a transaction.
        session.connection()
