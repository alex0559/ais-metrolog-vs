"""Генерация регламентной документации."""

from __future__ import annotations

import time
from datetime import date
from pathlib import Path

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.config import REPORTS_OUTPUT_DIR
from src.services.metrology_service import MetrologyService
from src.services.report_service import ReportService
from src.ui.common import SessionContext, show_service_error


class ReportsTab(QWidget):
    """Пять уставных документов и журнал генерации."""

    def __init__(self, ctx: SessionContext, parent=None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._reports = ReportService()
        self._metro = MetrologyService()
        self._catalog: dict[str, object] = {}
        self._last_path: str | None = None
        layout = QVBoxLayout(self)

        box = QGroupBox("Параметры формирования")
        form = QFormLayout(box)
        self._doc_type = QComboBox()
        self._doc_type.addItem("План-график поверки (.docx + .xlsx)", "plan")
        self._doc_type.addItem("Заявка на выездную ППЛ", "ppl")
        self._doc_type.addItem("Выписка из журнала по подразделению", "extract")
        self._doc_type.addItem("Акт на списание СИ", "writeoff")
        self._doc_type.addItem("Сводный метрологический отчёт части", "summary")
        self._year = QSpinBox()
        self._year.setRange(2020, 2100)
        self._year.setValue(date.today().year)
        self._unit = QComboBox()
        self._unit.addItem("Вся часть", None)
        self._ppl_days = QSpinBox()
        self._ppl_days.setRange(7, 365)
        self._ppl_days.setValue(60)
        self._instrument = QComboBox()
        self._out_dir = QLabel(str(REPORTS_OUTPUT_DIR.resolve()))
        pick_dir = QPushButton("Выбрать папку…")
        pick_dir.clicked.connect(self._pick_output_dir)
        self._output_path = REPORTS_OUTPUT_DIR
        dir_row = QHBoxLayout()
        dir_row.addWidget(self._out_dir, stretch=1)
        dir_row.addWidget(pick_dir)
        form.addRow("Документ:", self._doc_type)
        form.addRow("Год:", self._year)
        form.addRow("Подразделение:", self._unit)
        form.addRow("Горизонт ППЛ (сут.):", self._ppl_days)
        form.addRow("СИ для акта списания:", self._instrument)
        form.addRow("Папка сохранения:", dir_row)
        layout.addWidget(box)

        btn_row = QHBoxLayout()
        self._btn_gen = QPushButton("Сформировать документ")
        self._btn_gen.setObjectName("primaryButton")
        self._btn_gen.clicked.connect(self._generate)
        self._btn_open = QPushButton("Открыть сгенерированный файл")
        self._btn_open.clicked.connect(self._open_file)
        self._btn_folder = QPushButton("Открыть папку отчётов")
        self._btn_folder.clicked.connect(self._open_folder)
        btn_row.addWidget(self._btn_gen)
        btn_row.addWidget(self._btn_open)
        btn_row.addWidget(self._btn_folder)
        layout.addLayout(btn_row)

        self._log = QListWidget()
        layout.addWidget(QLabel("Журнал последних документов:"))
        layout.addWidget(self._log)
        self._apply_rbac()

    def _apply_rbac(self) -> None:
        role_ok = (
            self._ctx.can_reports()
            or self._ctx.is_officer
            or self._ctx.can_write_off()
        )
        self._btn_gen.setEnabled(role_ok)

    def refresh(self) -> None:
        try:
            self._catalog = self._metro.list_registry_catalog(self._ctx.user)
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        self._unit.blockSignals(True)
        current = self._unit.currentData()
        self._unit.clear()
        self._unit.addItem("Вся часть", None)
        for unit in self._catalog.get("units", []):
            self._unit.addItem(unit.name, unit.id)
        idx = self._unit.findData(current)
        if idx >= 0:
            self._unit.setCurrentIndex(idx)
        self._unit.blockSignals(False)
        self._instrument.clear()
        try:
            instruments = self._metro.list_instruments(self._ctx.user)
        except (PermissionError, ValueError):
            instruments = []
        for inst in instruments:
            self._instrument.addItem(
                f"{inst.model.index_code} № {inst.serial_number}", inst.id
            )
        self._apply_rbac()

    def _pick_output_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Папка для отчётов", str(self._output_path))
        if path:
            self._output_path = Path(path)
            self._out_dir.setText(path)

    def _generate(self) -> None:
        doc = self._doc_type.currentData()
        started = time.perf_counter()
        try:
            if doc == "plan":
                paths = self._reports.generate_annual_verification_plan(
                    self._year.value(),
                    output_dir=self._output_path,
                    current_user=self._ctx.user,
                    unit_id=self._unit.currentData(),
                )
                self._last_path = paths[0]
                note = f"DOCX: {paths[0]} | XLSX: {paths[1]}"
            elif doc == "ppl":
                path = self._reports.generate_ppl_request(
                    output_dir=self._output_path,
                    current_user=self._ctx.user,
                    days_ahead=self._ppl_days.value(),
                )
                self._last_path = path
                note = path
            elif doc == "extract":
                uid = self._unit.currentData()
                if uid is None:
                    raise ValueError("Укажите подразделение для выписки.")
                paths = self._reports.generate_unit_journal_extract(
                    int(uid),
                    output_dir=self._output_path,
                    current_user=self._ctx.user,
                )
                self._last_path = paths[0]
                note = f"DOCX: {paths[0]} | XLSX: {paths[1]}"
            elif doc == "writeoff":
                iid = self._instrument.currentData()
                if iid is None:
                    raise ValueError("Выберите СИ для акта списания.")
                self._last_path = self._reports.generate_writeoff_act(
                    int(iid),
                    output_dir=self._output_path,
                    current_user=self._ctx.user,
                )
                note = self._last_path
            else:
                self._last_path = self._reports.generate_summary_metrology_report(
                    output_dir=self._output_path,
                    current_user=self._ctx.user,
                )
                note = self._last_path
        except (PermissionError, ValueError) as exc:
            show_service_error(self, exc)
            return
        except Exception as exc:
            show_service_error(self, exc)
            return
        ms = (time.perf_counter() - started) * 1000
        line = f"{note} — {ms:.0f} мс"
        self._log.insertItem(0, line)

    def _open_file(self) -> None:
        if not self._last_path:
            show_service_error(self, ValueError("Сначала сформируйте документ."))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(self._last_path))

    def _open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._output_path.resolve())))