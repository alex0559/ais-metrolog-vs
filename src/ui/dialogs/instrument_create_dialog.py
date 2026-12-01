"""Создание нового экземпляра СИ."""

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
    QSpinBox,
    QVBoxLayout,
)

from src.config import INSTRUMENT_STATUSES, PLACEMENT_TYPES
from src.dal.models import User
from src.services.metrology_service import MetrologyService
from src.ui.common import SessionContext, show_service_error


class InstrumentCreateDialog(QDialog):
    """Добавление паспорта СИ (начальник МС)."""

    def __init__(self, session: SessionContext, catalog: dict[str, object], parent=None) -> None:
        super().__init__(parent)
        self._ctx = session
        self._catalog = catalog
        self._metro = MetrologyService()
        self.setWindowTitle("Добавить средство измерений")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self._model = QComboBox()
        for model in catalog.get("models", []):
            self._model.addItem(f"{model.name} ({model.index_code})", model.id)

        self._unit = QComboBox()
        for unit in catalog.get("units", []):
            self._unit.addItem(unit.name, unit.id)

        self._equipment = QComboBox()
        self._equipment.addItem("— без образца ВВСТ —", None)
        for eq in catalog.get("equipment", []):
            self._equipment.addItem(
                f"{eq.name} (шасси {eq.serial_or_chassis_number})", eq.id
            )
        self._unit.currentIndexChanged.connect(self._filter_equipment)

        self._placement = QComboBox()
        self._placement.addItems(list(PLACEMENT_TYPES))

        self._serial = QLineEdit()
        self._inventory = QLineEdit()
        self._year = QSpinBox()
        self._year.setRange(1970, date.today().year + 1)
        self._year.setValue(date.today().year - 2)

        self._category = QSpinBox()
        self._category.setRange(1, 5)
        self._category.setValue(3)

        self._status = QComboBox()
        self._status.addItems(list(INSTRUMENT_STATUSES))
        self._status.setCurrentText("Исправен")

        self._last_verification = QDateEdit()
        self._last_verification.setCalendarPopup(True)
        self._last_verification.setDate(QDate.currentDate().addYears(-1))
        self._last_verification.setDisplayFormat("dd.MM.yyyy")

        form.addRow("Тип (модель) СИ:", self._model)
        form.addRow("Подразделение:", self._unit)
        form.addRow("Образец ВВСТ:", self._equipment)
        form.addRow("Место установки:", self._placement)
        form.addRow("Заводской номер:", self._serial)
        form.addRow("Инвентарный номер:", self._inventory)
        form.addRow("Год выпуска:", self._year)
        form.addRow("Категория ценности:", self._category)
        form.addRow("Статус:", self._status)
        form.addRow("Дата последней поверки:", self._last_verification)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._filter_equipment()

    def _filter_equipment(self) -> None:
        unit_id = self._unit.currentData()
        current = self._equipment.currentData()
        self._equipment.blockSignals(True)
        self._equipment.clear()
        self._equipment.addItem("— без образца ВВСТ —", None)
        for eq in self._catalog.get("equipment", []):
            if eq.unit_id == unit_id:
                self._equipment.addItem(
                    f"{eq.name} (шасси {eq.serial_or_chassis_number})", eq.id
                )
        if current is not None:
            idx = self._equipment.findData(current)
            if idx >= 0:
                self._equipment.setCurrentIndex(idx)
        self._equipment.blockSignals(False)

    def _save(self) -> None:
        qd = self._last_verification.date()
        last = date(qd.year(), qd.month(), qd.day())
        unit_id = int(self._unit.currentData())
        try:
            self._metro.create_instrument(
                int(self._model.currentData()),
                unit_id,
                self._placement.currentText(),
                self._serial.text().strip(),
                self._inventory.text().strip(),
                self._year.value(),
                self._category.value(),
                last,
                self._ctx.user,
                equipment_id=self._equipment.currentData(),
                status=self._status.currentText(),
            )
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        except Exception as exc:
            show_service_error(self, exc)
            return
        self.accept()