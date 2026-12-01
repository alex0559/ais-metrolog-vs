-- Триггеры неизменяемости audit_logs для SQLite (АИС «Метролог-ВС»).
-- RAISE(ABORT) откатывает оператор UPDATE/DELETE и возвращает SQLITE_CONSTRAINT.

CREATE TRIGGER IF NOT EXISTS prevent_audit_update
BEFORE UPDATE ON audit_logs
BEGIN
    SELECT RAISE(ABORT, 'Audit logs are immutable');
END;

CREATE TRIGGER IF NOT EXISTS prevent_audit_delete
BEFORE DELETE ON audit_logs
BEGIN
    SELECT RAISE(ABORT, 'Audit logs are immutable');
END;
