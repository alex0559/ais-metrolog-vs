"""Окно авторизации АИС «Метролог-ВС»."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from src.config import DEMO_PASSWORD, HASH_ALGORITHM_LABEL, MILITARY_UNIT_NUMBER
from src.dal.models import User
from src.services.security_service import SecurityService
from src.ui.common import show_service_error

_DEMO_USERS: tuple[tuple[str, str, str], ...] = (
    ("admin_ms", "Начальник МС части", "майор Ковалёв А.В."),
    ("verifier_lab", "Метролог-поверитель", "ст. лейтенант Петров И.С."),
    ("commander_1div", "Ответственный за МОВ 1-го дивизиона", "капитан Сидоров Д.Н."),
    ("sec_officer", "Администратор ИБ", "капитан Морозов В.К."),
)


class LoginDialog(QDialog):
    """Вход в закрытый контур с демо-кнопками для ГЭК."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._user: User | None = None
        self._security = SecurityService()
        self.setWindowTitle("АИС «Метролог-ВС» — авторизация")
        self.setMinimumWidth(520)
        self._build_ui()

    def authenticated_user(self) -> User | None:
        return self._user

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        title = QLabel(
            "АИС «Метролог-ВС» — Автоматизированная система учёта и контроля "
            "СИ военного назначения (закрытый контур)"
        )
        title.setWordWrap(True)
        title.setStyleSheet("font-size: 13px; font-weight: bold; color: #2C3E50;")
        root.addWidget(title)
        subtitle = QLabel(
            f"в/ч {MILITARY_UNIT_NUMBER} | Режим: АВТОНОМНЫЙ КОНТУР (Air-Gapped) | {HASH_ALGORITHM_LABEL}"
        )
        subtitle.setWordWrap(True)
        root.addWidget(subtitle)

        form_box = QGroupBox("Учётные данные")
        form = QFormLayout(form_box)
        self._login = QLineEdit()
        self._login.setPlaceholderText("Логин")
        self._password = QLineEdit()
        self._password.setEchoMode(QLineEdit.EchoMode.Password)
        self._password.setPlaceholderText("Пароль")
        self._password.returnPressed.connect(self._try_login)
        form.addRow("Логин:", self._login)
        form.addRow("Пароль:", self._password)
        root.addWidget(form_box)

        login_btn = QPushButton("Войти в систему")
        login_btn.setObjectName("primaryButton")
        login_btn.clicked.connect(self._try_login)
        root.addWidget(login_btn)

        demo_group = QGroupBox("Быстрый вход для демонстрации ГЭК")
        demo_layout = QGridLayout(demo_group)
        for row, (username, role_label, person) in enumerate(_DEMO_USERS):
            btn = QPushButton(f"{role_label}\n({person})")
            btn.clicked.connect(lambda _checked=False, u=username: self._demo_login(u))
            demo_layout.addWidget(btn, row // 2, row % 2)
        root.addWidget(demo_group)

        hint = QLabel(
            f"Тестовый пароль seed: {DEMO_PASSWORD}. Учётные записи создаются скриптом scripts/seed.py."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #566573; font-size: 11px;")
        root.addWidget(hint)

    def _demo_login(self, username: str) -> None:
        self._login.setText(username)
        self._password.setText(DEMO_PASSWORD)
        self._try_login()

    def _try_login(self) -> None:
        try:
            user = self._security.authenticate(self._login.text().strip(), self._password.text())
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        except Exception as exc:
            show_service_error(self, exc)
            return
        self._user = user
        self.accept()