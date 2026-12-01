"""Пароли и хэш-цепочка журнала аудита.

Операционный алгоритм пароля — PBKDF2-HMAC-SHA256 (СТБ 34.101.31 отражён
в имени адаптера и в поле users.hash_algorithm). Отдельная реализация
belt-hash в контур не подставляется: адаптер не выдаёт SHA-256 за национальный
алгоритм, а фиксирует криптографическую привязку для пояснительной записки.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import subprocess
from base64 import b64decode, b64encode
from datetime import date, datetime, timezone
from enum import Enum
from functools import wraps
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from sqlalchemy import text
from sqlalchemy.orm import Session

from src.config import (
    AUDIT_ACTIONS,
    BACKUPS_DIR,
    HASH_ALGORITHM_LABEL,
    PBKDF2_HASH_LENGTH,
    PBKDF2_ITERATIONS,
    PBKDF2_SALT_BYTES,
)
from src.dal.database import SessionLocal, engine
from src.dal.models import AuditLog, User
from src.dal.repositories import AuditLogRepository, RoleRepository, UnitRepository, UserRepository

_FIELD_SEPARATOR = "\x1f"


class Stb3410131PasswordHasher:
    """Адаптер паролей с маркировкой СТБ 34.101.31.

    Параметры фиксированы: SHA-256, 100 000 итераций, соль 32 байта,
    длина ключа 32 байта. Соль и хэш хранятся в Base64.
    """

    algorithm_label: str = HASH_ALGORITHM_LABEL

    def hash_password(self, password: str, salt: bytes | None = None) -> tuple[str, str]:
        """Возвращает пару (password_hash_b64, salt_b64)."""
        salt_bytes = salt if salt is not None else secrets.token_bytes(PBKDF2_SALT_BYTES)
        if len(salt_bytes) < 16:
            raise ValueError("Соль пароля короче 16 байт и не соответствует параметрам СТБ 34.101.31.")
        derived = self._derive(password, salt_bytes)
        return b64encode(derived).decode("ascii"), b64encode(salt_bytes).decode("ascii")

    def verify_password(self, password: str, password_hash: str, salt: str) -> bool:
        """Проверяет пароль без утечки по времени сравнения."""
        try:
            salt_bytes = b64decode(salt.encode("ascii"), validate=True)
            candidate, _ = self.hash_password(password, salt_bytes)
        except (ValueError, TypeError):
            return False
        return hmac.compare_digest(candidate, password_hash)

    def _derive(self, password: str, salt: bytes) -> bytes:
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=PBKDF2_HASH_LENGTH,
            salt=salt,
            iterations=PBKDF2_ITERATIONS,
        )
        return kdf.derive(password.encode("utf-8"))


_HASHER = Stb3410131PasswordHasher()


def hash_password(password: str, salt: bytes | None = None) -> tuple[str, str]:
    """Хэширует пароль адаптером PBKDF2-HMAC-SHA256 / СТБ 34.101.31."""
    return _HASHER.hash_password(password, salt)


def verify_password(password: str, password_hash: str, salt: str) -> bool:
    """Проверяет пароль, сохранённый hash_password."""
    return _HASHER.verify_password(password, password_hash, salt)


def format_audit_timestamp(timestamp: datetime) -> str:
    """Каноническая метка времени цепочки: UTC ISO-8601 с суффиксом Z."""
    if timestamp.tzinfo is None:
        aware = timestamp.replace(tzinfo=timezone.utc)
    else:
        aware = timestamp.astimezone(timezone.utc)
    return aware.strftime("%Y-%m-%dT%H:%M:%S.") + f"{aware.microsecond:06d}Z"


def build_audit_integrity_hash(
    previous_hash: str,
    timestamp: datetime,
    username: str,
    action: str,
    table_name: str,
    record_id: str,
    old_values_json: str | None,
    new_values_json: str | None,
) -> str:
    """SHA-256 хэш-цепочки строки audit_logs.

    Поля склеиваются разделителем U+001F, чтобы граница JSON не смешивалась
    с соседним полем. previous_hash первой записи — пустая строка.
    Пустые JSON-поля кодируются пустой строкой.
    """
    payload = _FIELD_SEPARATOR.join(
        (
            previous_hash,
            format_audit_timestamp(timestamp),
            username,
            action,
            table_name,
            record_id,
            old_values_json or "",
            new_values_json or "",
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _audit_json(payload: dict[str, object] | None) -> str | None:
    """Сериализация снимка строки для хэш-цепочки. None остаётся NULL в колонке."""
    if payload is None:
        return None

    def _default(value: object) -> str:
        if isinstance(value, Enum):
            return str(value.value)
        if isinstance(value, datetime):
            moment = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
            return moment.astimezone(timezone.utc).isoformat()
        if isinstance(value, date):
            return value.isoformat()
        if isinstance(value, bytes):
            return b64encode(value).decode("ascii")
        return str(value)

    return json.dumps(payload, ensure_ascii=False, default=_default)


def log_audit_event(
    session: Session,
    user: User | None,
    action: str,
    table_name: str,
    record_id: str,
    old_values: dict[str, object] | None = None,
    new_values: dict[str, object] | None = None,
    timestamp: datetime | None = None,
    username_snapshot: str | None = None,
) -> AuditLog:
    """Добавляет строку audit_logs и продолжает хэш-цепочку.

    Допустим только INSERT. previous_hash первой записи — пустая строка.
    Метка времени собирается в Python до INSERT (каноническая строка UTC
    считается в build_audit_integrity_hash). Вызов не делает commit:
    транзакция принадлежит сервису-инициатору.
    """
    if action not in AUDIT_ACTIONS:
        raise ValueError(f"Недопустимое действие журнала аудита: {action}.")
    moment = timestamp if timestamp is not None else datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    if username_snapshot:
        username = username_snapshot
    elif user is not None:
        username = user.username
    else:
        username = "system"
    old_json = _audit_json(old_values)
    new_json = _audit_json(new_values)
    repository = AuditLogRepository(session)
    previous_hash = repository.latest_integrity_hash()
    record_key = str(record_id)
    entry = AuditLog(
        user_id=None if user is None else user.id,
        username_snapshot=username,
        timestamp=moment,
        action=action,
        table_name=table_name,
        record_id=record_key,
        old_values_json=old_json,
        new_values_json=new_json,
        integrity_hash=build_audit_integrity_hash(
            previous_hash,
            moment,
            username,
            action,
            table_name,
            record_key,
            old_json,
            new_json,
        ),
    )
    return repository.add(entry)


ROLE_CHIEF = "CHIEF_METROLOGIST"
ROLE_VERIFIER = "VERIFIER"
ROLE_OFFICER = "UNIT_OFFICER"
ROLE_SECURITY = "SECURITY_ADMIN"

PERM_READ_INSTRUMENTS = "read_instruments"
PERM_READ_EQUIPMENT = "read_equipment"
PERM_READ_DASHBOARD = "read_dashboard"
PERM_WRITE_PASSPORT = "write_passport"
PERM_RECORD_VERIFICATION = "record_verification"
PERM_CHANGE_REPAIR_STATUS = "change_repair_status"
PERM_HOT_SWAP = "perform_hot_swap"
PERM_CHANGE_MODE = "change_operation_mode"
PERM_WRITE_OFF = "write_off"
PERM_DELETE_INSTRUMENT = "delete_instrument"
PERM_REPORTS = "reports"
PERM_UNIT_EXTRACT = "unit_extract"
PERM_EXPORT_SYNC = "export_sync"
PERM_IMPORT_SYNC = "import_sync"
PERM_MANAGE_USERS = "manage_users"
PERM_VIEW_AUDIT = "view_audit"
PERM_VERIFY_AUDIT = "verify_audit_chain"
PERM_BACKUP = "backup"
PERM_SHIFT_BACKUP = "shift_backup"

_OFFICER_SCOPED = frozenset(
    {
        PERM_READ_INSTRUMENTS,
        PERM_READ_EQUIPMENT,
        PERM_READ_DASHBOARD,
        PERM_UNIT_EXTRACT,
        PERM_EXPORT_SYNC,
    }
)

# Глобальные права не зависят от подразделения. У командира подразделения
# чтение, выписка и экспорт остаются в SCOPED_ROLE_PERMISSIONS.
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    ROLE_CHIEF: frozenset(
        {
            PERM_READ_INSTRUMENTS,
            PERM_READ_EQUIPMENT,
            PERM_READ_DASHBOARD,
            PERM_WRITE_PASSPORT,
            PERM_RECORD_VERIFICATION,
            PERM_CHANGE_REPAIR_STATUS,
            PERM_HOT_SWAP,
            PERM_CHANGE_MODE,
            PERM_WRITE_OFF,
            PERM_DELETE_INSTRUMENT,
            PERM_REPORTS,
            PERM_UNIT_EXTRACT,
            PERM_EXPORT_SYNC,
            PERM_IMPORT_SYNC,
            PERM_VERIFY_AUDIT,
            PERM_BACKUP,
            PERM_SHIFT_BACKUP,
        }
    ),
    ROLE_VERIFIER: frozenset(
        {
            PERM_READ_INSTRUMENTS,
            PERM_READ_EQUIPMENT,
            PERM_READ_DASHBOARD,
            PERM_RECORD_VERIFICATION,
            PERM_CHANGE_REPAIR_STATUS,
            PERM_HOT_SWAP,
            PERM_REPORTS,
            PERM_UNIT_EXTRACT,
            PERM_SHIFT_BACKUP,
        }
    ),
    ROLE_OFFICER: frozenset({PERM_SHIFT_BACKUP}),
    ROLE_SECURITY: frozenset(
        {
            PERM_READ_DASHBOARD,
            PERM_MANAGE_USERS,
            PERM_VIEW_AUDIT,
            PERM_VERIFY_AUDIT,
            PERM_BACKUP,
            PERM_SHIFT_BACKUP,
        }
    ),
}

SCOPED_ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    ROLE_OFFICER: _OFFICER_SCOPED,
}

ALL_PERMISSIONS: frozenset[str] = frozenset().union(*ROLE_PERMISSIONS.values(), _OFFICER_SCOPED)

OPERATION_TITLES: dict[str, str] = {
    "record_verification": "проведение поверки",
    "perform_hot_swap": "горячая замена из обменного фонда",
    "change_equipment_operation_mode": "перевод режима эксплуатации ВВСТ",
    "change_operation_mode": "перевод режима эксплуатации ВВСТ",
    "write_off_instrument": "списание средства измерений",
    "write_off": "списание средства измерений",
    "soft_delete_instrument": "удаление паспорта средства измерений",
    "delete_instrument": "удаление паспорта средства измерений",
    "change_instrument_status": "изменение статуса ремонта или эксплуатации",
    "change_repair_status": "изменение статуса ремонта или эксплуатации",
    "get_dashboard_summary": "просмотр сводки метрологического обеспечения",
    "read_dashboard": "просмотр сводки метрологического обеспечения",
    "evaluate_equipment_combat_readiness": "просмотр боеготовности образца ВВСТ",
    "read_equipment": "просмотр образцов ВВСТ",
    "read_instruments": "просмотр средств измерений",
    "export_sync_container": "экспорт контейнера синхронизации",
    "export_sync": "экспорт контейнера синхронизации",
    "import_sync_container": "импорт контейнера синхронизации",
    "import_sync": "импорт контейнера синхронизации",
    "create_user": "создание учётной записи",
    "change_role": "смена роли учётной записи",
    "block_user": "блокировка учётной записи",
    "reset_password": "сброс пароля",
    "manage_users": "управление учётными записями",
    "create_backup": "резервное копирование базы данных",
    "backup": "резервное копирование базы данных",
    "shift_backup": "резервное копирование при завершении смены",
    "verify_audit_log_chain": "проверка хэш-цепочки журнала аудита",
    "verify_audit_chain": "проверка хэш-цепочки журнала аудита",
    "list_audit_logs": "просмотр журнала аудита",
    "view_audit": "просмотр журнала аудита",
    "write_passport": "ведение паспорта СИ или ВВСТ",
    "reports": "формирование отчётов метрологической службы",
    "unit_extract": "выписка по подразделению",
    "generate_annual_verification_plan": "формирование план-графика поверки",
    "generate_ppl_request": "формирование заявки на ППЛ",
    "generate_unit_journal_extract": "формирование выписки по подразделению",
    "generate_writeoff_act": "формирование акта списания СИ",
    "generate_summary_metrology_report": "формирование сводного отчёта МС",
}

_DUMMY_CREDENTIALS: tuple[str, str] | None = None


def _dummy_credentials() -> tuple[str, str]:
    """Пара хэш/соль, чтобы отказ по неизвестному логину тоже считал PBKDF2."""
    global _DUMMY_CREDENTIALS
    if _DUMMY_CREDENTIALS is None:
        _DUMMY_CREDENTIALS = hash_password("timing-equalization")
    return _DUMMY_CREDENTIALS


class SecurityService:
    """Информационная безопасность АИС: вход, RBAC, журнал, резервная копия.

    Пароль хранится как PBKDF2-HMAC-SHA256 (не менее 100 000 итераций, соль
    32 байта). Подпись алгоритма в карточке пользователя — «PBKDF2-SHA256 /
    СТБ 34.101.31-Belt»: адаптер фиксирует привязку к СТБ 34.101.31 и не
    подменяет национальный belt-hash библиотечным SHA-256. Число итераций
    совпадает с seed, иначе пароль ``Military2026!`` перестаёт подходить.

    Журнал ``audit_logs`` принимает только INSERT. Хэш строки зависит от
    хэша предыдущей строки. UPDATE и DELETE останавливают событие ORM
    (``PermissionError``) и триггер СУБД.
    """

    def __init__(self, session: Session | None = None) -> None:
        self._external_session = session

    def _open(self) -> tuple[Session, bool]:
        if self._external_session is not None:
            return self._external_session, False
        return SessionLocal(), True

    def _bound_user(self, session: Session, user: User) -> User:
        if user is None or getattr(user, "id", None) is None:
            raise PermissionError("Операция доступна только аутентифицированному пользователю.")
        actor = UserRepository(session).get_with_role(int(user.id))
        if actor is None:
            raise PermissionError("Учётная запись не найдена.")
        if actor.role is None:
            raise PermissionError("У учётной записи не назначена роль.")
        return actor

    def _allows(
        self,
        session: Session,
        actor: User,
        permission: str,
        target_unit_id: int | None,
    ) -> bool:
        """True, если роль имеет право, а для командира подразделения — ещё и своё поддерево."""
        if permission not in ALL_PERMISSIONS:
            raise ValueError(f"Неизвестное право доступа: {permission}.")
        if not actor.is_active or actor.role is None:
            return False
        if permission in ROLE_PERMISSIONS.get(actor.role.code, frozenset()):
            return True
        if permission not in SCOPED_ROLE_PERMISSIONS.get(actor.role.code, frozenset()):
            return False
        if target_unit_id is None or actor.unit_id is None:
            return False
        try:
            subtree = UnitRepository(session).subtree_ids(int(actor.unit_id))
        except ValueError:
            return False
        return int(target_unit_id) in subtree

    def _denial_message(
        self,
        actor: User,
        permission: str,
        target_unit_id: int | None,
        operation: str,
    ) -> str:
        if not actor.is_active:
            return "Учётная запись заблокирована."
        title = OPERATION_TITLES.get(operation) or OPERATION_TITLES.get(permission) or permission
        role_name = actor.role.name if actor.role is not None else "без роли"
        role_code = actor.role.code if actor.role is not None else ""
        if target_unit_id is not None and role_code == ROLE_OFFICER:
            return (
                f"Недостаточно прав для операции «{title}». "
                f"Роль «{role_name}» видит только своё подразделение и его подчинённые узлы."
            )
        return f"Недостаточно прав для операции «{title}». Роль «{role_name}» её не выполняет."

    def refuse(
        self,
        user: User,
        permission: str,
        target_unit_id: int | None = None,
        *,
        operation: str = "",
    ) -> None:
        """Пишет ``ACCESS_DENIED`` и поднимает ``PermissionError``.

        Отказ фиксируется отдельным commit, чтобы последующий rollback
        служебной транзакции не стёр запись о попытке.
        """
        session, owned = self._open()
        try:
            actor = self._bound_user(session, user)
            self._deny(session, actor, permission, target_unit_id, operation or permission)
        finally:
            if owned:
                session.close()

    def _deny(
        self,
        session: Session,
        actor: User,
        permission: str,
        target_unit_id: int | None,
        operation: str,
    ) -> None:
        message = self._denial_message(actor, permission, target_unit_id, operation)
        log_audit_event(
            session,
            actor,
            "ACCESS_DENIED",
            "users",
            str(actor.id),
            None,
            {
                "operation": operation or permission,
                "permission": permission,
                "role": actor.role.code if actor.role is not None else "",
                "target_unit_id": target_unit_id,
                "detail": message,
            },
        )
        session.commit()
        raise PermissionError(message)

    def check_permission(
        self,
        user: User,
        permission: str,
        target_unit_id: int | None = None,
    ) -> bool:
        """Проверяет право без записи в журнал.

        ``target_unit_id=None`` для командира подразделения означает «вся часть»
        и даёт отказ: ему доступны только свой узел и потомки. Для остальных
        ролей глобальное право от подразделения не зависит.
        """
        session, owned = self._open()
        try:
            actor = self._bound_user(session, user)
            return self._allows(session, actor, permission, target_unit_id)
        finally:
            if owned:
                session.close()

    def _ensure(
        self,
        session: Session,
        user: User,
        permission: str,
        target_unit_id: int | None,
        operation: str,
    ) -> User:
        """Проверяет право в уже открытой сессии и при отказе пишет журнал."""
        actor = self._bound_user(session, user)
        if self._allows(session, actor, permission, target_unit_id):
            return actor
        self._deny(session, actor, permission, target_unit_id, operation or permission)
        raise PermissionError("Операция отклонена политикой доступа.")

    def require_permission(
        self,
        user: User,
        permission: str,
        target_unit_id: int | None = None,
        *,
        operation: str = "",
    ) -> User:
        """Пропускает вызов либо пишет отказ и поднимает ``PermissionError``."""
        session, owned = self._open()
        try:
            return self._ensure(session, user, permission, target_unit_id, operation or permission)
        finally:
            if owned:
                session.close()

    def visible_unit_ids(self, user: User) -> list[int] | None:
        """Поддерево командира подразделения. ``None`` — роль видит всю часть.

        Пустой список означает, что чтение СИ и сводки этой учётной записи закрыто.
        """
        session, owned = self._open()
        try:
            actor = self._bound_user(session, user)
            if not actor.is_active or actor.role is None:
                return []
            if actor.role.code == ROLE_OFFICER:
                if actor.unit_id is None:
                    return []
                return UnitRepository(session).subtree_ids(int(actor.unit_id))
            if self._allows(session, actor, PERM_READ_INSTRUMENTS, None) or self._allows(
                session, actor, PERM_READ_DASHBOARD, None
            ):
                return None
            return []
        finally:
            if owned:
                session.close()

    def authenticate(self, username: str, password: str) -> User:
        """Проверяет пароль и признак ``is_active``, пишет успех или отказ в журнал.

        Сравнение хэша — ``hmac.compare_digest``. Неизвестный логин тоже
        прогоняется через PBKDF2, чтобы по времени не отличить его от неверного пароля.
        """
        session, owned = self._open()
        try:
            login = (username or "").strip()
            user = UserRepository(session).get_by_username(login) if login else None
            if user is None:
                dummy_hash, dummy_salt = _dummy_credentials()
                verify_password(password or "", dummy_hash, dummy_salt)
                password_ok = False
            else:
                password_ok = verify_password(password or "", user.password_hash, user.salt)
            if user is None or not password_ok:
                log_audit_event(
                    session,
                    user,
                    "LOGIN",
                    "users",
                    str(user.id) if user is not None else (login or "0"),
                    None,
                    {"result": "отказ", "reason": "неверные учётные данные"},
                    username_snapshot=login or "unknown",
                )
                session.commit()
                raise PermissionError("Неверное имя пользователя или пароль.")
            if not user.is_active:
                log_audit_event(
                    session,
                    user,
                    "LOGIN",
                    "users",
                    str(user.id),
                    None,
                    {"result": "отказ", "reason": "учётная запись заблокирована"},
                )
                session.commit()
                raise PermissionError("Учётная запись заблокирована.")
            log_audit_event(
                session,
                user,
                "LOGIN",
                "users",
                str(user.id),
                None,
                {"result": "успех", "role": user.role.code},
            )
            session.commit()
            # Атрибуты читаются до закрытия сессии: вызывающий код получает
            # отсоединённый, но уже загруженный объект учётной записи.
            user.role.code
            if user.unit is not None:
                user.unit.code
            return user
        except PermissionError:
            raise
        except Exception:
            if owned:
                session.rollback()
            raise
        finally:
            if owned:
                session.close()

    def create_user(
        self,
        username: str,
        password: str,
        full_name: str,
        military_rank: str,
        role_code: str,
        current_user: User,
        unit_id: int | None = None,
    ) -> User:
        """Создаёт учётную запись. Доступно только администратору безопасности.

        Пользователя не удаляют: блокировка снимает допуск и сохраняет внешний
        ключ журнала аудита.
        """
        session, owned = self._open()
        try:
            actor = self._ensure(session, current_user, PERM_MANAGE_USERS, None, "create_user")
            login = (username or "").strip()
            person = (full_name or "").strip()
            rank = (military_rank or "").strip()
            if not login or not person or not rank:
                raise ValueError("Логин, фамилия и воинское звание обязательны.")
            if len(password or "") < 8:
                raise ValueError("Пароль должен содержать не менее 8 символов.")
            if UserRepository(session).get_by_username(login) is not None:
                raise ValueError(f"Учётная запись «{login}» уже существует.")
            role = RoleRepository(session).require_by_code(role_code)
            if unit_id is not None:
                UnitRepository(session).require(int(unit_id))
            password_hash, salt = hash_password(password)
            created = UserRepository(session).add(
                User(
                    username=login,
                    full_name=person,
                    military_rank=rank,
                    password_hash=password_hash,
                    salt=salt,
                    hash_algorithm=HASH_ALGORITHM_LABEL,
                    role_id=role.id,
                    unit_id=unit_id,
                    is_active=True,
                    created_at=datetime.now(timezone.utc),
                )
            )
            log_audit_event(
                session,
                actor,
                "CREATE",
                "users",
                str(created.id),
                None,
                {
                    "username": created.username,
                    "role": role.code,
                    "unit_id": unit_id,
                    "hash_algorithm": HASH_ALGORITHM_LABEL,
                },
            )
            if owned:
                session.commit()
            else:
                session.flush()
            return created
        except PermissionError:
            raise
        except Exception:
            if owned:
                session.rollback()
            raise
        finally:
            if owned:
                session.close()

    def change_role(self, user_id: int, role_code: str, current_user: User) -> User:
        """Назначает роль. Администратор безопасности не снимает эту роль с себя."""
        session, owned = self._open()
        try:
            actor = self._ensure(session, current_user, PERM_MANAGE_USERS, None, "change_role")
            target = UserRepository(session).get_with_role(int(user_id))
            if target is None:
                raise ValueError(f"Учётная запись с идентификатором {user_id} не найдена.")
            role = RoleRepository(session).require_by_code(role_code)
            if actor.id == target.id and role.code != ROLE_SECURITY:
                raise ValueError("Администратор безопасности не может снять с себя эту роль.")
            old_code = target.role.code if target.role is not None else ""
            if old_code == role.code:
                raise ValueError("Учётной записи уже назначена эта роль.")
            target.role_id = role.id
            target.role = role
            session.flush()
            log_audit_event(
                session,
                actor,
                "UPDATE",
                "users",
                str(target.id),
                {"role": old_code},
                {"role": role.code},
            )
            if owned:
                session.commit()
            else:
                session.flush()
            return target
        except PermissionError:
            raise
        except Exception:
            if owned:
                session.rollback()
            raise
        finally:
            if owned:
                session.close()

    def block_user(self, user_id: int, current_user: User) -> User:
        """Блокирует учётную запись (``is_active = False``), не удаляя строку."""
        session, owned = self._open()
        try:
            actor = self._ensure(session, current_user, PERM_MANAGE_USERS, None, "block_user")
            target = UserRepository(session).get_with_role(int(user_id))
            if target is None:
                raise ValueError(f"Учётная запись с идентификатором {user_id} не найдена.")
            if actor.id == target.id:
                raise ValueError("Нельзя заблокировать учётную запись, под которой выполняется операция.")
            if not target.is_active:
                raise ValueError("Учётная запись уже заблокирована.")
            target.is_active = False
            session.flush()
            log_audit_event(
                session,
                actor,
                "UPDATE",
                "users",
                str(target.id),
                {"is_active": True},
                {"is_active": False, "username": target.username},
            )
            if owned:
                session.commit()
            else:
                session.flush()
            return target
        except PermissionError:
            raise
        except Exception:
            if owned:
                session.rollback()
            raise
        finally:
            if owned:
                session.close()

    def reset_password(self, user_id: int, new_password: str, current_user: User) -> User:
        """Задаёт новый пароль. В журнал попадает факт смены, а не секрет."""
        session, owned = self._open()
        try:
            actor = self._ensure(session, current_user, PERM_MANAGE_USERS, None, "reset_password")
            if len(new_password or "") < 8:
                raise ValueError("Пароль должен содержать не менее 8 символов.")
            target = UserRepository(session).get_with_role(int(user_id))
            if target is None:
                raise ValueError(f"Учётная запись с идентификатором {user_id} не найдена.")
            password_hash, salt = hash_password(new_password)
            target.password_hash = password_hash
            target.salt = salt
            target.hash_algorithm = HASH_ALGORITHM_LABEL
            session.flush()
            log_audit_event(
                session,
                actor,
                "UPDATE",
                "users",
                str(target.id),
                None,
                {"password_reset": True, "username": target.username, "hash_algorithm": HASH_ALGORITHM_LABEL},
            )
            if owned:
                session.commit()
            else:
                session.flush()
            return target
        except PermissionError:
            raise
        except Exception:
            if owned:
                session.rollback()
            raise
        finally:
            if owned:
                session.close()

    def log_action(
        self,
        user_id: int | None,
        action: str,
        table_name: str,
        record_id: str | int,
        old_values: dict[str, object] | None = None,
        new_values: dict[str, object] | None = None,
    ) -> AuditLog:
        """Универсальный INSERT в ``audit_logs`` с сериализацией date, datetime и Enum.

        ``user_id=None`` записывает снимок имени ``system``. Вызов со своей
        сессией фиксирует транзакцию; внешняя сессия только делает flush.
        """
        session, owned = self._open()
        try:
            user = None
            if user_id is not None:
                user = UserRepository(session).get_with_role(int(user_id))
                if user is None:
                    raise ValueError(f"Пользователь с идентификатором {user_id} не найден.")
            entry = log_audit_event(
                session,
                user,
                action,
                table_name,
                str(record_id),
                old_values,
                new_values,
            )
            if owned:
                session.commit()
            else:
                session.flush()
            return entry
        except Exception:
            if owned:
                session.rollback()
            raise
        finally:
            if owned:
                session.close()

    def verify_audit_log_chain(self, current_user: User | None = None) -> tuple[bool, str]:
        """Пересчитывает SHA-256 каждой строки от пустого предыдущего хэша.

        Без ``current_user`` проверка доступна служебному коду и тестам.
        Интерактивный вызов разрешён начальнику МС и администратору безопасности.
        """
        session, owned = self._open()
        try:
            if current_user is not None:
                actor = self._bound_user(session, current_user)
                if not self._allows(session, actor, PERM_VERIFY_AUDIT, None):
                    self._deny(session, actor, PERM_VERIFY_AUDIT, None, "verify_audit_log_chain")
            rows = AuditLogRepository(session).list_chain()
            previous = ""
            for row in rows:
                expected = build_audit_integrity_hash(
                    previous,
                    row.timestamp,
                    row.username_snapshot,
                    row.action,
                    row.table_name,
                    row.record_id,
                    row.old_values_json,
                    row.new_values_json,
                )
                actual = row.integrity_hash or ""
                if len(expected) != len(actual) or not hmac.compare_digest(expected, actual):
                    return (
                        False,
                        f"Цепочка журнала аудита нарушена на записи id={row.id} (действие {row.action}).",
                    )
                previous = actual
            if not rows:
                return True, "Журнал аудита пуст, нарушений целостности нет."
            return True, f"Цепочка журнала аудита целостна: {len(rows)} записей."
        finally:
            if owned:
                session.close()

    def list_users(self, current_user: User) -> list[User]:
        """Учётные записи для панели администратора безопасности."""
        session, owned = self._open()
        try:
            actor = self._bound_user(session, current_user)
            if not self._allows(session, actor, PERM_MANAGE_USERS, None):
                self._deny(session, actor, PERM_MANAGE_USERS, None, "list_users")
            return UserRepository(session).list_with_roles()
        finally:
            if owned:
                session.close()

    def list_audit_logs(self, current_user: User) -> list[AuditLog]:
        """Журнал по возрастанию id. Чтение — у администратора безопасности."""
        session, owned = self._open()
        try:
            actor = self._bound_user(session, current_user)
            if not self._allows(session, actor, PERM_VIEW_AUDIT, None):
                self._deny(session, actor, PERM_VIEW_AUDIT, None, "list_audit_logs")
            return AuditLogRepository(session).list_chain()
        finally:
            if owned:
                session.close()

    def create_backup(
        self,
        backup_dir: str | Path,
        current_user: User,
        *,
        manual: bool = False,
    ) -> dict[str, str]:
        """Консистентная копия базы и соседний файл ``<имя>.sha256``.

        SQLite копируется через ``sqlite3.Connection.backup`` отдельным
        соединением, без копирования файла у открытого writer. PostgreSQL
        выгружается утилитой ``pg_dump``. Завершение смены доступно всем
        активным ролям; ручной backup (``manual=True``) — начальнику МС
        и администратору безопасности. Событие ``BACKUP`` пишется в журнал.
        """
        session, owned = self._open()
        permission = PERM_BACKUP if manual else PERM_SHIFT_BACKUP
        try:
            actor = self._bound_user(session, current_user)
            if not self._allows(session, actor, permission, None):
                self._deny(session, actor, permission, None, "create_backup")
            directory = Path(backup_dir) if backup_dir else BACKUPS_DIR
            directory.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            dialect = engine.dialect.name
            if dialect == "sqlite":
                path = self._unique_path(directory, f"metrology_ais_{stamp}.db")
                self._backup_sqlite(path)
            elif dialect == "postgresql":
                path = self._unique_path(directory, f"metrology_ais_{stamp}.dump")
                self._backup_postgresql(path)
            else:
                raise RuntimeError(f"Резервное копирование для СУБД «{dialect}» не поддерживается.")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            digest_path = Path(str(path) + ".sha256")
            digest_path.write_text(f"{digest}  {path.name}\n", encoding="utf-8")
            log_audit_event(
                session,
                actor,
                "BACKUP",
                "database",
                path.name,
                None,
                {"path": str(path), "sha256": digest, "dialect": dialect, "manual": manual},
            )
            if owned:
                session.commit()
            else:
                session.flush()
            return {
                "path": str(path),
                "sha256_path": str(digest_path),
                "sha256": digest,
                "dialect": dialect,
            }
        except PermissionError:
            raise
        except Exception:
            if owned:
                session.rollback()
            raise
        finally:
            if owned:
                session.close()

    def verify_backup_integrity(self, backup_path: str | Path) -> bool:
        """Сверяет файл копии с контрольной суммой из соседнего ``.sha256``."""
        path = Path(backup_path)
        digest_path = Path(str(path) + ".sha256")
        if not path.is_file() or not digest_path.is_file():
            return False
        tokens = digest_path.read_text(encoding="utf-8").strip().split()
        if not tokens:
            return False
        expected = tokens[0].lower()
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if len(expected) != len(actual):
            return False
        return hmac.compare_digest(actual, expected)

    def verify_backup(self, backup_path: str | Path) -> bool:
        """Псевдоним ``verify_backup_integrity`` для сценария проверки копии."""
        return self.verify_backup_integrity(backup_path)

    def demonstrate_audit_log_tampering(self, current_user: User) -> str:
        """Демонстрация ГЭК: попытка сырого UPDATE журнала audit_logs блокируется триггером."""
        session, owned = self._open()
        try:
            actor = self._bound_user(session, current_user)
            if not self._allows(session, actor, PERM_VERIFY_AUDIT, None):
                self._deny(session, actor, PERM_VERIFY_AUDIT, None, "demonstrate_audit_log_tampering")
            rows = AuditLogRepository(session).list_chain()
            if not rows:
                return "Журнал аудита пуст — демонстрацию выполнить нельзя."
            target_id = rows[-1].id
            try:
                session.execute(
                    text("UPDATE audit_logs SET action = :action WHERE id = :rid"),
                    {"action": "TAMPER", "rid": target_id},
                )
                session.commit()
                return "Ошибка демонстрации: триггер не остановил изменение журнала."
            except Exception as exc:
                session.rollback()
                return (
                    "Защита сработала: попытка изменения записи журнала отклонена "
                    f"триггером СУБД / политикой ИБ.\n\nТехническое сообщение: {exc}"
                )
        finally:
            if owned:
                session.close()

    @staticmethod
    def _unique_path(directory: Path, filename: str) -> Path:
        path = directory / filename
        if not path.exists():
            return path
        stem = path.stem
        suffix = path.suffix
        marker = datetime.now(timezone.utc).strftime("%f")
        return directory / f"{stem}_{marker}{suffix}"

    @staticmethod
    def _backup_sqlite(destination: Path) -> None:
        database = engine.url.database
        if not database or database == ":memory:":
            raise RuntimeError("Файл базы SQLite не задан, резервная копия невозможна.")
        source = Path(database)
        if not source.is_file():
            raise RuntimeError(f"Файл базы SQLite не найден: {source}.")
        source_conn = sqlite3.connect(str(source))
        destination_conn = sqlite3.connect(str(destination))
        try:
            source_conn.backup(destination_conn)
        finally:
            destination_conn.close()
            source_conn.close()

    @staticmethod
    def _backup_postgresql(destination: Path) -> None:
        url = engine.url
        if not url.database:
            raise RuntimeError("В URL PostgreSQL не указано имя базы данных.")
        command = ["pg_dump", "--format=custom", "--file", str(destination), "--no-password"]
        if url.host:
            command.extend(["--host", url.host])
        if url.port:
            command.extend(["--port", str(url.port)])
        if url.username:
            command.extend(["--username", url.username])
        command.append(url.database)
        env = dict(os.environ)
        if url.password:
            env["PGPASSWORD"] = url.password
        try:
            completed = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
        except FileNotFoundError as exc:
            raise RuntimeError(
                "Утилита pg_dump не найдена в PATH. Резервная копия PostgreSQL не создана."
            ) from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise RuntimeError(f"pg_dump завершился с ошибкой: {detail}")


def check_permission(
    user: User | str,
    permission: str | None = None,
    target_unit_id: int | None = None,
):
    """Проверка права RBAC и декоратор метода сервиса.

    ``check_permission(user, "write_off", unit_id)`` возвращает bool и ничего
    не пишет в журнал. ``@check_permission("write_off")`` перед методом
    требует ``current_user`` (или позиционный аргумент ``User``), при отказе
    пишет ``ACCESS_DENIED`` и поднимает ``PermissionError``.
    """
    if isinstance(user, str) and permission is None:
        permission_name = user
        bound_unit = target_unit_id

        def decorator(func):
            @wraps(func)
            def wrapper(*args, **kwargs):
                current_user = kwargs.get("current_user")
                if not isinstance(current_user, User):
                    current_user = next((arg for arg in args if isinstance(arg, User)), None)
                unit_id = kwargs.get("target_unit_id", bound_unit)
                if not isinstance(current_user, User):
                    raise PermissionError("Операция доступна только аутентифицированному пользователю.")
                SecurityService().require_permission(
                    current_user,
                    permission_name,
                    unit_id if isinstance(unit_id, int) else None,
                    operation=func.__name__,
                )
                return func(*args, **kwargs)

            return wrapper

        return decorator
    if not isinstance(user, User) or not isinstance(permission, str):
        raise TypeError(
            "check_permission ожидает учётную запись и код права либо строку права для декоратора."
        )
    return SecurityService().check_permission(user, permission, target_unit_id)
