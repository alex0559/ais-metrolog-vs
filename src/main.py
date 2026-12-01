"""Точка входа десктопного приложения АИС «Метролог-ВС»."""

from __future__ import annotations

import sys

from PyQt6.QtWidgets import QApplication, QMessageBox
from sqlalchemy import func, select

from src.dal.database import SessionLocal, init_db
from src.dal.models import User
from src.services.report_service import ReportService
from src.ui.login_dialog import LoginDialog
from src.ui.main_window import MainWindow


def _database_ready() -> bool:
    session = SessionLocal()
    try:
        count = session.scalar(select(func.count()).select_from(User))
        return bool(count and count > 0)
    finally:
        session.close()


def main() -> int:
    init_db()
    ReportService().templates_dir  # автоинициализация шаблонов отчётов
    if not _database_ready():
        QMessageBox.warning(
            None,
            "База данных пуста",
            "В базе нет учётных записей. Выполните наполнение:\n"
            "python scripts/seed.py",
        )
    app = QApplication(sys.argv)
    app.setApplicationName("Метролог-ВС")
    login = LoginDialog()
    if login.exec() != login.DialogCode.Accepted or login.authenticated_user() is None:
        return 0
    window = MainWindow(login.authenticated_user())
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())