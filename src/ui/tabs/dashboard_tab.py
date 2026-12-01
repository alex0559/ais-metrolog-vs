"""Вкладка дашборда и светофора метролога."""

from __future__ import annotations

from datetime import date

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.services.metrology_service import MetrologyService, TRAFFIC_LIGHTS
from src.ui.common import SessionContext, show_service_error
from src.ui.dialogs.instrument_passport_dialog import InstrumentPassportDialog
from src.ui.styles import CARD_COLORS, traffic_row_style


class _StatCard(QFrame):
    """Кликабельная карточка-счётчик."""

    def __init__(self, code: str, title: str, parent=None) -> None:
        super().__init__(parent)
        self.code = code
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        color = CARD_COLORS.get(code, "#7F8C8D")
        self.setStyleSheet(
            f"QFrame {{ background-color: {color}; border-radius: 6px; color: white; }}"
        )
        layout = QVBoxLayout(self)
        self._value = QLabel("0")
        self._value.setStyleSheet("font-size: 28px; font-weight: bold; color: white;")
        self._title = QLabel(title)
        self._title.setWordWrap(True)
        self._title.setStyleSheet("font-size: 11px; color: #FDFEFE;")
        layout.addWidget(self._value)
        layout.addWidget(self._title)

    def set_count(self, value: int) -> None:
        self._value.setText(str(value))


class DashboardTab(QWidget):
    """Светофор, графики matplotlib и таблица критических СИ."""

    def __init__(self, ctx: SessionContext, parent=None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._metro = MetrologyService()
        self._filter_code: str | None = None
        root = QVBoxLayout(self)

        cards_row = QHBoxLayout()
        self._cards: dict[str, _StatCard] = {}
        titles = {
            "RED": "Просрочено (красный)",
            "YELLOW": "Менее 30 суток",
            "BLUE": "Текущий квартал",
            "GREEN": "Исправно",
            "COMBAT": "Боеготовность ВВСТ",
        }
        for code in ("RED", "YELLOW", "BLUE", "GREEN", "COMBAT"):
            card = _StatCard(code, titles[code])
            if code != "COMBAT":
                card.mousePressEvent = lambda event, c=code: self._on_card(c)  # type: ignore[method-assign]
            else:
                card.mousePressEvent = lambda event: self._on_card(None)  # type: ignore[method-assign]
            self._cards[code] = card
            cards_row.addWidget(card)
        root.addLayout(cards_row)

        charts = QHBoxLayout()
        self._fig_traffic = Figure(figsize=(4.2, 3.2), dpi=96)
        self._canvas_traffic = FigureCanvas(self._fig_traffic)
        self._fig_units = Figure(figsize=(4.2, 3.2), dpi=96)
        self._canvas_units = FigureCanvas(self._fig_units)
        charts.addWidget(self._canvas_traffic)
        charts.addWidget(self._canvas_units)
        root.addLayout(charts)

        self._table = QTableWidget(0, 8)
        self._table.setHorizontalHeaderLabels(
            [
                "Зав. №",
                "Тип СИ",
                "Подразделение",
                "ВВСТ",
                "След. поверка",
                "Статус",
                "Светофор",
                "Дней",
            ]
        )
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setAlternatingRowColors(True)
        self._table.cellDoubleClicked.connect(self._open_passport)
        root.addWidget(self._table)

        self._summary: dict[str, object] = {}
        self._rows: list[tuple[object, str]] = []

    def refresh(self) -> None:
        try:
            self._summary = self._metro.get_dashboard_summary(current_user=self._ctx.user)
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        self._cards["RED"].set_count(int(self._summary["RED"]))
        self._cards["YELLOW"].set_count(int(self._summary["YELLOW"]))
        self._cards["BLUE"].set_count(int(self._summary["BLUE"]))
        self._cards["GREEN"].set_count(int(self._summary["GREEN"]))
        ready = int(self._summary["equipment_combat_ready"])
        total = int(self._summary["equipment_total"])
        k = float(self._summary["k_tg"]) * 100
        self._cards["COMBAT"].set_count(ready)
        self._cards["COMBAT"]._title.setText(  # noqa: SLF001 — подпись карточки
            f"Боеготовы: {ready} из {total} | K_ТГ = {k:.1f}%"
        )
        self._draw_charts()
        self._load_table()

    def _draw_charts(self) -> None:
        self._fig_traffic.clear()
        ax1 = self._fig_traffic.add_subplot(111)
        labels: list[str] = []
        sizes: list[int] = []
        colors: list[str] = []
        for code in ("RED", "YELLOW", "BLUE", "GREEN", "GRAY_UNAVAILABLE"):
            count = int(self._summary.get(code, 0))
            if count <= 0:
                continue
            labels.append(TRAFFIC_LIGHTS[code]["label"][:24])
            sizes.append(count)
            colors.append(TRAFFIC_LIGHTS[code]["color"])
        if sizes:
            ax1.pie(sizes, labels=labels, colors=colors, autopct="%1.0f%%", startangle=90)
        ax1.set_title("Распределение СИ по светофору")
        self._canvas_traffic.draw()

        self._fig_units.clear()
        ax2 = self._fig_units.add_subplot(111)
        by_type = self._summary.get("by_measurement_type", [])
        if by_type:
            names = [str(item["code"]) for item in by_type]
            counts = [int(item["count"]) for item in by_type]
            ax2.bar(names, counts, color="#5DADE2")
            ax2.set_title("СИ по видам измерений")
            ax2.tick_params(axis="x", rotation=35)
        self._canvas_units.draw()

    def _load_table(self) -> None:
        red = self._metro.list_instruments(
            self._ctx.user, traffic_code="RED"
        )
        yellow = self._metro.list_instruments(
            self._ctx.user, traffic_code="YELLOW"
        )
        merged: list[tuple[object, str]] = []
        for inst in red:
            merged.append((inst, "RED"))
        for inst in yellow:
            merged.append((inst, "YELLOW"))
        if self._filter_code:
            merged = [pair for pair in merged if pair[1] == self._filter_code]
        self._rows = merged
        self._table.setRowCount(len(merged))
        today = date.today()
        for row, (inst, code) in enumerate(merged):
            light = self._metro.evaluate_traffic_light(inst, today)
            days = light.get("days_remaining")
            days_text = "—" if days is None else str(days)
            eq = inst.equipment.name if inst.equipment else "—"
            values = [
                inst.serial_number,
                f"{inst.model.index_code} — {inst.model.name}",
                inst.unit.name if inst.unit else "—",
                eq,
                inst.next_verification_date.strftime("%d.%m.%Y"),
                inst.status,
                str(light["label"]),
                days_text,
            ]
            bg = QColor(TRAFFIC_LIGHTS[code]["color"])
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, inst.id)
                item.setBackground(bg)
                item.setToolTip(str(light["label"]))
                self._table.setItem(row, col, item)

    def _on_card(self, code: str | None) -> None:
        self._filter_code = code
        self._load_table()

    def _open_passport(self, row: int, _col: int) -> None:
        item = self._table.item(row, 0)
        if item is None:
            return
        instrument_id = int(item.data(Qt.ItemDataRole.UserRole))
        dlg = InstrumentPassportDialog(instrument_id, self._ctx, self)
        dlg.exec()
        self.refresh()