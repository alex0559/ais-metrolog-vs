"""Общие утилиты UI: ошибки сервисов и контекст RBAC."""

from __future__ import annotations

import os

from PyQt6.QtWidgets import QMessageBox, QWidget

from src.dal.models import User
from src.services.security_service import (
    PERM_BACKUP,
    PERM_CHANGE_MODE,
    PERM_CHANGE_REPAIR_STATUS,
    PERM_DELETE_INSTRUMENT,
    PERM_EXPORT_SYNC,
    PERM_HOT_SWAP,
    PERM_IMPORT_SYNC,
    PERM_MANAGE_USERS,
    PERM_RECORD_VERIFICATION,
    PERM_REPORTS,
    PERM_SHIFT_BACKUP,
    PERM_UNIT_EXTRACT,
    PERM_VERIFY_AUDIT,
    PERM_VIEW_AUDIT,
    PERM_WRITE_OFF,
    PERM_WRITE_PASSPORT,
    SecurityService,
)


def show_service_error(parent: QWidget | None, exc: BaseException) -> None:
    """Показывает понятное окно об ошибке бизнес-логики или доступа."""
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return
    if isinstance(exc, PermissionError):
        title = "Отказ в доступе"
    elif isinstance(exc, ValueError):
        title = "Некорректные данные"
    else:
        title = "Ошибка"
    QMessageBox.critical(parent, title, str(exc))


class SessionContext:
    """Текущий пользователь и проверка прав для виджетов."""

    def __init__(self, user: User) -> None:
        self.user = user
        self.security = SecurityService()

    def can(self, permission: str, unit_id: int | None = None) -> bool:
        return self.security.check_permission(self.user, permission, unit_id)

    @property
    def is_chief(self) -> bool:
        return self.user.role.code == "CHIEF_METROLOGIST"

    @property
    def is_officer(self) -> bool:
        return self.user.role.code == "UNIT_OFFICER"

    @property
    def is_security_admin(self) -> bool:
        return self.user.role.code == "SECURITY_ADMIN"

    @property
    def is_verifier(self) -> bool:
        return self.user.role.code == "VERIFIER"

    def visible_unit_ids(self) -> list[int] | None:
        return self.security.visible_unit_ids(self.user)

    def can_write_passport(self, unit_id: int | None = None) -> bool:
        return self.can(PERM_WRITE_PASSPORT, unit_id)

    def can_record_verification(self, unit_id: int | None = None) -> bool:
        return self.can(PERM_RECORD_VERIFICATION, unit_id)

    def can_hot_swap(self, unit_id: int | None = None) -> bool:
        return self.can(PERM_HOT_SWAP, unit_id)

    def can_change_mode(self) -> bool:
        return self.can(PERM_CHANGE_MODE)

    def can_write_off(self, unit_id: int | None = None) -> bool:
        return self.can(PERM_WRITE_OFF, unit_id)

    def can_delete_instrument(self, unit_id: int | None = None) -> bool:
        return self.can(PERM_DELETE_INSTRUMENT, unit_id)

    def can_reports(self) -> bool:
        return self.can(PERM_REPORTS)

    def can_unit_extract(self, unit_id: int) -> bool:
        return self.can(PERM_UNIT_EXTRACT, unit_id)

    def can_export_sync(self, unit_id: int | None = None) -> bool:
        return self.can(PERM_EXPORT_SYNC, unit_id)

    def can_import_sync(self) -> bool:
        return self.can(PERM_IMPORT_SYNC)

    def can_view_audit(self) -> bool:
        return self.can(PERM_VIEW_AUDIT)

    def can_manage_users(self) -> bool:
        return self.can(PERM_MANAGE_USERS)

    def can_verify_audit(self) -> bool:
        return self.can(PERM_VERIFY_AUDIT)

    def can_backup(self) -> bool:
        return self.can(PERM_BACKUP)

    def can_shift_backup(self) -> bool:
        return self.can(PERM_SHIFT_BACKUP)

    def can_repair_status(self, unit_id: int | None = None) -> bool:
        return self.can(PERM_CHANGE_REPAIR_STATUS, unit_id)