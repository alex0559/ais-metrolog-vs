"""Главное окно АИС «Метролог-ВС»."""

from __future__ import annotations

from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStatusBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.config import BACKUPS_DIR, HASH_ALGORITHM_LABEL, MILITARY_UNIT_NUMBER
from src.dal.models import User
from src.services.security_service import SecurityService
from src.ui.common import SessionContext, show_service_error
from src.ui.login_dialog import LoginDialog
from src.ui.styles import APP_STYLESHEET
from src.ui.tabs.dashboard_tab import DashboardTab
from src.ui.tabs.registry_tab import RegistryTab
from src.ui.tabs.reports_tab import ReportsTab
from src.ui.tabs.security_sync_tab import SecuritySyncTab


class MainWindow(QMainWindow):
    """Четыре функциональные вкладки и панель сессии пользователя."""

    def __init__(self, user: User, parent=None) -> None:
        super().__init__(parent)
        self._user = user
        self._ctx = SessionContext(user)
        self._security = SecurityService()
        self.setWindowTitle(f"АИС «Метролог-ВС» — в/ч {MILITARY_UNIT_NUMBER}")
        self.setMinimumSize(1180, 780)
        self.setStyleSheet(APP_STYLESHEET)
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        header = QHBoxLayout()
        self._hdr_user = QLabel()
        self._hdr_user.setStyleSheet("font-weight: bold; color: #1B2631;")
        header.addWidget(self._hdr_user, stretch=1)
        contour = QLabel(f"Режим: АВТОНОМНЫЙ КОНТУР | {HASH_ALGORITHM_LABEL}")
        contour.setStyleSheet("color: #566573;")
        header.addWidget(contour)
        self._btn_switch = QPushButton("Сменить пользователя")
        self._btn_switch.clicked.connect(self._switch_user)
        self._btn_shift = QPushButton("Завершить смену (бэкап БД)")
        self._btn_shift.clicked.connect(self._end_shift)
        header.addWidget(self._btn_switch)
        header.addWidget(self._btn_shift)
        layout.addLayout(header)

        self._tabs = QTabWidget()
        self._dashboard = DashboardTab(self._ctx)
        self._registry = RegistryTab(self._ctx)
        self._reports = ReportsTab(self._ctx)
        self._security_tab = SecuritySyncTab(self._ctx)
        self._tabs.addTab(self._dashboard, "Дашборд и Светофор")
        self._tabs.addTab(self._registry, "Реестр СИ и ВВСТ")
        self._tabs.addTab(self._reports, "Отчёты и документация")
        self._tabs.addTab(self._security_tab, "Обмен данными и Безопасность")
        layout.addWidget(self._tabs)

        status = QStatusBar()
        self.setStatusBar(status)
        self._status_label = QLabel()
        status.addPermanentWidget(self._status_label, stretch=1)
        self._update_header()
        self._apply_rbac_tabs()
        self.refresh_all()

    def _update_header(self) -> None:
        rank = self._user.military_rank
        person = self._user.full_name
        role = self._user.role.name if self._user.role else "—"
        unit = self._user.unit.name if self._user.unit else "Вся часть"
        self._hdr_user.setText(f"{rank} {person} | Роль: {role} | Подразделение: {unit}")
        self._status_label.setText(f"Сеанс: {self._user.username}")

    def _apply_rbac_tabs(self) -> None:
        if self._ctx.is_security_admin and not self._ctx.can_reports():
            self._tabs.setTabEnabled(1, True)
        if not self._ctx.can_view_audit() and not self._ctx.can_export_sync():
            pass

    def refresh_all(self) -> None:
        self._dashboard.refresh()
        self._registry.refresh_data()
        self._reports.refresh()
        units = self._registry._catalog.get("units", [])  # noqa: SLF001
        self._security_tab.refresh(units)

    def _switch_user(self) -> None:
        dlg = LoginDialog(self)
        if dlg.exec() and dlg.authenticated_user() is not None:
            self._user = dlg.authenticated_user()
            self._ctx = SessionContext(self._user)
            self._dashboard._ctx = self._ctx  # noqa: SLF001
            self._registry._ctx = self._ctx
            self._reports._ctx = self._ctx
            self._security_tab._ctx = self._ctx
            self._update_header()
            self._registry._apply_rbac()
            self._reports._apply_rbac()
            self._security_tab._apply_rbac()
            self.refresh_all()

    def _end_shift(self) -> None:
        if not self._ctx.can_shift_backup():
            show_service_error(self, PermissionError("Завершение смены недоступно для этой роли."))
            return
        try:
            info = self._security.create_backup(BACKUPS_DIR, self._user, manual=False)
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        QMessageBox.information(
            self,
            "Смена завершена",
            f"Резервная копия создана:\n{info['path']}\nSHA-256: {info['sha256']}",
        )