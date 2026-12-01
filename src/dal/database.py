"""Движок, сессии и защита журнала audit_logs.

Неизменяемость обеспечена дважды: события SQLAlchemy before_update/before_delete
и триггеры диалекта (SQLite RAISE(ABORT), PostgreSQL PL/pgSQL). Сырой SQL
обходит события ORM и останавливается уже триггером СУБД.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker

from src.config import (
    AUDIT_IMMUTABILITY_MESSAGE,
    BASE_DIR,
    DATABASE_URL,
    SQLITE_AUDIT_TRIGGER_MESSAGE,
)
from src.dal.models import AuditLog, Base

SQLITE_TRIGGER_UPDATE = f"""
CREATE TRIGGER IF NOT EXISTS prevent_audit_update
BEFORE UPDATE ON audit_logs
BEGIN
    SELECT RAISE(ABORT, '{SQLITE_AUDIT_TRIGGER_MESSAGE}');
END
"""

SQLITE_TRIGGER_DELETE = f"""
CREATE TRIGGER IF NOT EXISTS prevent_audit_delete
BEFORE DELETE ON audit_logs
BEGIN
    SELECT RAISE(ABORT, '{SQLITE_AUDIT_TRIGGER_MESSAGE}');
END
"""

POSTGRES_TRIGGER_FUNCTION = """
CREATE OR REPLACE FUNCTION prevent_audit_modification()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'Audit logs are immutable';
END;
$$ LANGUAGE plpgsql
"""

POSTGRES_TRIGGER_STATEMENTS: tuple[str, ...] = (
    "DROP TRIGGER IF EXISTS prevent_audit_update ON audit_logs",
    "DROP TRIGGER IF EXISTS prevent_audit_delete ON audit_logs",
    "DROP TRIGGER IF EXISTS prevent_audit_truncate ON audit_logs",
    """
    CREATE TRIGGER prevent_audit_update
    BEFORE UPDATE ON audit_logs
    FOR EACH ROW EXECUTE PROCEDURE prevent_audit_modification()
    """,
    """
    CREATE TRIGGER prevent_audit_delete
    BEFORE DELETE ON audit_logs
    FOR EACH ROW EXECUTE PROCEDURE prevent_audit_modification()
    """,
    """
    CREATE TRIGGER prevent_audit_truncate
    BEFORE TRUNCATE ON audit_logs
    FOR EACH STATEMENT EXECUTE PROCEDURE prevent_audit_modification()
    """,
)


def _connect_args(url: str) -> dict[str, object]:
    if url.startswith("sqlite"):
        return {"check_same_thread": False}
    return {}


engine: Engine = create_engine(
    DATABASE_URL,
    future=True,
    echo=False,
    connect_args=_connect_args(DATABASE_URL),
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False, class_=Session)


@event.listens_for(engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection: object, connection_record: object) -> None:
    """Включает внешние ключи на каждом соединении SQLite."""
    if engine.dialect.name != "sqlite":
        return
    cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


@event.listens_for(AuditLog, "before_update")
def _reject_audit_update(mapper: object, connection: object, target: AuditLog) -> None:
    """Запрещает изменение строки журнала через ORM."""
    raise PermissionError(AUDIT_IMMUTABILITY_MESSAGE)


@event.listens_for(AuditLog, "before_delete")
def _reject_audit_delete(mapper: object, connection: object, target: AuditLog) -> None:
    """Запрещает удаление строки журнала через ORM."""
    raise PermissionError(AUDIT_IMMUTABILITY_MESSAGE)


def _apply_audit_triggers(connection: Connection) -> None:
    """Ставит триггеры неизменяемости audit_logs на уже открытом соединении."""
    dialect = engine.dialect.name
    if dialect == "sqlite":
        connection.exec_driver_sql(SQLITE_TRIGGER_UPDATE)
        connection.exec_driver_sql(SQLITE_TRIGGER_DELETE)
        return
    if dialect == "postgresql":
        connection.execute(text(POSTGRES_TRIGGER_FUNCTION))
        for statement in POSTGRES_TRIGGER_STATEMENTS:
            connection.execute(text(statement))


def install_audit_triggers() -> None:
    """Открывает транзакцию и ставит триггеры журнала для текущего диалекта."""
    with engine.begin() as connection:
        _apply_audit_triggers(connection)


def init_db() -> None:
    """Создаёт таблицы по метаданным моделей и включает триггеры журнала."""
    Base.metadata.create_all(bind=engine)
    install_audit_triggers()
    write_trigger_scripts()


def reset_db() -> None:
    """Полностью пересоздаёт схему. Используется идемпотентным seed."""
    with engine.begin() as connection:
        if engine.dialect.name == "sqlite":
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        Base.metadata.drop_all(bind=connection)
        if engine.dialect.name == "sqlite":
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    init_db()


def session_scope() -> Session:
    """Открывает сессию одного сервисного вызова. Закрытие — на вызывающей стороне."""
    return SessionLocal()


def write_trigger_scripts() -> tuple[Path, Path]:
    """Сохраняет SQL триггеров для приложения к пояснительной записке."""
    migrations = BASE_DIR / "migrations"
    migrations.mkdir(parents=True, exist_ok=True)
    sqlite_path = migrations / "sqlite_triggers.sql"
    postgres_path = migrations / "postgres_triggers.sql"
    sqlite_path.write_text(
        "-- Триггеры неизменяемости audit_logs для SQLite (АИС «Метролог-ВС»).\n"
        "-- RAISE(ABORT) откатывает оператор UPDATE/DELETE и возвращает SQLITE_CONSTRAINT.\n\n"
        + SQLITE_TRIGGER_UPDATE.strip()
        + ";\n\n"
        + SQLITE_TRIGGER_DELETE.strip()
        + ";\n",
        encoding="utf-8",
    )
    postgres_body = "\n\n".join(
        [
            "-- Триггеры неизменяемости audit_logs для PostgreSQL (АИС «Метролог-ВС»).",
            "-- Функция вызывается BEFORE UPDATE, BEFORE DELETE и BEFORE TRUNCATE.",
            POSTGRES_TRIGGER_FUNCTION.strip() + ";",
            *(statement.strip() + ";" for statement in POSTGRES_TRIGGER_STATEMENTS),
        ]
    )
    postgres_path.write_text(postgres_body + "\n", encoding="utf-8")
    return sqlite_path, postgres_path
