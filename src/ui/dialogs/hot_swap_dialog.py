"""Мастер горячей замены СИ из обменного фонда ЗИП."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QTextEdit,
    QVBoxLayout,
)

from src.dal.models import Instrument, User
from src.services.metrology_service import MetrologyService
from src.ui.common import show_service_error


class HotSwapDialog(QDialog):
    """Подбор кандидата и атомарная замена через MetrologyService.perform_hot_swap."""

    def __init__(self, instrument_id: int, user: User, parent=None) -> None:
        super().__init__(parent)
        self._faulty_id = instrument_id
        self._user = user
        self._metro = MetrologyService()
        self._candidates: list[Instrument] = []
        self.setWindowTitle("Горячая замена из обменного фонда ЗИП")
        self.setMinimumSize(520, 420)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Доступные аналоги со склада обменного фонда:"))

        self._list = QListWidget()
        self._list.itemSelectionChanged.connect(self._sync_selection)
        layout.addWidget(self._list)

        form = QFormLayout()
        self._target_status = QComboBox()
        self._target_status.addItems(["Отправлен на поверку", "В ремонте"])
        self._reason = QTextEdit()
        self._reason.setPlaceholderText("Причина снятия с образца ВВСТ…")
        self._reason.setMaximumHeight(64)
        form.addRow("Статус снимаемого СИ:", self._target_status)
        form.addRow("Причина:", self._reason)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._perform)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._load_candidates()

    def _load_candidates(self) -> None:
        try:
            self._candidates = self._metro.find_replacement_candidates(self._faulty_id)
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        self._list.clear()
        for candidate in self._candidates:
            model = candidate.model
            text = (
                f"{model.name} ({model.index_code}) | зав. № {candidate.serial_number} | "
                f"МПИ до {candidate.next_verification_date:%d.%m.%Y}"
            )
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, candidate.id)
            self._list.addItem(item)
        if self._candidates:
            self._list.setCurrentRow(0)

    def _sync_selection(self) -> None:
        pass

    def _selected_id(self) -> int | None:
        item = self._list.currentItem()
        if item is None:
            return None
        return int(item.data(Qt.ItemDataRole.UserRole))

    def _perform(self) -> None:
        replacement_id = self._selected_id()
        if replacement_id is None:
            show_service_error(self, ValueError("Выберите прибор-аналог из обменного фонда."))
            return
        reason = self._reason.toPlainText().strip() or "Горячая замена по данным метрологической службы."
        try:
            self._metro.perform_hot_swap(
                self._faulty_id,
                replacement_id,
                self._target_status.currentText(),
                reason,
                self._user,
            )
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        except Exception as exc:
            show_service_error(self, exc)
            return
        self.accept()