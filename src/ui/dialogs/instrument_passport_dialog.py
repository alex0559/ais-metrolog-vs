"""Цифровой паспорт средства измерений (три вкладки)."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.services.metrology_service import MetrologyService
from src.ui.common import SessionContext, show_service_error
from src.ui.dialogs.hot_swap_dialog import HotSwapDialog
from src.ui.dialogs.verification_dialog import VerificationDialog
from src.ui.styles import traffic_badge_style


class InstrumentPassportDialog(QDialog):
    """Карточка паспорта: сведения, поверки, ремонты и горячая замена."""

    def __init__(self, instrument_id: int, ctx: SessionContext, parent=None) -> None:
        super().__init__(parent)
        self._instrument_id = instrument_id
        self._ctx = ctx
        self._metro = MetrologyService()
        self._detail: dict[str, object] | None = None
        self.setWindowTitle("Цифровой паспорт СИ")
        self.setMinimumSize(780, 520)
        self._layout = QVBoxLayout(self)
        self._tabs = QTabWidget()
        self._layout.addWidget(self._tabs)
        self._build_tabs()
        self.reload()

    def reload(self) -> None:
        try:
            self._detail = self._metro.get_instrument_detail(self._instrument_id, self._ctx.user)
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        self._fill_general()
        self._fill_verifications()
        self._fill_maintenance()

    def _instrument(self):
        assert self._detail is not None
        return self._detail["instrument"]

    def _build_tabs(self) -> None:
        self._tab_general = QWidget()
        self._tab_ver = QWidget()
        self._tab_maint = QWidget()
        self._tabs.addTab(self._tab_general, "Общие сведения")
        self._tabs.addTab(self._tab_ver, "История поверок")
        self._tabs.addTab(self._tab_maint, "Ремонты и перемещения")

        gen_layout = QVBoxLayout(self._tab_general)
        self._badge = QLabel()
        self._badge.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        gen_layout.addWidget(self._badge)
        form = QFormLayout()
        self._fld_serial = QLabel()
        self._fld_model = QLabel()
        self._fld_inventory = QLineEdit()
        self._fld_placement = QLabel()
        self._fld_status = QLabel()
        self._fld_unit = QLabel()
        self._fld_equipment = QLabel()
        self._fld_last = QLabel()
        self._fld_next = QLabel()
        form.addRow("Заводской номер:", self._fld_serial)
        form.addRow("Тип (индекс):", self._fld_model)
        form.addRow("Инвентарный номер:", self._fld_inventory)
        form.addRow("Место установки:", self._fld_placement)
        form.addRow("Техническое состояние:", self._fld_status)
        form.addRow("Подразделение:", self._fld_unit)
        form.addRow("Образец ВВСТ:", self._fld_equipment)
        form.addRow("Дата последней поверки:", self._fld_last)
        form.addRow("Дата следующей поверки:", self._fld_next)
        gen_layout.addLayout(form)
        btn_row = QHBoxLayout()
        self._btn_save = QPushButton("Сохранить изменения")
        self._btn_save.clicked.connect(self._save_passport)
        btn_row.addWidget(self._btn_save)
        btn_row.addStretch()
        gen_layout.addLayout(btn_row)

        ver_layout = QVBoxLayout(self._tab_ver)
        self._ver_table = QTableWidget(0, 6)
        self._ver_table.setHorizontalHeaderLabels(
            ["Дата", "Результат", "Свидетельство", "Орган", "След. поверка", "Примечание"]
        )
        self._ver_table.horizontalHeader().setStretchLastSection(True)
        ver_layout.addWidget(self._ver_table)
        ver_btn = QHBoxLayout()
        self._btn_new_ver = QPushButton("Внести поверку")
        self._btn_new_ver.clicked.connect(self._open_verification)
        ver_btn.addWidget(self._btn_new_ver)
        ver_btn.addStretch()
        ver_layout.addLayout(ver_btn)

        maint_layout = QVBoxLayout(self._tab_maint)
        self._maint_table = QTableWidget(0, 4)
        self._maint_table.setHorizontalHeaderLabels(["Дата", "Событие", "Описание", "Исполнитель"])
        self._maint_table.horizontalHeader().setStretchLastSection(True)
        maint_layout.addWidget(self._maint_table)
        maint_btn = QHBoxLayout()
        self._btn_swap = QPushButton("Горячая замена из ЗИП")
        self._btn_swap.clicked.connect(self._open_hot_swap)
        maint_btn.addWidget(self._btn_swap)
        maint_btn.addStretch()
        maint_layout.addLayout(maint_btn)

        self._apply_rbac()

    def _apply_rbac(self) -> None:
        inst = None
        if self._detail:
            inst = self._detail["instrument"]
        unit_id = inst.unit_id if inst is not None else None
        can_edit = self._ctx.can_write_passport(unit_id)
        self._fld_inventory.setReadOnly(not can_edit)
        self._btn_save.setVisible(can_edit)
        self._btn_new_ver.setEnabled(self._ctx.can_record_verification(unit_id))
        can_swap = (
            self._ctx.can_hot_swap(unit_id)
            and inst is not None
            and inst.equipment_id is not None
            and inst.replaced_by_instrument_id is None
        )
        self._btn_swap.setEnabled(can_swap)

    def _fill_general(self) -> None:
        inst = self._instrument()
        light = self._detail["traffic_light"]
        code = str(light["code"])
        self._badge.setText(f"Светофор: {light['label']}")
        self._badge.setStyleSheet(traffic_badge_style(code))
        self._fld_serial.setText(inst.serial_number)
        self._fld_model.setText(f"{inst.model.name} ({inst.model.index_code})")
        self._fld_inventory.setText(inst.inventory_number)
        self._fld_placement.setText(inst.placement_type)
        self._fld_status.setText(inst.status)
        self._fld_unit.setText(inst.unit.name if inst.unit else "—")
        if inst.equipment:
            eq = inst.equipment
            self._fld_equipment.setText(f"{eq.name} / шасси {eq.serial_or_chassis_number} [{eq.operation_mode}]")
        else:
            self._fld_equipment.setText("—")
        self._fld_last.setText(inst.last_verification_date.strftime("%d.%m.%Y"))
        self._fld_next.setText(inst.next_verification_date.strftime("%d.%m.%Y"))
        self._apply_rbac()

    def _fill_verifications(self) -> None:
        rows = self._detail.get("verifications", [])
        self._ver_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            self._ver_table.setItem(r, 0, QTableWidgetItem(row.verification_date.strftime("%d.%m.%Y")))
            self._ver_table.setItem(r, 1, QTableWidgetItem(row.result))
            self._ver_table.setItem(r, 2, QTableWidgetItem(row.certificate_or_stamp_number))
            self._ver_table.setItem(r, 3, QTableWidgetItem(row.verification_organ))
            self._ver_table.setItem(r, 4, QTableWidgetItem(row.next_verification_date.strftime("%d.%m.%Y")))
            self._ver_table.setItem(r, 5, QTableWidgetItem(row.notes))

    def _fill_maintenance(self) -> None:
        rows = self._detail.get("maintenance", [])
        self._maint_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            self._maint_table.setItem(r, 0, QTableWidgetItem(row.event_date.strftime("%d.%m.%Y")))
            self._maint_table.setItem(r, 1, QTableWidgetItem(row.event_type))
            self._maint_table.setItem(r, 2, QTableWidgetItem(row.description))
            performer = getattr(row, "performed_by", None)
            name = performer.full_name if performer is not None else "—"
            self._maint_table.setItem(r, 3, QTableWidgetItem(name))

    def _save_passport(self) -> None:
        inst = self._instrument()
        try:
            self._metro.update_instrument_passport(
                inst.id,
                self._ctx.user,
                inventory_number=self._fld_inventory.text().strip(),
            )
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        self.reload()

    def _open_verification(self) -> None:
        dlg = VerificationDialog(self._instrument_id, self._ctx.user, self)
        if dlg.exec():
            self.reload()
            parent = self.parent()
            if parent is not None and hasattr(parent, "refresh_data"):
                parent.refresh_data()

    def _open_hot_swap(self) -> None:
        dlg = HotSwapDialog(self._instrument_id, self._ctx.user, self)
        if dlg.exec():
            self.reload()
            if self.parent() and hasattr(self.parent(), "refresh_data"):
                self.parent().refresh_data()