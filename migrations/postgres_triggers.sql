-- Триггеры неизменяемости audit_logs для PostgreSQL (АИС «Метролог-ВС»).

-- Функция вызывается BEFORE UPDATE, BEFORE DELETE и BEFORE TRUNCATE.

CREATE OR REPLACE FUNCTION prevent_audit_modification()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'Audit logs are immutable';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS prevent_audit_update ON audit_logs;

DROP TRIGGER IF EXISTS prevent_audit_delete ON audit_logs;

DROP TRIGGER IF EXISTS prevent_audit_truncate ON audit_logs;

CREATE TRIGGER prevent_audit_update
    BEFORE UPDATE ON audit_logs
    FOR EACH ROW EXECUTE PROCEDURE prevent_audit_modification();

CREATE TRIGGER prevent_audit_delete
    BEFORE DELETE ON audit_logs
    FOR EACH ROW EXECUTE PROCEDURE prevent_audit_modification();

CREATE TRIGGER prevent_audit_truncate
    BEFORE TRUNCATE ON audit_logs
    FOR EACH STATEMENT EXECUTE PROCEDURE prevent_audit_modification();
