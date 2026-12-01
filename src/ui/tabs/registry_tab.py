"""Иерархический реестр ВВСТ и СИ."""

from __future__ import annotations

from datetime import date

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.config import MILITARY_UNIT_NUMBER, OPERATION_MODE_COEFFICIENTS, PLACEMENT_TYPES, VERIFICATION_ORGANS
from src.services.metrology_service import MetrologyService, TRAFFIC_LIGHTS
from src.ui.common import SessionContext, show_service_error
from src.ui.dialogs.hot_swap_dialog import HotSwapDialog
from src.ui.dialogs.instrument_create_dialog import InstrumentCreateDialog
from src.ui.dialogs.instrument_passport_dialog import InstrumentPassportDialog
from src.ui.dialogs.verification_dialog import VerificationDialog
from src.ui.styles import TRAFFIC_TEXT_COLORS


_ORGAN_SHORT = {
    "Выездная ППЛ": "ППЛ",
    "БИТ МО РБ": "БИТ",
    "БелГИМ": "БелГИМ",
    "Лаборатория части": "Лаб. части",
}


class RegistryTab(QWidget):
    """Дерево иерархии и таблица паспортов СИ."""

    def __init__(self, ctx: SessionContext, parent=None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._metro = MetrologyService()
        self._catalog: dict[str, object] = {}
        self._filter: dict[str, object] = {}
        layout = QVBoxLayout(self)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(splitter)

        left = QVBoxLayout()
        left_widget = QWidget()
        left_widget.setLayout(left)
        self._tree = QTreeWidget()
        self._tree.setHeaderLabel("Иерархия")
        self._tree.itemSelectionChanged.connect(self._on_tree_select)
        left.addWidget(self._tree)
        mode_row = QHBoxLayout()
        self._btn_mode = QPushButton("Сменить режим эксплуатации ВВСТ…")
        self._btn_mode.clicked.connect(self._change_mode)
        mode_row.addWidget(self._btn_mode)
        left.addLayout(mode_row)
        splitter.addWidget(left_widget)

        right = QVBoxLayout()
        right_widget = QWidget()
        right_widget.setLayout(right)
        filters = QHBoxLayout()
        self._search = QLineEdit()
        self._search.setPlaceholderText("Поиск: заводской / инвентарный / индекс модели…")
        self._search.textChanged.connect(self.refresh_table)
        self._cb_traffic = QComboBox()
        self._cb_traffic.addItem("Все цвета светофора", "")
        for code, meta in TRAFFIC_LIGHTS.items():
            self._cb_traffic.addItem(meta["label"], code)
        self._cb_traffic.currentIndexChanged.connect(self.refresh_table)
        self._cb_type = QComboBox()
        self._cb_type.addItem("Все виды измерений", None)
        self._cb_organ = QComboBox()
        self._cb_organ.addItem("Все органы поверки", "")
        for organ in VERIFICATION_ORGANS:
            self._cb_organ.addItem(_ORGAN_SHORT.get(organ, organ), organ)
        self._cb_placement = QComboBox()
        self._cb_placement.addItem("Все места установки", "")
        self._cb_placement.addItems(list(PLACEMENT_TYPES))
        for widget in (self._cb_traffic, self._cb_type, self._cb_organ, self._cb_placement):
            widget.currentIndexChanged.connect(self.refresh_table)
        filters.addWidget(self._search, stretch=2)
        filters.addWidget(self._cb_traffic)
        filters.addWidget(self._cb_type)
        filters.addWidget(self._cb_organ)
        filters.addWidget(self._cb_placement)
        right.addLayout(filters)

        actions = QHBoxLayout()
        self._btn_add = QPushButton("Добавить СИ")
        self._btn_add.clicked.connect(self._add_instrument)
        self._btn_refresh = QPushButton("Обновить")
        self._btn_refresh.clicked.connect(self.refresh_data)
        self._btn_passport = QPushButton("Паспорт СИ")
        self._btn_passport.clicked.connect(self._open_selected_passport)
        self._btn_verify = QPushButton("Зарегистрировать поверку")
        self._btn_verify.clicked.connect(self._verify_selected)
        self._btn_swap = QPushButton("Горячая замена")
        self._btn_swap.clicked.connect(self._swap_selected)
        self._btn_writeoff = QPushButton("Списать (акт)")
        self._btn_writeoff.setObjectName("dangerButton")
        self._btn_writeoff.clicked.connect(self._write_off_selected)
        for btn in (
            self._btn_add,
            self._btn_passport,
            self._btn_verify,
            self._btn_swap,
            self._btn_writeoff,
        ):
            actions.addWidget(btn)
        actions.addStretch()
        actions.addWidget(self._btn_refresh)
        right.addLayout(actions)

        self._table = QTableWidget(0, 9)
        self._table.setHorizontalHeaderLabels(
            [
                "Зав. №",
                "Инв. №",
                "Модель",
                "Вид изм.",
                "Место",
                "Статус",
                "След. поверка",
                "Орган",
                "Светофор",
            ]
        )
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setAlternatingRowColors(True)
        self._table.cellDoubleClicked.connect(lambda *_: self._open_selected_passport())
        right.addWidget(self._table)
        splitter.addWidget(right_widget)
        splitter.setStretchFactor(1, 3)
        self._apply_rbac()

    def _apply_rbac(self) -> None:
        self._btn_add.setVisible(self._ctx.is_chief)
        self._btn_mode.setEnabled(self._ctx.can_change_mode())
        self._btn_verify.setEnabled(self._ctx.can_record_verification())
        self._btn_swap.setEnabled(self._ctx.can_hot_swap())
        self._btn_writeoff.setEnabled(self._ctx.can_write_off())

    def refresh_data(self) -> None:
        try:
            self._catalog = self._metro.list_registry_catalog(self._ctx.user)
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        self._cb_type.blockSignals(True)
        self._cb_type.clear()
        self._cb_type.addItem("Все виды измерений", None)
        for mt in self._catalog.get("measurement_types", []):
            self._cb_type.addItem(mt.name, mt.id)
        self._cb_type.blockSignals(False)
        self._build_tree()
        self.refresh_table()
        self._apply_rbac()

    def _build_tree(self) -> None:
        self._tree.clear()
        root = QTreeWidgetItem([f"Войсковая часть {MILITARY_UNIT_NUMBER}"])
        root.setData(0, Qt.ItemDataRole.UserRole, {"kind": "root"})
        self._tree.addTopLevelItem(root)
        units = list(self._catalog.get("units", []))
        by_parent: dict[int | None, list] = {}
        for unit in units:
            by_parent.setdefault(unit.parent_unit_id, []).append(unit)

        def add_units(parent_item: QTreeWidgetItem, parent_id: int | None) -> None:
            for unit in sorted(by_parent.get(parent_id, []), key=lambda u: u.code):
                u_item = QTreeWidgetItem([unit.name])
                u_item.setData(0, Qt.ItemDataRole.UserRole, {"kind": "unit", "unit_id": unit.id})
                parent_item.addChild(u_item)
                add_equipment(u_item, unit.id)
                add_units(u_item, unit.id)

        def add_equipment(parent_item: QTreeWidgetItem, unit_id: int) -> None:
            readiness_map = self._catalog.get("equipment_readiness", {})
            for eq in self._catalog.get("equipment", []):
                if eq.unit_id != unit_id:
                    continue
                ready = readiness_map.get(eq.id, {})
                badge = "БОЕГОТОВ" if ready.get("is_combat_ready") else "НЕБОЕГОТОВ"
                label = f"{eq.name} [{badge}] — {eq.operation_mode}"
                e_item = QTreeWidgetItem([label])
                e_item.setData(
                    0,
                    Qt.ItemDataRole.UserRole,
                    {"kind": "equipment", "equipment_id": eq.id, "unit_id": unit_id},
                )
                parent_item.addChild(e_item)
                for placement in PLACEMENT_TYPES:
                    p_item = QTreeWidgetItem([placement])
                    p_item.setData(
                        0,
                        Qt.ItemDataRole.UserRole,
                        {
                            "kind": "placement",
                            "equipment_id": eq.id,
                            "unit_id": unit_id,
                            "placement_type": placement,
                        },
                    )
                    e_item.addChild(p_item)

        add_units(root, None)
        root.setExpanded(True)
        self._tree.expandToDepth(1)

    def _on_tree_select(self) -> None:
        item = self._tree.currentItem()
        if item is None:
            self._filter = {}
        else:
            self._filter = dict(item.data(0, Qt.ItemDataRole.UserRole) or {})
        self.refresh_table()

    def refresh_table(self) -> None:
        unit_ids = None
        equipment_id = None
        placement = None
        kind = self._filter.get("kind")
        if kind == "unit":
            uid = int(self._filter["unit_id"])
            unit_ids = [uid]
        elif kind == "equipment":
            equipment_id = int(self._filter["equipment_id"])
        elif kind == "placement":
            equipment_id = int(self._filter["equipment_id"])
            placement = str(self._filter["placement_type"])
        elif kind == "root":
            unit_ids = None
        try:
            instruments = self._metro.list_instruments(
                self._ctx.user,
                unit_ids=unit_ids,
                equipment_id=equipment_id,
                placement_type=placement,
                measurement_type_id=self._cb_type.currentData(),
                traffic_code=self._cb_traffic.currentData() or None,
                verification_organ=self._cb_organ.currentData() or None,
                search_text=self._search.text(),
            )
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        today = date.today()
        self._table.setRowCount(len(instruments))
        for row, inst in enumerate(instruments):
            light = self._metro.evaluate_traffic_light(inst, today)
            code = str(light["code"])
            bg = QColor(TRAFFIC_LIGHTS[code]["color"])
            fg = QColor(TRAFFIC_TEXT_COLORS.get(code, "#2C3E50"))
            values = [
                inst.serial_number,
                inst.inventory_number,
                f"{inst.model.index_code}",
                inst.model.measurement_type.code,
                inst.placement_type,
                inst.status,
                inst.next_verification_date.strftime("%d.%m.%Y"),
                inst.model.default_verification_organ,
                str(light["label"]),
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, inst.id)
                item.setBackground(bg)
                item.setForeground(fg)
                if code == "GRAY_UNAVAILABLE":
                    font = item.font()
                    font.setItalic(True)
                    item.setFont(font)
                if code == "RED":
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self._table.setItem(row, col, item)

    def _selected_instrument_id(self) -> int | None:
        row = self._table.currentRow()
        if row < 0:
            return None
        item = self._table.item(row, 0)
        return None if item is None else int(item.data(Qt.ItemDataRole.UserRole))

    def _open_selected_passport(self) -> None:
        iid = self._selected_instrument_id()
        if iid is None:
            return
        dlg = InstrumentPassportDialog(iid, self._ctx, self)
        dlg.exec()
        self.refresh_data()

    def _add_instrument(self) -> None:
        dlg = InstrumentCreateDialog(self._ctx, self._catalog, self)
        if dlg.exec():
            self.refresh_data()

    def _verify_selected(self) -> None:
        iid = self._selected_instrument_id()
        if iid is None:
            return
        dlg = VerificationDialog(iid, self._ctx.user, self)
        if dlg.exec():
            self.refresh_data()

    def _swap_selected(self) -> None:
        iid = self._selected_instrument_id()
        if iid is None:
            return
        dlg = HotSwapDialog(iid, self._ctx.user, self)
        if dlg.exec():
            self.refresh_data()

    def _write_off_selected(self) -> None:
        iid = self._selected_instrument_id()
        if iid is None:
            return
        reason, ok = QInputDialog.getText(self, "Списание СИ", "Основание списания:")
        if not ok:
            return
        try:
            self._metro.write_off_instrument(iid, self._ctx.user, reason=reason)
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        self.refresh_data()

    def _selected_equipment_id(self) -> int | None:
        item = self._tree.currentItem()
        if item is None:
            return None
        data = item.data(0, Qt.ItemDataRole.UserRole) or {}
        if data.get("kind") == "equipment":
            return int(data["equipment_id"])
        if data.get("kind") == "placement":
            return int(data["equipment_id"])
        return None

    def _change_mode(self) -> None:
        eq_id = self._selected_equipment_id()
        if eq_id is None:
            show_service_error(self, ValueError("Выберите образец ВВСТ в дереве."))
            return
        modes = list(OPERATION_MODE_COEFFICIENTS.keys())
        mode, ok = QInputDialog.getItem(
            self,
            "Режим эксплуатации ВВСТ",
            "Новый режим:",
            modes,
            0,
            False,
        )
        if not ok:
            return
        reason, ok2 = QInputDialog.getText(self, "Основание", "Причина смены режима:")
        if not ok2:
            return
        try:
            result = self._metro.change_equipment_operation_mode(
                eq_id, mode, self._ctx.user, reason=reason
            )
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        lines = []
        for ch in result.get("instruments", []):
            lines.append(
                f"{ch['serial_number']}: {ch['old_next_verification_date']} → "
                f"{ch['new_next_verification_date']} | статус {ch['new_status']}"
            )
        QMessageBox.information(
            self,
            "Пересчёт МПИ",
            "Режим ВВСТ изменён. Пересчитаны даты следующей поверки:\n" + "\n".join(lines[:12]),
        )
        self.refresh_data()