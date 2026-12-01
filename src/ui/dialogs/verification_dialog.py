"""Регистрация поверки средства измерений."""

from __future__ import annotations

from datetime import date

from PyQt6.QtCore import QDate
from PyQt6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QTextEdit,
    QVBoxLayout,
)

from src.config import VERIFICATION_ORGANS, VERIFICATION_RESULTS
from src.dal.models import User
from src.services.metrology_service import MetrologyService
from src.ui.common import show_service_error


class VerificationDialog(QDialog):
    """Форма внесения новой поверки с валидацией дат."""

    def __init__(self, instrument_id: int, user: User, parent=None) -> None:
        super().__init__(parent)
        self._instrument_id = instrument_id
        self._user = user
        self._metro = MetrologyService()
        self.setWindowTitle("Регистрация поверки СИ")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self._date = QDateEdit()
        self._date.setCalendarPopup(True)
        self._date.setDate(QDate.currentDate())
        self._date.setDisplayFormat("dd.MM.yyyy")

        self._result = QComboBox()
        self._result.addItems(list(VERIFICATION_RESULTS))

        self._certificate = QLineEdit()
        self._organ = QComboBox()
        self._organ.addItems(list(VERIFICATION_ORGANS))

        self._negative_status = QComboBox()
        self._negative_status.addItems(["В ремонте", "Забракован"])
        self._negative_status.setEnabled(False)
        self._result.currentTextChanged.connect(self._on_result_changed)

        self._notes = QTextEdit()
        self._notes.setMaximumHeight(72)

        form.addRow("Дата поверки:", self._date)
        form.addRow("Результат:", self._result)
        form.addRow("Статус при браке:", self._negative_status)
        form.addRow("№ свидетельства / клейма:", self._certificate)
        form.addRow("Орган поверки:", self._organ)
        form.addRow("Примечание:", self._notes)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_result_changed(self, text: str) -> None:
        self._negative_status.setEnabled(text == "Негоден (брак)")

    def _accept(self) -> None:
        qd = self._date.date()
        performed = date(qd.year(), qd.month(), qd.day())
        try:
            self._metro.record_verification(
                self._instrument_id,
                performed,
                self._result.currentText(),
                self._certificate.text().strip(),
                self._organ.currentText(),
                self._user,
                notes=self._notes.toPlainText().strip(),
                negative_status=self._negative_status.currentText(),
            )
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        except Exception as exc:
            show_service_error(self, exc)
            return
        self.accept()