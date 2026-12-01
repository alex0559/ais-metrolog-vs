"""Обмен .msync, резервное копирование и журнал аудита."""

from __future__ import annotations

from PyQt6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.config import BACKUPS_DIR, EXPORTS_DIR
from src.services.security_service import SecurityService
from src.services.sync_service import SyncService
from src.ui.common import SessionContext, show_service_error

from PyQt6.QtWidgets import QFileDialog


class SecuritySyncTab(QWidget):
    """Автономный обмен, бэкапы и администрирование ИБ."""

    def __init__(self, ctx: SessionContext, parent=None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._security = SecurityService()
        self._sync = SyncService()
        layout = QVBoxLayout(self)

        sync_box = QGroupBox("Автономный обмен (.msync)")
        sync_form = QFormLayout(sync_box)
        self._unit = QComboBox()
        self._unit.addItem("Вся часть", None)
        self._export_phrase = QLineEdit()
        self._export_phrase.setEchoMode(QLineEdit.EchoMode.Password)
        self._import_phrase = QLineEdit()
        self._import_phrase.setEchoMode(QLineEdit.EchoMode.Password)
        export_btn = QPushButton("Экспорт дельты…")
        export_btn.clicked.connect(self._export)
        import_btn = QPushButton("Импорт контейнера…")
        import_btn.clicked.connect(self._import)
        sync_form.addRow("Подразделение:", self._unit)
        sync_form.addRow("Парольная фраза (экспорт):", self._export_phrase)
        sync_form.addRow("Парольная фраза (импорт):", self._import_phrase)
        row = QHBoxLayout()
        row.addWidget(export_btn)
        row.addWidget(import_btn)
        sync_form.addRow(row)
        layout.addWidget(sync_box)

        backup_box = QGroupBox("Резервное копирование")
        backup_row = QHBoxLayout(backup_box)
        btn_backup = QPushButton("Создать бэкап БД (+ SHA-256)")
        btn_backup.clicked.connect(self._backup)
        btn_verify = QPushButton("Проверить выбранный бэкап…")
        btn_verify.clicked.connect(self._verify_backup)
        backup_row.addWidget(btn_backup)
        backup_row.addWidget(btn_verify)
        layout.addWidget(backup_box)

        audit_box = QGroupBox("Журнал безопасности (audit_logs)")
        audit_layout = QVBoxLayout(audit_box)
        filters = QHBoxLayout()
        self._filter_action = QComboBox()
        self._filter_action.addItem("Все действия", "")
        for action in (
            "LOGIN",
            "CREATE",
            "UPDATE",
            "DELETE",
            "ACCESS_DENIED",
            "HOT_SWAP",
            "MODE_CHANGE",
            "EXPORT_SYNC",
            "IMPORT_SYNC",
            "BACKUP",
        ):
            self._filter_action.addItem(action, action)
        self._filter_user = QLineEdit()
        self._filter_user.setPlaceholderText("Фильтр по логину…")
        btn_refresh_audit = QPushButton("Обновить журнал")
        btn_refresh_audit.clicked.connect(self._load_audit)
        self._filter_action.currentIndexChanged.connect(self._load_audit)
        self._filter_user.textChanged.connect(self._load_audit)
        filters.addWidget(QLabel("Действие:"))
        filters.addWidget(self._filter_action)
        filters.addWidget(QLabel("Пользователь:"))
        filters.addWidget(self._filter_user)
        filters.addWidget(btn_refresh_audit)
        audit_layout.addLayout(filters)
        self._audit_table = QTableWidget(0, 6)
        self._audit_table.setHorizontalHeaderLabels(
            ["ID", "Время (UTC)", "Пользователь", "Действие", "Таблица", "Запись"]
        )
        self._audit_table.horizontalHeader().setStretchLastSection(True)
        audit_layout.addWidget(self._audit_table)
        audit_btns = QHBoxLayout()
        btn_chain = QPushButton("Проверить хэш-цепочку журнала")
        btn_chain.clicked.connect(self._verify_chain)
        btn_demo = QPushButton("Демонстрация защиты от фальсификации")
        btn_demo.clicked.connect(self._demo_tamper)
        audit_btns.addWidget(btn_chain)
        audit_btns.addWidget(btn_demo)
        audit_layout.addLayout(audit_btns)
        layout.addWidget(audit_box)

        users_box = QGroupBox("Управление учётными записями")
        users_layout = QVBoxLayout(users_box)
        self._users_table = QTableWidget(0, 5)
        self._users_table.setHorizontalHeaderLabels(
            ["Логин", "ФИО", "Роль", "Подразделение", "Активен"]
        )
        users_layout.addWidget(self._users_table)
        admin_row = QHBoxLayout()
        self._btn_block = QPushButton("Заблокировать")
        self._btn_block.clicked.connect(self._block_user)
        admin_row.addWidget(self._btn_block)
        users_layout.addLayout(admin_row)
        layout.addWidget(users_box)
        self._audit_rows = []
        self._sync_box = sync_box
        self._audit_box = audit_box
        self._users_box = users_box
        self._apply_rbac()

    def _apply_rbac(self) -> None:
        audit_visible = self._ctx.can_view_audit() or self._ctx.can_verify_audit()
        for widget in (self._audit_box,):
            widget.setVisible(audit_visible)
        self._users_box.setVisible(self._ctx.can_manage_users())

    def refresh(self, units: list | None = None) -> None:
        if units is not None:
            self._unit.blockSignals(True)
            self._unit.clear()
            self._unit.addItem("Вся часть", None)
            for unit in units:
                self._unit.addItem(unit.name, unit.id)
            self._unit.blockSignals(False)
        if self._ctx.can_view_audit():
            self._load_audit()
        if self._ctx.can_manage_users():
            self._load_users()
        self._apply_rbac()

    def _load_audit(self) -> None:
        if not self._ctx.can_view_audit():
            self._audit_table.setRowCount(0)
            return
        try:
            rows = self._security.list_audit_logs(self._ctx.user)
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        action_filter = self._filter_action.currentData()
        user_filter = self._filter_user.text().strip().lower()
        if action_filter:
            rows = [row for row in rows if row.action == action_filter]
        if user_filter:
            rows = [row for row in rows if user_filter in (row.username_snapshot or "").lower()]
        self._audit_rows = rows
        self._audit_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            self._audit_table.setItem(r, 0, QTableWidgetItem(str(row.id)))
            ts = row.timestamp.strftime("%Y-%m-%dT%H:%M:%SZ") if row.timestamp else ""
            self._audit_table.setItem(r, 1, QTableWidgetItem(ts))
            self._audit_table.setItem(r, 2, QTableWidgetItem(row.username_snapshot or ""))
            self._audit_table.setItem(r, 3, QTableWidgetItem(row.action))
            self._audit_table.setItem(r, 4, QTableWidgetItem(row.table_name))
            self._audit_table.setItem(r, 5, QTableWidgetItem(row.record_id))

    def _load_users(self) -> None:
        if not self._ctx.can_manage_users():
            self._users_table.setRowCount(0)
            return
        try:
            users = self._security.list_users(self._ctx.user)
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        self._users_table.setRowCount(len(users))
        for r, user in enumerate(users):
            self._users_table.setItem(r, 0, QTableWidgetItem(user.username))
            self._users_table.setItem(r, 1, QTableWidgetItem(user.full_name))
            self._users_table.setItem(r, 2, QTableWidgetItem(user.role.name if user.role else ""))
            unit_name = user.unit.name if user.unit else "—"
            self._users_table.setItem(r, 3, QTableWidgetItem(unit_name))
            active = QTableWidgetItem("да" if user.is_active else "нет")
            active.setData(0, user.id)
            self._users_table.setItem(r, 4, active)

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить контейнер", str(EXPORTS_DIR), "Контейнер sync (*.msync)"
        )
        if not path:
            return
        try:
            report = self._sync.export_sync_container(
                self._unit.currentData(),
                path,
                self._export_phrase.text(),
                current_user=self._ctx.user,
            )
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        QMessageBox.information(
            self,
            "Экспорт",
            f"Контейнер создан.\nЗаписей: {report['records_count']}\nПуть: {report['path']}",
        )

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Импорт контейнера", str(EXPORTS_DIR), "Контейнер sync (*.msync)"
        )
        if not path:
            return
        try:
            report = self._sync.import_sync_container(
                path, self._import_phrase.text(), self._ctx.user
            )
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        QMessageBox.information(
            self,
            "Импорт",
            (
                f"Импорт завершён.\nДобавлено СИ: {report.get('instruments_added', 0)}\n"
                f"Обновлено СИ: {report.get('instruments_updated', 0)}\n"
                f"Поверок добавлено: {report.get('verifications_added', 0)}"
            ),
        )

    def _backup(self) -> None:
        try:
            info = self._security.create_backup(BACKUPS_DIR, self._ctx.user, manual=True)
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        QMessageBox.information(
            self,
            "Резервная копия",
            f"Создан файл:\n{info['path']}\nSHA-256: {info['sha256']}",
        )

    def _verify_backup(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Файл бэкапа", str(BACKUPS_DIR))
        if not path:
            return
        ok = self._security.verify_backup_integrity(path)
        QMessageBox.information(
            self,
            "Проверка бэкапа",
            "Контрольная сумма совпала." if ok else "Контрольная сумма не совпадает или файл .sha256 отсутствует.",
        )

    def _verify_chain(self) -> None:
        try:
            ok, message = self._security.verify_audit_log_chain(self._ctx.user)
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        QMessageBox.information(self, "Хэш-цепочка", message if ok else f"НАРУШЕНИЕ: {message}")

    def _demo_tamper(self) -> None:
        try:
            message = self._security.demonstrate_audit_log_tampering(self._ctx.user)
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        QMessageBox.warning(self, "Демонстрация защиты", message)

    def _block_user(self) -> None:
        row = self._users_table.currentRow()
        if row < 0:
            return
        item = self._users_table.item(row, 4)
        if item is None:
            return
        user_id = int(item.data(0))
        try:
            self._security.block_user(user_id, self._ctx.user)
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        self._load_users()